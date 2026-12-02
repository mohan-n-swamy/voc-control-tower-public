#!/usr/bin/env bash
# ops/deploy.sh — VPS-side bring-up for voc-control-tower.
#
# Idempotent: safe to re-run. Each step is guarded; already-running containers
# are left untouched; already-applied migrations are skipped.
#
# Usage (on the VPS as the deploy user):
#   cd /opt/voc-control-tower
#   source .env && bash ops/deploy.sh
#
# Exit codes:
#   0 — all services up and verify.sh passed
#   1 — any step failed

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_DIR}"

log() { echo "[deploy.sh] $*"; }

# shellcheck source=ops/deploy_safety.sh
source "${REPO_DIR}/ops/deploy_safety.sh"

# G-guard A (Mohan 2026-05-17, 09:10 park carryover): self-source .env so the
# script is callable from any shell without the caller having pre-sourced.
# Past failure: deploy.sh assumed ${VOC_PG_*_PASSWORD} were in environment
# (for docker compose ${...} substitution); when caller forgot to source,
# compose silently substituted empty strings → containers started with broken
# DB passwords → cryptic permission-denied errors at runtime.
if [[ -f .env ]]; then
    set -a
    # shellcheck disable=SC1091
    source .env
    set +a
    log "self-sourced .env (G-guard A: set-a-source)"
fi

# ─────────────────────────────────────────────────────────────────────────────
# 1. Pull latest code
# ─────────────────────────────────────────────────────────────────────────────
log "git pull"
git pull --ff-only

# ─────────────────────────────────────────────────────────────────────────────
# 2. Build / pull images
# ─────────────────────────────────────────────────────────────────────────────
# FRONTEND BUNDLE PREREQ (2026-07-20, chore/frontend-bundle-gitignore):
#   src/services/auth_gate/static/dashboard/v2/ is NO LONGER TRACKED in git —
#   it is vite build output (frontend/vite.config.ts outDir, emptyOutDir:true)
#   and is gitignored. `git pull` does NOT bring it; the auth-gate image still
#   gets it via Dockerfile's `COPY src/ ./src/` from THIS working tree.
#   Before any deploy that must ship a frontend change, build the bundle HERE
#   on the VPS first (documented prod flow since the #121 deploy):
#       cd frontend && npm ci && npm run build && cd ..
#   Skip only when no frontend change is being deployed (the previously built
#   bundle stays on disk — gitignored, untouched by pulls). If the dir is
#   missing entirely (fresh clone / wiped), the npm build is MANDATORY or the
#   auth-gate image will bake without /dashboard/v2/.
log "docker compose build (no-cache skipped; uses layer cache)"
docker compose build

# ─────────────────────────────────────────────────────────────────────────────
# 3. Bring up DB first (if not already healthy)
# ─────────────────────────────────────────────────────────────────────────────
log "docker compose up voc-ct-db"
docker compose up -d voc-ct-db

log "Waiting for voc-ct-db to be healthy..."
MAX_WAIT=60
COUNT=0
until docker inspect voc-ct-db --format '{{.State.Health.Status}}' 2>/dev/null | grep -q "healthy"; do
    COUNT=$((COUNT + 1))
    if [[ $COUNT -ge $MAX_WAIT ]]; then
        echo "[deploy.sh] ERROR: voc-ct-db not healthy after ${MAX_WAIT}s." >&2
        exit 1
    fi
    sleep 1
done
log "voc-ct-db healthy."

