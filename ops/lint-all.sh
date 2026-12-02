#!/usr/bin/env bash
# ops/lint-all.sh — aggregate lint runner for voc-control-tower.
#
# Runs all lint checks in sequence:
#   0. Scheduler tree consolidation guard — systemd files in ops/systemd/ only
#   1. ops/lint-plists.sh     — launchd plist XML validation (macOS plutil)
#   2. ops/lint-llm-cost-engineering.sh — LLM cost-engineering G-guard
#   3. ops/lint-snowflake-aliases.sh — Snowflake-alias G-guard (B1 bug)
#   9. ops/lint-no-src-bindmounts.sh — no host code bind-mounts (spec 059 T-1.3)
#  13. ops/lint-migration-numbers.sh — no duplicate migration numbers (2026-07-26)
#   4. ops/lint-pii-mask-coverage.sh — PII mask-coverage G-guard (substrate)
#   5. ops/lint-rollup-column-names.sh — daily_rollup column-name G-guard
#   6. ops/lint_async_blocking_io.py — sync-I/O-in-async + raw request_id SQL
#   7. ops/data-quality-check.sh — data-quality G-guard (DB invariants;
#                                  SKIP if no psql / DB unreachable locally)
#
# 0a. ruff check + ruff format --check — same commands as CI Lint (ruff) job,
#     config from ruff.toml (PR-E). Runs only if a ruff binary is found
#     (.venv/bin/ruff preferred — pinned 0.7.4 matching ci.yml).
#
# Usage:
#   bash ops/lint-all.sh
#
# Exit codes:
#   0 — all checks passed
#   1 — one or more checks failed (failing check's output is shown)

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

FAIL=0

# ── 0a. Scheduler tree consolidation guard ────────────────────────────────
# GUARD: systemd files must live in ops/systemd/, not ops/launchd/.
# launchd/ contains reference-only .plist files for local Mac dev.
# (T-17 scheduler consolidation, 2026-06-13)
echo "=== [0a] Scheduler tree consolidation guard ==="
if find ops/launchd -maxdepth 1 \( -name "*.service" -o -name "*.timer" \) 2>/dev/null | grep -q .; then
    echo "    [FAIL] systemd files found in ops/launchd/ — move to ops/systemd/" >&2
    FAIL=$(( FAIL + 1 ))
else
    echo "    [ok] No systemd files in ops/launchd/ (all in ops/systemd/)."
fi
echo ""

# ── 0. ruff check + format check (CI parity — Lint (ruff) job) ──────────────
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
RUFF_BIN=""
if [[ -x "${REPO_ROOT}/.venv/bin/ruff" ]]; then
    RUFF_BIN="${REPO_ROOT}/.venv/bin/ruff"
elif command -v ruff > /dev/null 2>&1; then
    RUFF_BIN="ruff"
fi
if [[ -n "${RUFF_BIN}" ]]; then
    echo "=== [0/9] ruff check + format check ==="
    if (cd "${REPO_ROOT}" && "${RUFF_BIN}" check src/ tests/ && "${RUFF_BIN}" format --check src/ tests/); then
        echo "    [ok] ruff check + format check passed."
    else
        echo "    [FAIL] ruff check / format check failed." >&2
        FAIL=$(( FAIL + 1 ))
    fi
    echo ""
else
    echo "=== [0/9] ruff — SKIP (no ruff binary; CI runs it via pip install ruff==0.7.4) ==="
    echo ""
fi

# ── 1. Plist lint (macOS only — silently skip on Linux) ─────────────────────
if command -v plutil > /dev/null 2>&1; then
    echo "=== [1/9] Plist lint ==="
    if bash "${SCRIPT_DIR}/lint-plists.sh"; then
        echo "    [ok] Plist lint passed."
    else
        echo "    [FAIL] Plist lint failed." >&2
        FAIL=$(( FAIL + 1 ))
    fi
    echo ""
