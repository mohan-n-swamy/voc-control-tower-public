#!/usr/bin/env bash
# ops/lint-snowflake-aliases.sh — G-guard for unquoted-lowercase Snowflake aliases.
#
# Background (B1 bug, 2026-05-12):
#   Snowflake auto-uppercases unquoted identifiers, including column aliases.
#   When SQL says `pc.NAME AS category_raw` (unquoted lowercase), the result-set
#   key is `CATEGORY_RAW` — not `category_raw`. Worker code that does
#   `row_dict.get("category_raw")` then returns None silently. The penalty-sync
#   scheduler skipped all 8,037 rows for weeks before this was noticed.
#
#   Test mocks happily pass because they zip the alias literal as the key —
#   producing the inverse of real Snowflake casing. Mock/prod divergence
#   masks the bug locally.
#
# What this catches:
#   Lines of the form `AS <lowercase_identifier>` inside .py files that contain
#   Snowflake-source-schema references (STAGING / RAW / GOLD / SILVER) — i.e.
#   the files that actually issue Snowflake queries.
#
# What's allowed:
#   - `AS "lowercase"` (quoted — Snowflake preserves case)
#   - `AS UPPERCASE` (Snowflake-canonical)
#   - `as y` (Python keyword — lowercase `as`, distinct from SQL `AS`)
#
# Escape hatch:
#   Any file containing `# guard:snowflake-alias ignore` is skipped entirely.
#   Use only when a lowercase alias is intentional AND quoted at runtime via a
#   different mechanism (rare; usually the right fix is to quote the alias).
#
# Usage:
#   bash ops/lint-snowflake-aliases.sh             # full repo scan
#   bash ops/lint-snowflake-aliases.sh file.py     # specific file(s)
#   git diff --name-only --cached | grep '\.py$' | \
#     xargs bash ops/lint-snowflake-aliases.sh      # pre-commit mode
#
# Exit codes:
#   0 — no violations
#   1 — one or more unquoted-lowercase aliases found

set -uo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
CYAN='\033[0;36m'
NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Snowflake-source-schema marker: only .py files that reference one of these
# schemas are scanned. Keeps false-positive surface narrow.
SF_SCHEMA_MARKER='\b(STAGING\.|RAW\.|GOLD\.|SILVER\.|PROD_DISPATCH_API)\b'

# Unquoted-lowercase alias pattern.
# Matches:  ` AS reason,`  ` AS category_raw\n`
# Skips:    ` AS "reason"`  ` AS REASON`  ` as y:`
BAD_ALIAS_PATTERN='[[:space:]]AS[[:space:]]+[a-z][a-z_0-9]*([[:space:]]|,|$)'

# ── collect files ──────────────────────────────────────────────────────────────
FILES=()
if [[ $# -eq 0 ]]; then
    while IFS= read -r f; do FILES+=("$f"); done < <(
        find "${REPO_ROOT}" \
            \( -path "${REPO_ROOT}/.git" \
            -o -path "${REPO_ROOT}/.claude" \
            -o -path "${REPO_ROOT}/node_modules" \
            -o -path "${REPO_ROOT}/.venv" \
            -o -path "${REPO_ROOT}/dist" \
            -o -path "${REPO_ROOT}/build" \
            -o -path "${REPO_ROOT}/.research-temp" \
            -o -path "${REPO_ROOT}/.stress-test-temp" \
            -o -path "${REPO_ROOT}/.wrap-up-temp" \
            -o -path "${REPO_ROOT}/__pycache__" \) -prune \
            -o -name "*.py" -type f -print \
            | sort
    )
else
    for arg in "$@"; do
        [[ "$arg" == /* ]] && FILES+=("$arg") || FILES+=("${REPO_ROOT}/${arg}")
    done
fi

ERRORS=0
SKIPPED=0
CHECKED=0
NOT_SF=0

# ── per-file scan ──────────────────────────────────────────────────────────────
for filepath in "${FILES[@]}"; do
    [[ -f "$filepath" ]] || continue
    case "$filepath" in
        *.py) ;;
        *) continue ;;
    esac

    relpath="${filepath#${REPO_ROOT}/}"

    # Only scan files that actually reference Snowflake source schemas
    if ! grep -qE "${SF_SCHEMA_MARKER}" "$filepath" 2>/dev/null; then
        NOT_SF=$(( NOT_SF + 1 ))
        continue
    fi

    # Escape hatch
    if grep -q "# guard:snowflake-alias ignore" "$filepath" 2>/dev/null; then
        SKIPPED=$(( SKIPPED + 1 ))
        continue
    fi

    CHECKED=$(( CHECKED + 1 ))

    while IFS=: read -r lineno matched_line; do
        # Trim leading whitespace for readability
        trimmed="$(echo "$matched_line" | sed 's/^[[:space:]]*//')"
        echo -e "${RED}[ERROR]${NC} ${relpath}:${lineno} — unquoted lowercase SF alias"
        echo    "        ${trimmed}"
        echo    "        Fix: quote the alias → AS \"alias_name\""
        echo    "        Why: Snowflake auto-uppercases unquoted identifiers; row_dict access by lowercase key returns None."
        ERRORS=$(( ERRORS + 1 ))
    done < <(grep -nE "${BAD_ALIAS_PATTERN}" "$filepath" 2>/dev/null)
done

# ── summary ────────────────────────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[snowflake-alias-lint]${NC} Checked: ${CHECKED} SF-using files  Skipped (escape-hatch): ${SKIPPED}  Non-SF .py files: ${NOT_SF}"

if [[ $ERRORS -gt 0 ]]; then
    echo -e "${RED}[snowflake-alias-lint] FAILED — ${ERRORS} unquoted lowercase alias(es) found.${NC}" >&2
    echo -e "${RED}  Quote the alias (AS \"name\") OR rename to UPPERCASE.${NC}" >&2
    echo -e "${RED}  Escape hatch: '# guard:snowflake-alias ignore' (use sparingly).${NC}" >&2
    exit 1
fi

echo -e "${GREEN}[snowflake-alias-lint] PASSED.${NC}"
exit 0
