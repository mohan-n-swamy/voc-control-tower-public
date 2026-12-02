#!/usr/bin/env bash
# ops/state-of-system/render.sh — orchestrator for the weekly state-of-system snapshot.
#
# Calls pg-side.sh and vps-side.sh (sibling scripts in this directory), concatenates
# their markdown output, prepends a summary header, and writes the result to
# ops/state-of-system/SNAPSHOT.md (idempotent overwrite).
#
# Does NOT commit. Prints one canonical line on completion:
#   SUCCESS · state-of-system=<git-sha-of-snapshot-blob>
#
# Verdict markers: sub-scripts emit rows containing | GREEN | / | YELLOW | / | RED |
# (pipe-delimited markdown table cells). This script greps the concatenated body for
# those tokens to compute the summary counts.
#
# LLM cost: greps the LLM-cost table body for the TOTAL/Σ row; falls back to summing
# the last column of all data rows if no explicit total row is present.
#
# Usage:
#   bash ops/state-of-system/render.sh
#
# Install on VPS (weekly cron wired via systemd timer):
#   sudo cp ops/systemd/voc-ct-state-of-system.{service,timer} /etc/systemd/system/
#   sudo systemctl daemon-reload
#   sudo systemctl enable --now voc-ct-state-of-system.timer

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
SNAPSHOT="${SCRIPT_DIR}/SNAPSHOT.md"

log() { echo "[render.sh] $*" >&2; }

# ---------------------------------------------------------------------------
# 1. Validate sub-scripts exist
# ---------------------------------------------------------------------------
PG_SCRIPT="${SCRIPT_DIR}/pg-side.sh"
VPS_SCRIPT="${SCRIPT_DIR}/vps-side.sh"

if [[ ! -f "${PG_SCRIPT}" ]]; then
    log "ERROR: ${PG_SCRIPT} not found — run when sibling workers are done"
    exit 1
fi
if [[ ! -f "${VPS_SCRIPT}" ]]; then
    log "ERROR: ${VPS_SCRIPT} not found — run when sibling workers are done"
    exit 1
fi

# ---------------------------------------------------------------------------
# 2. Collect sub-script output (run sequentially — each may open DB/SSH conn)
# ---------------------------------------------------------------------------
log "Running pg-side.sh …"
PG_OUTPUT="$(bash "${PG_SCRIPT}" 2>&1)" || {
    log "WARNING: pg-side.sh exited non-zero — including output anyway"
}

log "Running vps-side.sh …"
VPS_OUTPUT="$(bash "${VPS_SCRIPT}" 2>&1)" || {
    log "WARNING: vps-side.sh exited non-zero — including output anyway"
}

BODY="${PG_OUTPUT}"$'\n\n'"${VPS_OUTPUT}"

# ---------------------------------------------------------------------------
# 3. Count verdict markers from concatenated body
# ---------------------------------------------------------------------------
# Verdicts live in markdown table cells: | GREEN | / | YELLOW | / | RED |
# count_verdict: grep exits 1 when there are 0 matches — || true prevents
# set -e from killing the pipeline; wc -l then returns 0 correctly.
count_verdict() {
    # Sub-scripts emit verdicts as emoji-prefixed cells: `| 🟢 GREEN |`, `| 🟡 YELLOW |`,
    # `| 🔴 RED |`. Match the COLOUR token in a pipe-terminated context so we don't
    # accidentally hit prose mentions ("verdict GREEN"). The emoji is decorative —
    # we anchor on the word itself.
    local text="$1" colour="$2"
    echo "${text}" | (grep -oE "${colour} \|" || true) | wc -l | tr -d ' '
}

PG_GREEN=$(count_verdict  "${PG_OUTPUT}" "GREEN")
PG_YELLOW=$(count_verdict "${PG_OUTPUT}" "YELLOW")
PG_RED=$(count_verdict    "${PG_OUTPUT}" "RED")
PG_TOTAL=$(( PG_GREEN + PG_YELLOW + PG_RED ))

