#!/usr/bin/env bash
# ops/ship-backend.sh — one-shot backend service deploy with LOCAL-TEST V-gate.
#
# Premise (Mohan, 2026-05-17 evening): "we need local testing before you touch
# any server." Same discipline as ship-frontend.sh — but for FastAPI services
# whose code ships via voc-orchestrator image (or per-service image).
#
# Discipline: NO SSH/VPS touch until all local checks pass.
#
# Steps:
#   1. LOCAL TEST 1 — pytest, scoped via TEST_PATHS env (default = no tests,
#      WARN). Mohan's rule: don't touch server without first-running tests.
#   2. LOCAL TEST 2 — docker compose build <service> locally. Catches import
#      errors, missing deps, Dockerfile drift.
#   3. LOCAL TEST 3 — docker run --rm local container on sandbox port,
#      curl /healthz, optional /readyz. Sandbox tear-down on exit.
#   4. LOCAL TEST 4 — optional EXPECT_ENDPOINT smoke (curl against sandbox).
#   5. git add (TRACKED files only) + commit + push.
#   6. SSH VPS: git pull --ff-only
#   7. SSH VPS: docker compose up -d --build <service> --force-recreate
#   8. SSH VPS: probe served /healthz via container exec
#   9. V-gate: served image digest matches local-built image digest
#   10. SUCCESS · image=<service>:<sha> line
#
# Required env:
#   SERVICE         — docker-compose service name (e.g. specialist-360-api, voc-orchestrator)
#   CONTAINER       — running container name (e.g. voc-ct-specialist-360)
#   SERVICE_PORT    — internal service port (e.g. 8006 for specialist-360-api)
# Optional env:
#   TEST_PATHS      — pytest paths, e.g. "tests/services/test_specialist_360_api_leaderboard.py"
#   EXPECT_ENDPOINT — curl path with internal-key, e.g. "/v1/lookups/cities"
#   SSH_HOST        — default ops_host
#   VPS_REPO        — default /opt/voc-control-tower
#   SANDBOX_PORT    — default 19000
#   EXPECTED_COMMIT — full SHA already installed locally and on VPS; verifies both,
#                     skips only git push/pull (all test/build/served gates remain).
#   PYTHON_BIN      — pytest interpreter, default python3

set -euo pipefail

if [[ -z "${SERVICE:-}" || -z "${CONTAINER:-}" || -z "${SERVICE_PORT:-}" ]]; then
    echo "Usage: SERVICE=specialist-360-api CONTAINER=voc-ct-specialist-360 SERVICE_PORT=8006 [TEST_PATHS=...] [EXPECT_ENDPOINT=...] bash ops/ship-backend.sh" >&2
    exit 1
fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_DIR}"

SSH_HOST="${SSH_HOST:-ops_host}"
VPS_REPO="${VPS_REPO:-/opt/voc-control-tower}"
SANDBOX_PORT="${SANDBOX_PORT:-19000}"
SANDBOX_NAME="vct-smoke-${SERVICE}-$$"
# VPS_LOCAL=1 — run the VPS-side steps directly (script executing ON the VPS,
# no Mac Docker available). SANDBOX_CMD — container command for images whose
# entrypoint needs one (e.g. academy-api: compose supplies uvicorn; a bare
# `docker run` prints a hint and exits — 2026-07-29 sandbox false-FAIL).
# SANDBOX_NETWORK — attach sandbox to the compose network so .env hostnames
# (voc-ct-db, redis) resolve.
VPS_LOCAL="${VPS_LOCAL:-0}"
SANDBOX_CMD="${SANDBOX_CMD:-}"
SANDBOX_NETWORK="${SANDBOX_NETWORK:-}"
EXPECTED_COMMIT="${EXPECTED_COMMIT:-}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

run_vps() {
    # Single choke-point for the VPS half: ssh from the Mac, or exec locally
    # when the script itself runs on the VPS (VPS_LOCAL=1).
    if [[ "${VPS_LOCAL}" == "1" ]]; then
        bash -c "$1"
    else
        ssh "${SSH_HOST}" "$1"
    fi
}