# ─────────────────────────────────────────────────────────────────────────────
# 4. Run migrations (idempotent — migrate.sh skips already-applied)
#
# DATABASE_URL conflict (2026-05-16 incident):
#   .env carries DATABASE_URL=postgresql://...@voc-ct-db:5432/... — the
#   Docker-internal hostname/port that application services consume from
#   inside the compose network. migrate.sh runs on the HOST shell, where
#   `voc-ct-db:5432` is not resolvable; the host-side endpoint is
#   `127.0.0.1:5434` (the published port from docker-compose.yml).
#
#   If we let migrate.sh inherit the in-cluster DATABASE_URL, it loops on
#   "Postgres not ready after 30s" and bails — blocking every subsequent
#   deploy step. We force the host-reachable URL here by clearing
#   DATABASE_URL in the migrate.sh subshell; migrate.sh then falls back to
#   its PG_HOST/PG_PORT/VOC_PG_ADMIN_PASSWORD assembly path
#   (ops/migrate.sh L22-L33), which defaults to localhost:5434.
#
#   Set PG_HOST / PG_PORT explicitly so the fallback resolves correctly
#   even if .env doesn't carry them.
# ─────────────────────────────────────────────────────────────────────────────
log "Running migrations..."
trap restore_migration_workers EXIT
quiesce_migration_workers
env -u DATABASE_URL PG_HOST="${PG_HOST:-127.0.0.1}" PG_PORT="${PG_PORT:-5434}" \
    bash ops/migrate.sh
restore_migration_workers
trap - EXIT
log "Migrations done."

# ─────────────────────────────────────────────────────────────────────────────
# 4b. TrainingAcademy post-migrate (spec 068 / C28) — config seed + score extract
#
# Config tables (C1 / mig 148):
#   Seeded INSIDE 148_academy_schema_and_config_seed.sql
#   (TrainingAcademy.course_config / training_matrix / learner_exclusion_list,
#   ON CONFLICT DO NOTHING). architecture.md's
#   `python scripts/backfill_academy_config.py` sketch is NOT implemented —
#   C1 owns the seed; do not invent a second path.
#   Migs 148–151 (C1–C4) land via the migrate.sh call above.
#
# Score extract (C2 / PW2 / F10 / mig 149):
#   Columns score/max_score/attempts are nullable after the ALTER; the
#   one-shot worker promotes values from raw_payload JSONB. Runs INSIDE the
#   built app image — the host interpreter is NOT the application runtime
#   (2026-07-21 deploy halt after PR #136: host `python3` lacks typer;
#   `voc-ct-voc-orchestrator:latest` imports typer + psycopg, probed live on
#   the VPS). This exact docker run command went green in --dry-run
#   (6,912 eligible rows, exit 0); deploy runs it WITHOUT --dry-run.
#
#   Wiring: one-off container on the compose network voc-ct_voc-ct-net;
#   --env-file .env supplies VOC_PG_* passwords; the emptied DATABASE_URL*
#   overrides plus PG_HOST=voc-ct-db / PG_PORT=5432 / PG_USER_TRAINING=
#   voc_training select the training role against the in-cluster DB
#   endpoint (src.lib.sync_db composes voc_training via
#   VOC_PG_TRAINING_PASSWORD).
#
#   batch-size 1000 = architecture.md deploy checklist step 3 (C2 default
#   is 500; deploy uses the architecture value).
#   Fail-closed: non-zero container/backfill exit aborts deploy
#   (set -e + explicit check).
# ─────────────────────────────────────────────────────────────────────────────
log "TrainingAcademy (spec 068): config seed = mig 148 (already applied above)"
log "TrainingAcademy (spec 068): score backfill — docker run voc-ct-voc-orchestrator:latest python -m src.workers.backfill_scores --batch-size 1000"
if ! docker run --rm --network voc-ct_voc-ct-net --env-file .env \
    -e DATABASE_URL= -e WORKER_DATABASE_URL= -e DATABASE_URL_TRAINING= \
    -e PG_HOST=voc-ct-db -e PG_PORT=5432 -e PG_USER_TRAINING=voc_training \
    voc-ct-voc-orchestrator:latest \
    python -m src.workers.backfill_scores --batch-size 1000; then
    echo "[deploy.sh] ERROR: TrainingAcademy score backfill (C2) failed." >&2
    echo "[deploy.sh]        Fix: ensure mig 149 applied + VOC_PG_TRAINING_PASSWORD set in .env," >&2
    echo "[deploy.sh]        then re-run: docker run --rm --network voc-ct_voc-ct-net --env-file .env -e DATABASE_URL= -e WORKER_DATABASE_URL= -e DATABASE_URL_TRAINING= -e PG_HOST=voc-ct-db -e PG_PORT=5432 -e PG_USER_TRAINING=voc_training voc-ct-voc-orchestrator:latest python -m src.workers.backfill_scores --batch-size 1000" >&2
    exit 1