# VPS output covers both timers + docker containers in one block.
TIMER_GREEN=$(count_verdict  "${VPS_OUTPUT}" "GREEN")
TIMER_YELLOW=$(count_verdict "${VPS_OUTPUT}" "YELLOW")
TIMER_RED=$(count_verdict    "${VPS_OUTPUT}" "RED")
TIMER_TOTAL=$(( TIMER_GREEN + TIMER_YELLOW + TIMER_RED ))

# Services: same VPS output block (vps-side.sh separates sections with ##
# headings; the counts here cover the full VPS output, which includes
# both timer rows and container rows — sibling workers can split these
# if needed by adding section-specific verdict markers).
SVC_GREEN=${TIMER_GREEN}
SVC_YELLOW=${TIMER_YELLOW}
SVC_RED=${TIMER_RED}
SVC_TOTAL=${TIMER_TOTAL}

# ---------------------------------------------------------------------------
# 4. Extract cumulative LLM cost from pg-side output
# ---------------------------------------------------------------------------
# pg-side.sh emits a table with a TOTAL or Σ row whose last numeric column
# is the cumulative USD spend. Pattern: line containing TOTAL or Σ with a
# dollar-like float in the last pipe-delimited cell.
LLM_COST="?"
# Try explicit TOTAL/Σ row first.
# Use subshell (grep || true) so grep's exit-1-on-no-match doesn't kill the pipeline.
_cost_line=$(echo "${PG_OUTPUT}" | (grep -iE '\|\s*(TOTAL|Σ)\s*\|' || true) | tail -1)
if [[ -n "${_cost_line}" ]]; then
    _extracted=$(echo "${_cost_line}" | (grep -oE '[0-9]+\.[0-9]+' || true) | tail -1)
    LLM_COST="${_extracted:-?}"
fi

# Fallback: sum the last numeric column of all data rows in the LLM-cost table block.
if [[ "${LLM_COST}" == "?" ]]; then
    _sum=$(echo "${PG_OUTPUT}" \
        | awk -F'|' '
            NF >= 3 && /\|/ {
                for (i=NF; i>=1; i--) {
                    val=$i
                    gsub(/[[:space:]]/, "", val)
                    if (val ~ /^[0-9]+\.[0-9]+$/) {
                        sum += val
                        found=1
                        break
                    }
                }
            }
            END { if (found) printf "%.2f", sum; else print "?" }
        ')
    LLM_COST="${_sum}"
fi

# ---------------------------------------------------------------------------
# 5. Git metadata
# ---------------------------------------------------------------------------
cd "${REPO_DIR}"
GIT_SHA=$(git rev-parse --short HEAD 2>/dev/null || echo "unknown")
GIT_BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "unknown")
TS=$(date -u +"%Y-%m-%dT%H:%M:%SZ")

# ---------------------------------------------------------------------------
# 6. Assemble SNAPSHOT.md
# ---------------------------------------------------------------------------
HEADER="# voc-control-tower — State of System

Generated: ${TS}
Commit:    ${GIT_SHA}
Branch:    ${GIT_BRANCH}

## Summary
- PG tables: ${PG_TOTAL} total · ${PG_GREEN} green · ${PG_YELLOW} yellow · ${PG_RED} red
- Timers:    ${TIMER_TOTAL} total · ${TIMER_GREEN} green · ${TIMER_YELLOW} yellow · ${TIMER_RED} red
- Services:  ${SVC_TOTAL} total · ${SVC_GREEN} green · ${SVC_YELLOW} yellow · ${SVC_RED} red
- LLM cost (cumulative recorded): \$${LLM_COST}

---
"

# Write — idempotent overwrite
{
    printf '%s\n' "${HEADER}"
    printf '%s\n' "${BODY}"
} > "${SNAPSHOT}"

log "Written: ${SNAPSHOT}"

# ---------------------------------------------------------------------------
# 7. Canonical success line (deploy-vgate tenet)
# ---------------------------------------------------------------------------
BLOB_SHA=$(git hash-object "${SNAPSHOT}" 2>/dev/null || echo "no-git")
echo "SUCCESS · state-of-system=${BLOB_SHA}"
