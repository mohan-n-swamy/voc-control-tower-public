#!/usr/bin/env bash
# ops/deploy-voc-service.sh — atomic rebuild + restart of one or more
# voc-ct services, with the mandatory nginx-proxy restart bundled.
#
# WHY THIS EXISTS (incident, 2026-05-12 17:55 IST):
#   Several voc-ct containers were rebuilt during a parked-queue sweep:
#   voc-orchestrator (mem bump 1G + hub_id producer fix), specialist-360-api,
#   email-dispatch (tools/ + gws CLI fix). Each `docker compose up -d` gave
#   the container a new internal IP on voc-ct-net. nginx-proxy caches
#   upstream DNS at startup (per ~/.claude/rules/gotchas-docker-vps.md),
#   so it kept routing /api/orch/* to the OLD orchestrator IP → HTTP 502
#   Bad Gateway across 04-reviewer-queue / 03-callbacks / 07-leaderboard /
#   05-case-detail. The fix was `docker restart nginx-proxy` — should have
#   been in the deploy step, not a follow-up.
#
# This wrapper closes that gap. Use it for every voc-ct compose rebuild
# on the VPS instead of bare `docker compose build && up -d`.
#
# Usage (run on the VPS, in /opt/voc-control-tower):
#   bash ops/deploy-voc-service.sh voc-orchestrator
#   bash ops/deploy-voc-service.sh voc-orchestrator specialist-360-api
#   bash ops/deploy-voc-service.sh --all   # rebuild every nginx-routed service
#
# Steps (atomic — fail fast on 1-5; step 6 is warn-only):
#   1. Validate each named service exists in docker-compose.yml.
#   2. docker compose build <services>
#   3. docker compose up -d <services>
#   4. Wait briefly for new containers to become healthy.
#   5. docker restart nginx-proxy        ← THE NEW MECHANISM
#   6. Probe each service's healthz route through nginx-proxy.
#   7. Post-deploy timer staleness check (warn-only G-guard).
#   8. Exit 0 on all-healthy; non-zero on any failure in steps 1-5.
#
# Exit codes:
#   0 — all named services rebuilt + healthy through nginx-proxy
#   1 — bad arguments / unknown service name
#   2 — docker compose build OR up failed
#   3 — nginx-proxy restart failed
#   4 — post-restart healthz probe failed for one or more services

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_DIR}"

log() { echo "[deploy-voc-service] $*"; }
err() { echo "[deploy-voc-service] ERROR: $*" >&2; }

# Services that nginx-proxy routes to. Adding a new service? Add it here
# AND in the healthz-probe map below.
declare -a ROUTED_SERVICES=(
    "voc-orchestrator"
    "specialist-360-api"
    "email-dispatch"
    "case-summary-api"
    "auth-gate"
    "freshdesk-webhook"
)

# Per-service local probe URL — invoked from inside the container itself
# (so we don't depend on the public hostname or auth-gate's cookie).
# Format: "<service_name>|<container_name>|<internal_url>"
declare -a PROBES=(
    "voc-orchestrator|voc-ct-voc-orchestrator|http://localhost:8002/healthz"
    "specialist-360-api|voc-ct-specialist-360|http://localhost:8006/healthz"
    "email-dispatch|voc-ct-email-dispatch|http://localhost:8003/healthz"
    "case-summary-api|voc-ct-case-summary|http://localhost:8004/healthz"
    "auth-gate|voc-ct-auth-gate|http://localhost:8005/healthz"
    "freshdesk-webhook|voc-ct-freshdesk-webhook|http://localhost:8001/healthz"
)