else
    echo "=== [1/9] Plist lint — SKIP (plutil not available on this OS) ==="
    echo ""
fi

# ── 2. LLM cost-engineering G-guard ─────────────────────────────────────────
echo "=== [2/9] LLM cost-engineering lint ==="
if bash "${SCRIPT_DIR}/lint-llm-cost-engineering.sh" --all; then
    echo "    [ok] LLM cost-engineering lint passed."
else
    echo "    [FAIL] LLM cost-engineering lint failed." >&2
    FAIL=$(( FAIL + 1 ))
fi
echo ""

# ── 3. Snowflake-alias G-guard ──────────────────────────────────────────────
echo "=== [3/9] Snowflake-alias lint ==="
if bash "${SCRIPT_DIR}/lint-snowflake-aliases.sh"; then
    echo "    [ok] Snowflake-alias lint passed."
else
    echo "    [FAIL] Snowflake-alias lint failed." >&2
    FAIL=$(( FAIL + 1 ))
fi
echo ""

# ── 3b. nps.response_live read-path G-guard (mig 168, 2026-07-21) ──────────
echo "=== [3b/9] nps.response_live read-path lint ==="
if bash "${SCRIPT_DIR}/lint-nps-response-live.sh"; then
    echo "    [ok] nps.response_live lint passed."
else
    echo "    [FAIL] nps.response_live lint failed." >&2
    FAIL=$(( FAIL + 1 ))
fi
echo ""

# ── 3c. SF TIMESTAMP window G-guard (hi-day truncation, 2026-07-21) ────────
echo "=== [3c/9] Snowflake TIMESTAMP-window lint ==="
if bash "${SCRIPT_DIR}/lint-sf-timestamp-window.sh"; then
    echo "    [ok] SF timestamp-window lint passed."
else
    echo "    [FAIL] SF timestamp-window lint failed." >&2
    FAIL=$(( FAIL + 1 ))
fi
echo ""

# ── 3d. freshdesk fetch_log skipped_reason enum G-guard (mig 169, 2026-07-21) ──
#    Bug class: worker writes a skipped_reason not in the CHECK enum → INSERT
#    CHECK-violates + rolls back → lost audit row + tail-starvation. Caught by
#    §9.6 adversarial-verify (run_deadline + timeout were both un-enumerated).
echo "=== [3d/9] freshdesk skipped_reason enum lint ==="
if bash "${SCRIPT_DIR}/lint-freshdesk-skipped-reason-enum.sh"; then
    echo "    [ok] freshdesk skipped_reason enum lint passed."
else
    echo "    [FAIL] freshdesk skipped_reason enum lint failed." >&2
    FAIL=$(( FAIL + 1 ))
fi
echo ""

# ── 4. PII mask-coverage G-guard (substrate fix, 2026-05-15) ───────────────
echo "=== [4/9] PII mask-coverage lint ==="
if bash "${SCRIPT_DIR}/lint-pii-mask-coverage.sh"; then
    echo "    [ok] PII mask-coverage lint passed."
else
    echo "    [FAIL] PII mask-coverage lint failed." >&2
    FAIL=$(( FAIL + 1 ))
fi
echo ""

# ── 5. Rollup column-name G-guard (2026-05-17 dashboard-zero bug) ──────────
echo "=== [5/9] Rollup column-name lint ==="
if bash "${SCRIPT_DIR}/lint-rollup-column-names.sh"; then
    echo "    [ok] Rollup column-name lint passed."
else
    echo "    [FAIL] Rollup column-name lint failed." >&2
    FAIL=$(( FAIL + 1 ))
fi
echo ""

# ── 6. Data-quality G-guard ─────────────────────────────────────────────────
# Skipped when run locally without a reachable DB (no DATABASE_URL and no
# voc-ct-db docker container). The G-guard does its real work on the VPS
# via the systemd timer below.
echo "=== [6/9] Async-blocking-IO + request_id-SQL lint ==="
if python3 "${SCRIPT_DIR}/lint_async_blocking_io.py"; then
    echo "    [ok] Async-blocking-IO lint passed."
