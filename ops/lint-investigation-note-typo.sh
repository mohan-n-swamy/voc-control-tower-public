#!/usr/bin/env bash
# ops/lint-investigation-note-typo.sh — G-guard for the workbench.investigation_note
# vs voc.investigation_note column-name typo.
#
# Background:
#   The correct schema location is workbench.investigation_note (migration 012).
#   An early plan document incorrectly cited voc.investigation_note and
#   voc.callback_queue.investigation_note. This guard prevents the wrong schema
#   name from appearing in source code or SQL — docs that pre-date the fix
#   carry an escape-hatch comment to suppress false positives.
#
# Escape hatch:
#   Any file containing "# guard:investigation-note ignore" on any line is
#   entirely skipped. This is intentionally narrow — add it to legacy docs
#   that historically contained the typo and have not yet been patched.
#
# Scans:
#   *.py, *.sql, *.md  (excluding .git/, node_modules/, .venv/, dist/, build/)
#
# Patterns caught:
#   voc.investigation_note                  (wrong schema prefix)
#   voc.callback_queue.investigation_note   (longer wrong-prefix form)
#
# Usage:
#   bash ops/lint-investigation-note-typo.sh             # scan whole repo
#   bash ops/lint-investigation-note-typo.sh file.sql    # scan specific files
#   git diff --name-only --cached | grep -E '\.(py|sql|md)$' | \
#     xargs bash ops/lint-investigation-note-typo.sh      # pre-commit mode
#
# Exit codes:
#   0 — no violations
#   1 — one or more violations found

set -uo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
CYAN='\033[0;36m'
NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Regex patterns to catch (both plain and longer-prefix forms)
# Using basic ERE that grep -E supports on macOS + Linux
TYPO_PATTERN='voc\.(callback_queue\.)?investigation_note'

# ── collect files ──────────────────────────────────────────────────────────────
FILES=()
if [[ $# -eq 0 ]]; then
    # Full-repo scan — exclude noise directories
    while IFS= read -r f; do FILES+=("$f"); done < <(
        find "${REPO_ROOT}" \
            \( -path "${REPO_ROOT}/.git" \
            -o -path "${REPO_ROOT}/node_modules" \
            -o -path "${REPO_ROOT}/.venv" \
            -o -path "${REPO_ROOT}/dist" \
            -o -path "${REPO_ROOT}/build" \) -prune \
            -o \( -name "*.py" -o -name "*.sql" -o -name "*.md" \) -type f -print \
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

# ── per-file scan ──────────────────────────────────────────────────────────────
for filepath in "${FILES[@]}"; do
    [[ -f "$filepath" ]] || continue

    # Only process .py / .sql / .md
    case "$filepath" in
        *.py|*.sql|*.md) ;;
        *) continue ;;
    esac

    relpath="${filepath#${REPO_ROOT}/}"

    # File-level escape hatch: skip entirely if the ignore marker is present
    if grep -q "# guard:investigation-note ignore" "$filepath" 2>/dev/null; then
        SKIPPED=$(( SKIPPED + 1 ))
        continue
    fi

    CHECKED=$(( CHECKED + 1 ))

    # Grep for the typo; collect matching lines
    while IFS=: read -r lineno matched_line; do
        echo -e "${RED}[ERROR]${NC} ${relpath}:${lineno} — wrong schema prefix: ${matched_line}"
        echo    "        Fix: replace 'voc.investigation_note' with 'workbench.investigation_note'"
        echo    "        (column lives in the workbench schema per migration 012)"
        ERRORS=$(( ERRORS + 1 ))
    done < <(grep -nE "${TYPO_PATTERN}" "$filepath" 2>/dev/null)

done

# ── summary ────────────────────────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[investigation-note-typo-lint]${NC} Checked: ${CHECKED} files  Skipped (escape-hatch): ${SKIPPED}"

if [[ $ERRORS -gt 0 ]]; then
    echo -e "${RED}[investigation-note-typo-lint] FAILED — ${ERRORS} occurrence(s) of wrong schema 'voc.investigation_note' found.${NC}" >&2
    echo -e "${RED}  Use 'workbench.investigation_note' instead (migration 012).${NC}" >&2
    echo -e "${RED}  To suppress a legacy doc add '# guard:investigation-note ignore' to that file.${NC}" >&2
    exit 1
fi

echo -e "${GREEN}[investigation-note-typo-lint] PASSED.${NC}"
exit 0