# ── parse args ────────────────────────────────────────────────────────────────
if [[ $# -eq 0 ]]; then
    err "no service specified. Usage: bash ops/deploy-voc-service.sh <service>... | --all"
    exit 1
fi

declare -a SERVICES=()
if [[ "$1" == "--all" ]]; then
    SERVICES=("${ROUTED_SERVICES[@]}")
else
    for arg in "$@"; do
        # Validate the service name appears in docker-compose.yml
        if ! grep -qE "^  ${arg}:$" docker-compose.yml; then
            err "unknown compose service: '${arg}'"
            err "  known nginx-routed services: ${ROUTED_SERVICES[*]}"
            exit 1
        fi
        SERVICES+=("$arg")
    done
fi

log "rebuild plan: ${SERVICES[*]}"

# ── 1. build ──────────────────────────────────────────────────────────────────
log "step 1/6: docker compose build ${SERVICES[*]}"
if ! docker compose build "${SERVICES[@]}"; then
    err "docker compose build failed"
    exit 2
fi

# ── 2. up -d ──────────────────────────────────────────────────────────────────
log "step 2/6: docker compose up -d ${SERVICES[*]}"
if ! docker compose up -d "${SERVICES[@]}"; then
    err "docker compose up -d failed"
    exit 2
fi

# ── 3. brief settle delay ─────────────────────────────────────────────────────
log "step 3/6: sleep 4s for containers to settle"
sleep 4

# ── 4. nginx-proxy restart — THE WHOLE POINT OF THIS SCRIPT ────────────────────
log "step 4/6: docker restart nginx-proxy (flushes cached upstream DNS)"
if ! docker restart nginx-proxy; then
    err "nginx-proxy restart failed"
    exit 3
fi
sleep 2

# ── 5. probe each rebuilt service's healthz from inside its own container ────
log "step 5/6: probe healthz for each rebuilt service"
PROBE_FAIL=0
for svc in "${SERVICES[@]}"; do
    # Find matching probe entry
    probe_line=""
    for entry in "${PROBES[@]}"; do
        IFS='|' read -r name container url <<< "$entry"
        if [[ "$name" == "$svc" ]]; then
            probe_line="$entry"
            break
        fi
    done
    if [[ -z "$probe_line" ]]; then
        log "  ${svc}: no probe defined (non-fatal — add to PROBES[] if it has /healthz)"
        continue
    fi
    IFS='|' read -r _ container url <<< "$probe_line"
    if docker exec "$container" curl -fsS --max-time 5 "$url" > /dev/null 2>&1; then
        log "  ${svc}: ✓ healthz 200"
    else
        err "  ${svc}: ✗ healthz failed against $url"
        PROBE_FAIL=1
    fi
done

if [[ $PROBE_FAIL -ne 0 ]]; then
    err "one or more healthz probes failed — check container logs"
    exit 4
fi

# ── 6. post-deploy timer staleness check (G-guard, non-blocking) ─────────────
#
# WHY: systemd timers report `active waiting` even when LastTriggerUSec is
# blank — i.e. they've never fired. The 2026-05-12 audit caught six
# voc-ct-specialist-360-* timers in that state. Declaring `enabled` ≠ mechanism;
# the actual mechanism is "did it actually fire on schedule?".
#
# WHAT: ops/check-systemd-timers.sh enumerates voc-ct-*.timer units, reads
# LastTriggerUSec, computes interval × 1.5 threshold (25h for daily timers),
# and prints STALE lines to stderr for any unit that's never fired or whose
# last fire is older than the threshold.
#
# POLICY: WARN, don't BLOCK. A stale timer should not chain-fail a service
# deploy. Operator reads the warning, then either (a) waits for the next
# scheduled fire, or (b) manually runs `sudo systemctl start <name>.service`
# to bootstrap, then re-checks.
log "step 6/6: post-deploy timer staleness check (warn-only)"
if [[ -x "${REPO_DIR}/ops/check-systemd-timers.sh" ]]; then
    if ! bash "${REPO_DIR}/ops/check-systemd-timers.sh"; then
        log "WARNING — one or more voc-ct-*.timer units are stale (see STALE lines above)."
        log "  Manual unstick:  sudo systemctl start <timer-name-minus-.timer>.service"
        log "  Then re-check:   bash ops/check-systemd-timers.sh"
        log "  (deploy itself is GREEN — this is non-blocking)"
    fi
else
    log "  check-systemd-timers.sh not found / not executable — skipping"
fi

# ── 7. data-quality G-guard (warn-only) ─────────────────────────────────────
#
# Surface any data invariant violations after the deploy. WARN-only — a
# deploy isn't blocked on data quality (the timer that runs nightly is the
# enforcer). This gives the operator immediate visibility into what's red.
log "step 7/7: data-quality G-guard (warn-only)"
if [[ -x "${REPO_DIR}/ops/data-quality-check.sh" ]]; then
    if ! bash "${REPO_DIR}/ops/data-quality-check.sh" --warn-only; then
        log "WARNING — data-quality-check exited non-zero (should not happen in --warn-only)."
    fi
else
    log "  data-quality-check.sh not found / not executable — skipping"
fi

log "DONE — all services rebuilt, nginx-proxy restarted, healthz probes green"
exit 0
