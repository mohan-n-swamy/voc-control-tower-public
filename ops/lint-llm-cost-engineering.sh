#!/usr/bin/env bash
# ops/lint-llm-cost-engineering.sh — G-guard for the LLM cost-engineering doctrine.
#
# Doctrine: ~/.claude/rules/llm-cost-engineering.md
# Rule: every Anthropic API call site must either
#   (a) have cache_control within ±50 lines (caching + optional batching), OR
#   (b) carry "# DESCRIPTIVE — caching only, no batching" within ±50 lines
#       (descriptive-output exception — still MUST cache, just not batch)
# Whitelist: any file with "# llm-cost-lint: ignore" is entirely skipped.
#
# Checks performed:
#   1. messages.create / messages.batches.create without cache_control in ±50 lines
#      AND without the DESCRIPTIVE exemption comment nearby
#   2. (warn-only) tool schema type:string where prose constraints suggest a missing enum
#
# Uses grep + awk for performance — scans the full src/ tree in <5s.
#
# Usage:
#   bash ops/lint-llm-cost-engineering.sh [--all]    # scan whole src/ tree
#   bash ops/lint-llm-cost-engineering.sh file.py    # scan specific files
#   git diff --name-only --cached | grep '\.py$' | \
#     xargs bash ops/lint-llm-cost-engineering.sh    # pre-commit mode
#
# Exit codes:
#   0 — no violations (warnings do not block commit)
#   1 — one or more ERROR-level violations found

set -uo pipefail

RED='\033[0;31m'
YELLOW='\033[1;33m'
GREEN='\033[0;32m'
CYAN='\033[0;36m'
NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# ── collect files ─────────────────────────────────────────────────────────────
FILES=()
if [[ $# -eq 0 || "${1:-}" == "--all" ]]; then
    while IFS= read -r f; do FILES+=("$f"); done \
        < <(find "${REPO_ROOT}/src" -name "*.py" -type f | sort)
else
    for arg in "$@"; do
        [[ "$arg" == /* ]] && FILES+=("$arg") || FILES+=("${REPO_ROOT}/${arg}")
    done
fi

ERRORS=0
WARNINGS=0
SKIPPED=0
CHECKED=0

# ── per-file scan ─────────────────────────────────────────────────────────────
for filepath in "${FILES[@]}"; do
    [[ -f "$filepath" ]] || continue
    [[ "$filepath" == *.py ]] || continue

    relpath="${filepath#${REPO_ROOT}/}"

    # File-level whitelist
    if grep -q "# llm-cost-lint: ignore" "$filepath" 2>/dev/null; then
        SKIPPED=$(( SKIPPED + 1 ))
        continue
    fi

    CHECKED=$(( CHECKED + 1 ))

    # ── Check 1: find actual messages.create call lines ─────────────────────
    # grep finds candidate line numbers; for each, awk extracts the ±50 window;
    # then grep checks the window for cache_control / DESCRIPTIVE.
    #
    # Real call sites look like one of:
    #   resp = client.messages.create(
    #   resp = await async_client.messages.create(
    #   return _client.messages.create(
    # Prose references (in docstrings/comments) look like:
    #   aggregate a list and submit via client.beta.messages.batches.create()
    # We require the pattern to be preceded by =, return, await, or yield.

    while IFS=: read -r lineno matched_line; do
        # Skip pure comment lines (first non-space char is #)
        stripped="${matched_line#"${matched_line%%[![:space:]]*}"}"
        [[ "$stripped" == \#* ]] && continue

        # Skip prose references preceded by "via "
        echo "$matched_line" | grep -qE 'via\s+(client|async_client|anthropic_client|_client)' && continue

        # Require statement context: line must have = / return / await / yield
        # before the client identifier (real call site, not docstring prose)
        if ! echo "$matched_line" | grep -qE '(\bawait\b|\breturn\b|\byield\b|=)\s*(async_client|client|anthropic_client|_client)'; then
            continue
        fi

        # Extract ±50 line window using awk (fast, no bash loops)
        window=$(awk -v c="$lineno" -v h=50 \
            'NR >= (c - h) && NR <= (c + h) { print }' \
            "$filepath")

        has_cache_control=0
        has_descriptive=0
        has_local_ignore=0

        echo "$window" | grep -q "cache_control"          && has_cache_control=1
        echo "$window" | grep -q "DESCRIPTIVE"            && has_descriptive=1
        echo "$window" | grep -q "llm-cost-lint: ignore"  && has_local_ignore=1

        [[ $has_local_ignore -eq 1 ]] && continue

        if [[ $has_cache_control -eq 0 && $has_descriptive -eq 0 ]]; then
            echo -e "${RED}[ERROR]${NC} ${relpath}:${lineno} — messages.create() call missing cache_control within ±50 lines."
            echo    "        Add cache_control: {\"type\": \"ephemeral\"} to the system block, OR"
            echo    "        add \"# DESCRIPTIVE — caching only, no batching\" if this is narrative output."
            ERRORS=$(( ERRORS + 1 ))
        fi

    done < <(grep -nE '(client|async_client|anthropic_client|_client)\.(beta\.)?messages\.(create|batches\.create)\s*\(' "$filepath" 2>/dev/null)

    # ── Check 2 (warn-only): enum heuristic ──────────────────────────────────
    if grep -qE '"type":\s*"string"' "$filepath" 2>/dev/null; then
        if grep -qEi '(must be verbatim from|pick from list|must be one of|allowed values)' "$filepath" 2>/dev/null; then
            echo -e "${YELLOW}[WARN]${NC}  ${relpath} — system prompt enforces value constraints via prose but a tool property uses type:string. Consider replacing prose constraints with enum in the tool schema (Lever 2 of LLM cost-engineering doctrine)."
            WARNINGS=$(( WARNINGS + 1 ))
        fi
    fi

done

# ── summary ───────────────────────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[llm-cost-lint]${NC} Checked: ${CHECKED} files  Skipped (ignored): ${SKIPPED}"
echo -e "${CYAN}[llm-cost-lint]${NC} Errors: ${ERRORS}  Warnings: ${WARNINGS}"

if [[ $ERRORS -gt 0 ]]; then
    echo -e "${RED}[llm-cost-lint] FAILED — ${ERRORS} violation(s) must be fixed before commit.${NC}" >&2
    exit 1
fi

echo -e "${GREEN}[llm-cost-lint] PASSED.${NC}"
exit 0