else
    echo "    [FAIL] Async-blocking-IO lint failed." >&2
    FAIL=$(( FAIL + 1 ))
fi
echo ""

echo "=== [7/9] Data-quality check ==="
if [[ -n "${DATABASE_URL:-}" ]] || \
   { command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' 2>/dev/null | grep -q '^voc-ct-db$'; }; then
    if bash "${SCRIPT_DIR}/data-quality-check.sh" --warn-only; then
        echo "    [ok] Data-quality check ran (see lines above for any [FAIL] invariants — WARN-only locally)."
    else
        # --warn-only should not exit non-zero; but be defensive
        echo "    [WARN] Data-quality check exit non-zero — investigate." >&2
    fi
else
    echo "    [SKIP] Data-quality check — no DATABASE_URL and no local voc-ct-db container."
fi
echo ""

# ── summary ──────────────────────────────────────────────────────────────────
# ── 9. No-src-bindmounts G-guard (spec 059 T-1.3) ──────────────────────────
echo "=== [9/9] No host code bind-mounts ==="
if bash "${SCRIPT_DIR}/lint-no-src-bindmounts.sh"; then
    echo "    [ok] No-src-bindmounts lint passed."
else
    echo "    [FAIL] No-src-bindmounts lint failed." >&2
    FAIL=$(( FAIL + 1 ))
fi
echo ""

# ── 10. Sheet-write read-cap G-guard (WBR aligned-write truncation, 2026-07-07) ──
echo "=== [10] Sheet-write read-cap ==="
if bash "${SCRIPT_DIR}/lint-sheet-write-readcap.sh"; then
    echo "    [ok] Sheet-write read-cap lint passed."
else
    echo "    [FAIL] Sheet-write read-cap lint failed (fixed A1:A<N> read truncates aligned writes)." >&2
    FAIL=$(( FAIL + 1 ))
fi
echo ""

# ── 11. VOC tier-set drift G-guard (resolver 392e16e, 2026-07-09) ──
echo "=== [11] VOC tier-set drift ==="
if bash "${SCRIPT_DIR}/lint-voc-tier-set-drift.sh"; then
    echo "    [ok] VOC tier-set drift lint passed."
else
    echo "    [FAIL] VOC tier-set drift lint failed (a resolver 'tier IN(...)' list diverged from TIER_ORDER — a future VOC tier would silently floor to org_viewer)." >&2
    FAIL=$(( FAIL + 1 ))
fi
echo ""

# ── 12. Frontend build-in-image G-guard (auth-gate 404 outage, 2026-07-22) ──
echo "=== [12] Frontend build-in-image ==="
if bash "${SCRIPT_DIR}/lint-frontend-build-in-image.sh"; then
    echo "    [ok] Frontend build-in-image lint passed."
else
    echo "    [FAIL] Frontend build-in-image lint failed (auth-gate bundle must build in Dockerfile.auth-gate + overlay after base; shared Dockerfile must stay node-free — else the /dashboard/v2 404 outage class or the all-services node-build blast radius returns)." >&2
    FAIL=$(( FAIL + 1 ))
fi
echo ""

# ── 13. Migration-number collision G-guard (parallel assemble, 2026-07-26) ──
echo "=== [13] Migration numbers ==="
if bash "${SCRIPT_DIR}/lint-migration-numbers.sh"; then
    echo "    [ok] Migration-number lint passed."
else
    echo "    [FAIL] Migration-number lint failed (two migrations share a number, or a new migration ships no rollback — the runner orders by that number and rollback becomes ambiguous)." >&2
    FAIL=$(( FAIL + 1 ))
fi
echo ""

echo "=== Summary ==="
if [[ $FAIL -gt 0 ]]; then
    echo "[lint-all.sh] FAILED — ${FAIL} check(s) failed." >&2
    exit 1
fi
echo "[lint-all.sh] All checks passed."
exit 0