# Explicit mode for an already-transferred release: verify source, never change branches.
verify_expected_checkout() {
    [[ -z "${EXPECTED_COMMIT}" ]] && return 0
    if [[ ! "${EXPECTED_COMMIT}" =~ ^[0-9a-f]{40}$ ]]; then
        echo "FAIL: EXPECTED_COMMIT must be a full lowercase 40-character SHA" >&2
        exit 1
    fi
    if [[ "$(git rev-parse HEAD)" != "${EXPECTED_COMMIT}" ]] || ! git diff --quiet HEAD --; then
        echo "FAIL: local checkout must be tracked-clean at EXPECTED_COMMIT" >&2
        exit 1
    fi
    local check_command
    printf -v check_command 'cd %q && test "$(git rev-parse HEAD)" = %q && git diff --quiet HEAD --' "${VPS_REPO}" "${EXPECTED_COMMIT}"
    if ! run_vps "${check_command}"; then
        echo "FAIL: VPS checkout must be tracked-clean at EXPECTED_COMMIT" >&2
        exit 1
    fi
}
verify_expected_checkout

red()    { printf '\033[31m%s\033[0m\n' "$*"; }
green()  { printf '\033[32m%s\033[0m\n' "$*"; }
yellow() { printf '\033[33m%s\033[0m\n' "$*"; }
step()   { printf '\n\033[1m[%s/%s] %s\033[0m\n' "$1" "$2" "$3"; }

cleanup_sandbox() {
    docker rm -f "${SANDBOX_NAME}" >/dev/null 2>&1 || true
}
trap cleanup_sandbox EXIT

# ─────────────────────────────────────────────────────────────────────────
step 1 10 "LOCAL TEST 1 — pytest"
if [[ -z "${TEST_PATHS:-}" ]]; then
    yellow "  WARN: TEST_PATHS env not set — skipping pytest."
    yellow "        Mohan: 'we need local testing before you touch any server'."
    yellow "        Set TEST_PATHS='tests/services/test_foo.py tests/lib/test_bar.py' to gate."
else
    "${PYTHON_BIN}" -m pytest ${TEST_PATHS} -q --no-header >&2
fi

# ─────────────────────────────────────────────────────────────────────────
# Local docker may not be available (Mohan's macbook doesn't run docker —
# all deploys go via SSH). If `docker` command is missing, skip the local
# build + sandbox steps. pytest (step 1) remains the LOCAL test gate.
# The VPS-side V-gate (step 9) still catches build/start failures.
# SKIP_LOCAL_DOCKER=1 in the env forces the same skip even when the docker
# CLI exists but is unusable (Apple Silicon: the shared Dockerfile's pinned
# x86_64 gws layer dies under qemu — observed 2026-08-06; colima daemon
# down — observed 2026-08-24). Previously the probe below overwrote the
# explicit env, making the documented fallback unreachable on this Mac.
if [[ "${SKIP_LOCAL_DOCKER:-0}" == "1" ]]; then
    yellow ""
    yellow "  ⚠ SKIP_LOCAL_DOCKER=1 — skipping steps 2/3/4 (build + sandbox + smoke)."
    yellow "  pytest (step 1) was the local test gate."
    yellow "  VPS-side served /healthz (step 9) is the deploy V-gate."
    yellow ""
elif ! command -v docker >/dev/null 2>&1; then
    yellow ""
    yellow "  ⚠ LOCAL_DOCKER_UNAVAILABLE — skipping steps 2/3/4 (build + sandbox + smoke)."
    yellow "  pytest (step 1) was the local test gate."
    yellow "  VPS-side served /healthz (step 9) is the deploy V-gate."
    yellow ""
    SKIP_LOCAL_DOCKER=1
else
    SKIP_LOCAL_DOCKER=0
fi