fi
log "TrainingAcademy score backfill done."

# ─────────────────────────────────────────────────────────────────────────────
# 4c. NPS watermark bootstrap — idempotent seed for fail-closed safety
#
# Fail-closed discipline (salvage/nps-fail-closed branch):
#   read_watermark() in scripts/nps_sheet_daily_sync.py raises FileNotFoundError
#   if the watermark file is missing, rather than silently using a hardcoded
#   default. This prevents silent data re-processing on fresh VPS deploys.
#
# On fresh VPS, the watermark file doesn't exist → systemd voc-ct-nps-sheet-sync
# timer fires → read_watermark() raises → timer fails exit 1 → NPS data doesn't
# flow. This step seeds the file ONCE on first deploy, allowing fail-closed
# to work as designed (raise on missing = missing is a precondition error).
#
# Idempotent: if watermark already exists, skip (never overwrite — preserves
# resumption across redeploys). Only seed on fresh VPS.
# ─────────────────────────────────────────────────────────────────────────────
STATE_DIR="/opt/voc-control-tower/state"
WATERMARK_FILE="${STATE_DIR}/nps_sheet_watermark.txt"
CANONICAL_WATERMARK="2026-05-28 06:32:48.608102000"

log "NPS watermark bootstrap (fail-closed safety)..."
mkdir -p "${STATE_DIR}"
if [[ ! -f "${WATERMARK_FILE}" ]]; then
    printf "%s" "${CANONICAL_WATERMARK}" > "${WATERMARK_FILE}"
    log "  Seeded ${WATERMARK_FILE}"
else
    log "  ${WATERMARK_FILE} already exists — preserving (resumption across redeploys)"
fi

# ─────────────────────────────────────────────────────────────────────────────
# 5. Bring up application services
# ─────────────────────────────────────────────────────────────────────────────
log "docker compose up application services (specific tier)"
docker compose up -d freshdesk-webhook voc-orchestrator email-dispatch

# G-guard B (Mohan 2026-05-17, 09:10 park carryover): restart-all. The
# 3-service `up -d` above only covers the core tier; auth-gate, specialist-360-api,
# voc-complaints-api, hub-org-api, request-journey-api, telephony-provider-api,
# case-summary, audit-api, freshdesk-recent, social-media-api, adhoc-api,
# coc-catalog-api, nps-api, penalty-api, roster-api are NOT listed and stay
# on whatever image they had when last started. After `docker compose build`
# in step 2, the IMAGES are updated but containers running OLD images aren't
# recreated automatically. This catch-all `up -d --build` ensures every
# service in docker-compose.yml is brought up; new images propagate via the
# standard compose-up recreate-if-config-changed rule. Pass
# DEPLOY_FORCE_RECREATE=1 to force-recreate EVERY container (heavyweight —
# only on schema-changing deploys).
if [[ "${DEPLOY_FORCE_RECREATE:-0}" == "1" ]]; then
    log "DEPLOY_FORCE_RECREATE=1 — recreating EVERY container"
    docker compose up -d --build --force-recreate
else
    log "G-guard B: docker compose up -d --build (catch-all for other services)"
    docker compose up -d --build
fi
log "Services started."

# Bind-mounted Prometheus files change on disk without changing the running
# process configuration. Always use the enabled lifecycle endpoint after
# compose convergence. This also closes the interrupted-deploy gap where a
# pre/post git hash would no longer reveal that a reload is pending.
reload_prometheus

