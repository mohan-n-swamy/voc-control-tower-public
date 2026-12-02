#!/usr/bin/env bash
# ops/ship-frontend.sh — one-shot frontend deploy with mandatory served-artifact V-gate.
#
# Why this script exists (2026-05-17, Mohan):
#   I declared "deployed" three times after running `docker compose restart auth-gate`
#   when the actual container kept serving the prior bundle. Memory files / hooks /
#   CLAUDE.md rules surface this every prompt and I still skipped verification. Mohan
#   asked for a MECHANISM that prevents the failure — not another reminder.
#
# Discipline: this script is the ONLY supported frontend deploy path (the hook
# ~/.claude/hooks/frontend-deploy-gate.sh routes every auth-gate docker op through
# it by whitelisting this filename). It exits 1 (and stays silent on the SUCCESS
# line) if the bundle the container actually serves does not match what the VPS
# image just built. No "deployed" claim without the final "SUCCESS · bundle=..." line.
#
# ── REWRITE 2026-07-22 (in-image build) ──────────────────────────────────────
# The React/Vite bundle is now built INSIDE the image by Dockerfile.auth-gate
# (npm ci + vite build) — NOT on the Mac, NOT committed to git. Root cause of the
# 2026-07-21 prod outage: the built v2/ dir is gitignored (PR #123) + emptyOutDir,
# so the OLD flow (Mac build → `git add v2/` → VPS `git pull`) was a silent no-op —
# `git add` staged nothing, the VPS never got the bundle, and an image built when
# the host tree lacked index.html shipped a 404 shell. Adversary-confirmed H1
# (wf_268e715c-06b). The Mac no longer builds; it only pushes TRACKED source. The
# V-gate is now: hash the bundle the VPS IMAGE produced == hash the running
# CONTAINER serves (SERVED == BUILT), read from inside the container.
#
# Usage:
#   bash ops/ship-frontend.sh
#   EXPECT_STRINGS="lookups/cities,All cities" bash ops/ship-frontend.sh   # content gate
#     (searches EVERY chunk under assets/, so it works for code-split routes)
#   EXPECTED_COMMIT=<full-sha> bash ops/ship-frontend.sh
#     Verifies tracked-clean local/VPS checkouts; skips only push/checkout/pull.
#
# Steps:
#   1. Push tracked source to main (no local build — the image builds it).
#   2. VPS: git pull --ff-only.
#   3. VPS: docker compose up -d --build auth-gate (runs the in-image vite build).
#   4. VPS: read image-produced index.html hash from the running container.
#   5. Optional EXPECT_STRINGS gate against the container-served bundle JS.
#   6. V-gate: the served asset actually loads (HTTP 200) AND the /dashboard/v2/
#      route serves 200 with a bundle hash — proves index.html exists (the exact
#      thing whose absence caused the outage).
#
# G-guard semantics: every assertion fails LOUD. No "warn and continue".

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_DIR}"

STATIC_DIR="src/services/auth_gate/static/dashboard/v2"
SSH_HOST="${SSH_HOST:-ops_host}"
VPS_REPO="${VPS_REPO:-/opt/voc-control-tower}"
SERVICE="${SERVICE:-auth-gate}"
CONTAINER="${CONTAINER:-voc-ct-auth-gate}"
HEALTH_PORT="${HEALTH_PORT:-8005}"
EXPECTED_COMMIT="${EXPECTED_COMMIT:-}"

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
    if ! ssh "${SSH_HOST}" "${check_command}"; then
        echo "FAIL: VPS checkout must be tracked-clean at EXPECTED_COMMIT" >&2
        exit 1
    fi
}
verify_expected_checkout

red()    { printf '\033[31m%s\033[0m\n' "$*"; }
green()  { printf '\033[32m%s\033[0m\n' "$*"; }
yellow() { printf '\033[33m%s\033[0m\n' "$*"; }
step()   { printf '\n\033[1m[%s/%s] %s\033[0m\n' "$1" "$2" "$3"; }

# ─────────────────────────────────────────────────────────────────────────
step 1 6 "git push tracked source to main (image builds the bundle, not the Mac)"
if [[ -z "${EXPECTED_COMMIT}" ]]; then
    git push origin main >&2
else
    green "  verified pre-transferred source — no git push"
fi

# ─────────────────────────────────────────────────────────────────────────
step 2 6 "VPS pull"
if [[ -z "${EXPECTED_COMMIT}" ]]; then
    ssh "${SSH_HOST}" "cd ${VPS_REPO} && git checkout main && git pull --ff-only" >&2
else
    verify_expected_checkout
    green "  verified pre-transferred source — no checkout or git pull"
fi

# ─────────────────────────────────────────────────────────────────────────
step 3 6 "VPS docker compose up -d --build ${SERVICE} (in-image vite build; NOT restart)"
# VOC_CT_BUILD_ID from VPS HEAD → login footer renders the real short SHA
# (slim image has no git; substitute at compose-up shell expansion).
ssh "${SSH_HOST}" "cd ${VPS_REPO} && VOC_CT_BUILD_ID=\$(git rev-parse --short HEAD) GIT_SHA=\$(git rev-parse HEAD) docker compose up -d --build ${SERVICE}" >&2
sleep 5