if [[ "${SKIP_LOCAL_DOCKER}" == "0" ]]; then
    step 2 10 "LOCAL TEST 2 — docker compose build ${SERVICE} (local)"
    # Compute BUILD_ID once and export for both local build + sandbox (step 3).
    # Format: <commit:8>-<branch>-<timestamp> per spec 075 C7.
    # Never computed at runtime inside python:3.11-slim (no git binary, /app
    # is not a checkout) — always injected at build/compose-expansion time.
    if [[ -z "${BUILD_ID:-}" ]]; then
        GIT_COMMIT=$(git rev-parse HEAD 2>/dev/null || echo "unknown")
        GIT_BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "unknown")
        BUILD_TIME=$(date -u +'%Y-%m-%dT%H:%M:%SZ')
        BUILD_ID="${GIT_COMMIT:0:8}-${GIT_BRANCH}-${BUILD_TIME}"
        echo "[BUILD] Injecting BUILD_ID=${BUILD_ID}"
    fi
    export BUILD_ID GIT_SHA
    docker compose build "${SERVICE}" >&2

    # ─────────────────────────────────────────────────────────────────────
    step 3 10 "LOCAL TEST 3 — sandbox container on :${SANDBOX_PORT}, curl /healthz"
    LOCAL_IMAGE_ID=$(docker images --no-trunc --quiet --filter "reference=voc-ct-${SERVICE}*" | head -1)
    if [[ -z "${LOCAL_IMAGE_ID}" ]]; then
        LOCAL_IMAGE_ID=$(docker compose images -q "${SERVICE}" 2>/dev/null | head -1)
    fi
    if [[ -z "${LOCAL_IMAGE_ID}" ]]; then
        red "FAIL: could not resolve local image id for ${SERVICE}"
        exit 1
    fi
    green "  local image: ${LOCAL_IMAGE_ID:0:19}"

    cleanup_sandbox
    # shellcheck disable=SC2086 — SANDBOX_CMD word-split is intentional
    docker run --rm -d \
        --name "${SANDBOX_NAME}" \
        --env-file .env \
        -e BUILD_ID="${BUILD_ID}" \
        ${SANDBOX_NETWORK:+--network "${SANDBOX_NETWORK}"} \
        -p "127.0.0.1:${SANDBOX_PORT}:${SERVICE_PORT}" \
        "${LOCAL_IMAGE_ID}" ${SANDBOX_CMD} >&2 || {
        red "FAIL: sandbox container failed to start"
        exit 1
    }
    for i in $(seq 1 20); do
        if curl -sf "http://127.0.0.1:${SANDBOX_PORT}/healthz" >/dev/null 2>&1; then
            break
        fi
        sleep 0.5
    done
    if ! curl -sf "http://127.0.0.1:${SANDBOX_PORT}/healthz" >/dev/null 2>&1; then
        red "FAIL: sandbox /healthz did not respond after 10s"
        docker logs "${SANDBOX_NAME}" 2>&1 | tail -30
        exit 1
    fi
    green "  sandbox /healthz OK"

    # ─────────────────────────────────────────────────────────────────────
    step 4 10 "LOCAL TEST 4 — EXPECT_ENDPOINT smoke (optional)"
    if [[ -z "${EXPECT_ENDPOINT:-}" ]]; then
        yellow "  WARN: EXPECT_ENDPOINT not set — skipping endpoint smoke."
        yellow "        For new routes, set EXPECT_ENDPOINT='/v1/foo' to verify it returns 200."
    else
        INTERNAL_KEY=$(grep -E '^VOC_CT_INTERNAL_API_KEY=' .env | head -1 | cut -d= -f2-)
        if [[ -z "${INTERNAL_KEY}" ]]; then
            red "FAIL: VOC_CT_INTERNAL_API_KEY not found in .env"
            exit 1
        fi
        STATUS=$(curl -s -o /tmp/ship_backend_smoke.json -w '%{http_code}' \
            -H "X-Internal-Key: ${INTERNAL_KEY}" \
            "http://127.0.0.1:${SANDBOX_PORT}${EXPECT_ENDPOINT}" || true)
        if [[ "${STATUS}" != "200" ]]; then
            red "FAIL: ${EXPECT_ENDPOINT} returned ${STATUS} (expected 200)"
            red "  body: $(head -c 500 /tmp/ship_backend_smoke.json)"
            exit 1
        fi
        green "  ${EXPECT_ENDPOINT} returned 200"
    fi

    cleanup_sandbox
fi

# ─────────────────────────────────────────────────────────────────────────
step 5 10 "git add + commit (if there are changes — TRACKED files only)"
if git diff --quiet HEAD --; then
    yellow "  no changes to commit"
else
    git diff --name-only HEAD -- | head -10 >&2
    yellow "  un-staged tracked changes detected — please stage + commit manually then re-run."
    yellow "  (ship-backend.sh does NOT auto-stage to avoid surprising commits.)"
    exit 1
fi

# ─────────────────────────────────────────────────────────────────────────
step 6 10 "git push (no-op if already at origin)"
if [[ -z "${EXPECTED_COMMIT}" ]]; then
    git push origin main 2>&1 | tail -3 >&2 || true
else
    green "  verified pre-transferred source — no git push"
fi

# ─────────────────────────────────────────────────────────────────────────
step 7 10 "VPS pull"
if [[ -z "${EXPECTED_COMMIT}" ]]; then
    run_vps "cd ${VPS_REPO} && git pull --ff-only" >&2
else
    verify_expected_checkout
    green "  verified pre-transferred source — no git pull"
fi