# ─────────────────────────────────────────────────────────────────────────────
# 5b. Restart nginx-proxy — flushes cached upstream DNS.
#
# Why this is mandatory (incident, 2026-05-16 iter-5):
#   `docker compose up -d` (step 5 above) may recreate containers like
#   voc-ct-auth-gate with a new internal IP on voc-ct-net. nginx-proxy
#   caches upstream DNS at startup (per ~/.claude/rules/gotchas-docker-vps.md),
#   so it keeps routing https://app.example.org/* to the OLD IP. Public
#   URLs return HTTP 500 until nginx-proxy is restarted. The bug bit
#   silently after iter-5 deploy and was fixed by manual
#   `ssh ops_host 'docker restart nginx-proxy'`. Automating closes the
#   honor-system gap — same pattern as ops/deploy-voc-service.sh step 4.
#
# Mechanism (not intention): FULL restart, not reload. nginx -s reload
# does not flush the DNS cache.
# ─────────────────────────────────────────────────────────────────────────────
log "Restarting nginx-proxy (flushes upstream DNS cache)"
if docker ps --format '{{.Names}}' | grep -q '^nginx-proxy$'; then
    if ! docker restart nginx-proxy; then
        echo "[deploy.sh] ERROR: docker restart nginx-proxy failed." >&2
        exit 1
    fi
    log "  Sleeping 5s for nginx-proxy to settle..."
    sleep 5
    # Health check via the public hostname — proves end-to-end DNS + routing.
    # Endpoint chosen because auth-gate provides /healthz under the public
    # vhost without requiring a cookie (per ops/nginx/app.example.org.conf).
    PUBLIC_HEALTHZ_URL="${PUBLIC_HEALTHZ_URL:-https://app.example.org/healthz}"
    log "  Probing ${PUBLIC_HEALTHZ_URL}"
    if ! curl -fsS --max-time 10 "${PUBLIC_HEALTHZ_URL}" > /dev/null; then
        echo "[deploy.sh] ERROR: public health check FAILED at ${PUBLIC_HEALTHZ_URL}." >&2
        echo "[deploy.sh]        nginx-proxy may not be routing to a healthy upstream." >&2
        exit 1
    fi
    log "  ${PUBLIC_HEALTHZ_URL} → OK"
else
    log "  nginx-proxy container not running on this host — skipping restart."
fi

# ─────────────────────────────────────────────────────────────────────────────
# 6. Reload launchd plists (cron workers) — LOCAL MAC DEV ONLY
# ─────────────────────────────────────────────────────────────────────────────
PLIST_SRC_DIR="${REPO_DIR}/ops/launchd.archive"
LAUNCH_AGENTS_DIR="${HOME}/Library/LaunchAgents"

# GUARD: All scheduler units come from ops/systemd/ on production (VPS).
# launchd is reference-only for local Mac development. VPS uses systemd timers
# (provisioned out-of-band). Guard avoids `launchctl: command not found` error
# on Linux VPS deploys (2026-05-16 incident, captured in session park).
if [[ -d "${PLIST_SRC_DIR}" ]] && command -v launchctl >/dev/null 2>&1; then
    log "Reloading launchd plists from ${PLIST_SRC_DIR} (local dev reference only)..."
    mkdir -p "${LAUNCH_AGENTS_DIR}"
    for plist in "${PLIST_SRC_DIR}"/*.plist; do
        [[ -f "${plist}" ]] || continue
        label="$(basename "${plist}" .plist)"
        dest="${LAUNCH_AGENTS_DIR}/$(basename "${plist}")"

        # Copy (update) plist to LaunchAgents
        cp "${plist}" "${dest}"

        # Unload if loaded (ignore error — may not be loaded yet)
        launchctl unload "${dest}" 2>/dev/null || true
        # Load fresh
        launchctl load "${dest}"
        log "  Loaded: ${label}"
    done
    log "launchd plists reloaded (local dev reference only)."
elif [[ ! -d "${PLIST_SRC_DIR}" ]]; then
    log "No ops/launchd.archive/ directory found — skipping launchd reload (expected on VPS)."
else
    log "launchctl not available (Linux VPS — systemd timers managed out-of-band)."
fi

# ─────────────────────────────────────────────────────────────────────────────
# 7. Smoke verification
# ─────────────────────────────────────────────────────────────────────────────
log "Running ops/verify.sh..."
bash ops/verify.sh

log "Deploy complete."
exit 0