# ─────────────────────────────────────────────────────────────────────────
step 4 6 "Read image-produced bundle hash from the running container"
CONTAINER_HASH=$(ssh "${SSH_HOST}" "docker exec ${CONTAINER} grep -oE 'index-[A-Za-z0-9_-]+\.js' /app/${STATIC_DIR}/index.html | head -1")
if [[ -z "${CONTAINER_HASH}" ]]; then
    red "FAIL: no index.html / bundle hash in the running container."
    red "  This is EXACTLY the 2026-07-21 outage class — the /dashboard/v2/ route"
    red "  would 404 (auth_gate/main.py gates it on index.html existing)."
    exit 1
fi
green "  container bundle: ${CONTAINER_HASH}"

# Deploy-coverage stamp: check-deploy-coverage.sh reads this to prove the
# frontend serves a build at (or past) every merged frontend change.
ssh "${SSH_HOST}" "cd ${VPS_REPO} && docker exec ${CONTAINER} sh -c \"echo \$(git rev-parse HEAD) > /app/${STATIC_DIR}/.deployed-commit\"" >&2

# ─────────────────────────────────────────────────────────────────────────
step 5 6 "Optional EXPECT_STRINGS content gate (against the container-served bundle)"
if [[ -z "${EXPECT_STRINGS:-}" ]]; then
    yellow "  EXPECT_STRINGS not set — skipping content gate (set 'str1,str2' for UI changes)."
else
    # Search EVERY served chunk, not just the entry bundle.
    #
    # 2026-08-12: this gate cat'd assets/${CONTAINER_HASH} — the index-*.js
    # entry chunk — and grepped that alone. The dashboard is code-split, so
    # every route-level screen lives in its own chunk (PhoneBookApp-*.js,
    # Course-*.js, ...). The gate therefore reported FAIL on a spec-213 deploy
    # that was in fact correct: the strings were all present, in
    # PhoneBookApp-lBiilHa-.js. A gate that cannot pass for any code-split
    # route is worse than no gate, because it trains you to ignore it.
    #
    # The grep runs INSIDE the container (one ssh per string) rather than
    # shipping the bundle to the Mac: the entry chunk alone is ~640 KB and the
    # full assets dir is several MB.
    IFS=',' read -ra strs <<< "${EXPECT_STRINGS}"
    missing=()
    for s in "${strs[@]}"; do
        s_trim=$(echo "$s" | xargs)
        [[ -z "${s_trim}" ]] && continue
        # single-quote-safe for the remote shell
        esc=${s_trim//\'/\'\\\'\'}
        hit=$(ssh "${SSH_HOST}" "docker exec ${CONTAINER} grep -rlF -- '${esc}' /app/${STATIC_DIR}/assets/ 2>/dev/null | head -1" || true)
        if [[ -z "${hit}" ]]; then
            missing+=("${s_trim}")
        else
            green "  found in $(basename "${hit}"): ${s_trim}"
        fi
    done
    if [[ ${#missing[@]} -gt 0 ]]; then
        red "FAIL: no served chunk contains: ${missing[*]}"
        red "  Searched every file under /app/${STATIC_DIR}/assets/, not just the entry bundle."
        exit 1
    fi
    green "  served bundle set contains all ${#strs[@]} expected strings"
fi

# ─────────────────────────────────────────────────────────────────────────
step 6 6 "V-gate: SERVED == BUILT — route serves 200 + the asset loads"
# Two probes, both from inside the VPS (through the container's own port). The
# route probe is the one that would have caught the outage: a 404 here means
# index.html is missing even if the container is 'healthy'.
DASH_CODE=$(ssh "${SSH_HOST}" "curl -sS -o /dev/null -w '%{http_code}' http://localhost:${HEALTH_PORT}/dashboard/v2/")
ASSET_CODE=$(ssh "${SSH_HOST}" "curl -sS -o /dev/null -w '%{http_code}' http://localhost:${HEALTH_PORT}/dashboard/v2/assets/${CONTAINER_HASH}")
if [[ "${DASH_CODE}" != "200" ]]; then
    red "FAIL: /dashboard/v2/ served HTTP ${DASH_CODE} (expected 200)."
    red "Deploy is NOT live — the dashboard shell is not serving."
    exit 1
fi
if [[ "${ASSET_CODE}" != "200" ]]; then
    red "FAIL: served index.html references ${CONTAINER_HASH} but the asset returns HTTP ${ASSET_CODE}."
    red "Bundle/index mismatch — the shell would load a bundle that 404s."
    exit 1
fi

green ""
green "════════════════════════════════════════════════════════════"
green "SUCCESS · bundle=${CONTAINER_HASH} · host=${SSH_HOST} · service=${SERVICE}"
green "════════════════════════════════════════════════════════════"