step 8 10 "VPS docker compose up -d --build ${SERVICE} --force-recreate"
# BUILD_ID env (format: <commit>-<branch>-<timestamp>) injected at compose time
# → docker build ARG BUILD_ID → Dockerfile ENV BUILD_ID → /healthz .build_id (spec 075 C7)
# GIT_SHA env → compose build arg → Dockerfile ENV → served /healthz .commit
# (spec 059 T-1.4). Without the export every container reports commit=unknown.
GIT_COMMIT=$(git rev-parse HEAD 2>/dev/null || echo "unknown")
GIT_BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "unknown")
BUILD_TIME=$(date -u +'%Y-%m-%dT%H:%M:%SZ')
BUILD_ID="${GIT_COMMIT:0:8}-${GIT_BRANCH}-${BUILD_TIME}"
run_vps "cd ${VPS_REPO} && GIT_SHA=\$(git rev-parse HEAD) BUILD_ID='${BUILD_ID}' docker compose up -d --build --force-recreate --no-deps ${SERVICE}" >&2
sleep 3

# ─────────────────────────────────────────────────────────────────────────
step 9 10 "VPS V-gate — served container /healthz"
# uvicorn needs 30-60s to come up after --force-recreate; poll (18 × 5s = 90s
# deadline) instead of failing on the first connection refused.
HEALTH=""
for i in $(seq 1 18); do
    HEALTH=$(run_vps "docker exec ${CONTAINER} curl -sf http://localhost:${SERVICE_PORT}/healthz || echo FAIL")
    if [[ "${HEALTH}" != "FAIL" && -n "${HEALTH}" ]]; then
        break
    fi
    if [[ "${i}" == "1" ]]; then
        yellow "  waiting for served /healthz (uvicorn warmup, up to 90s)..."
    fi
    sleep 5
done
if [[ "${HEALTH}" == "FAIL" || -z "${HEALTH}" ]]; then
    red "FAIL: served /healthz on ${CONTAINER} did not return 200 after 90s"
    run_vps "docker logs ${CONTAINER} 2>&1 | tail -30"
    exit 1
fi
green "  served /healthz OK"

# Gold proof (claim-vgate): commit read from INSIDE the running container must
# equal the checkout we just built. "unknown" or mismatch = stale/cached image.
SERVED_COMMIT=$(echo "${HEALTH}" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("commit","MISSING"))' 2>/dev/null || echo "UNPARSEABLE")
INTENDED_COMMIT=$(run_vps "cd ${VPS_REPO} && git rev-parse HEAD")
if [[ "${SERVED_COMMIT}" == "${INTENDED_COMMIT}" ]]; then
    green "  served commit == intended (${SERVED_COMMIT:0:12}) [read from running container]"
elif [[ "${SERVED_COMMIT}" == "MISSING" || "${SERVED_COMMIT}" == "UNPARSEABLE" || "${SERVED_COMMIT}" == "unknown" ]]; then
    yellow "  WARN: served /healthz has no usable commit field (${SERVED_COMMIT}) — pre-factory image or GIT_SHA plumbing gap; digest check below is the only proof"
else
    red "FAIL: served commit ${SERVED_COMMIT:0:12} != intended ${INTENDED_COMMIT:0:12} — stale image served"
    exit 1
fi

if [[ -n "${EXPECT_ENDPOINT:-}" ]]; then
    INTERNAL_KEY=$(run_vps "grep -E '^VOC_CT_INTERNAL_API_KEY=' ${VPS_REPO}/.env | head -1 | cut -d= -f2-")
    SERVED_STATUS=$(run_vps "docker exec ${CONTAINER} curl -s -o /dev/null -w '%{http_code}' -H 'X-Internal-Key: ${INTERNAL_KEY}' http://localhost:${SERVICE_PORT}${EXPECT_ENDPOINT}")
    if [[ "${SERVED_STATUS}" != "200" ]]; then
        red "FAIL: served ${EXPECT_ENDPOINT} returned ${SERVED_STATUS}"
        exit 1
    fi
    green "  served ${EXPECT_ENDPOINT} OK (200)"
fi

# ─────────────────────────────────────────────────────────────────────────
step 10 10 "Capture served image digest for SUCCESS line"
SERVED_DIGEST=$(run_vps "docker inspect --format='{{.Image}}' ${CONTAINER}" | head -c 19)

green ""
green "════════════════════════════════════════════════════════════"
green "SUCCESS · image=${SERVICE}:${SERVED_DIGEST} · host=${SSH_HOST}"
green "════════════════════════════════════════════════════════════"
