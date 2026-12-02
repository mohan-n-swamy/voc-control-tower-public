#!/usr/bin/env bash
# ops/lint-pii-mask-coverage.sh — SUBSTRATE G-guard for PII sibling-DNA.
#
# Three audit cycles caught the same anti-pattern (handlers returning
# customer data without mask_pii_for_tier): pass-1 voc_complaints (9),
# pass-2 4 sibling services (17), pass-3 4 MORE sibling services (25).
# Anti-DNA #patch — restructure substrate. This lint is that substrate.
#
# Rule: every @router.<verb>(...) handler (verbs: get/post/patch/put/delete)
# must have ONE of:
#   (a) mask_pii_for_tier( call within the function body
#   (b) `# pii-mask: not-applicable — <reason>` exemption comment within
#       10 lines above the @router decorator OR inside the function body
#       (reason text required, ≥10 chars)
#
# Templates (see help-on-fail for full list):
#   # pii-mask: not-applicable — health/observability endpoint, no customer data
#   # pii-mask: not-applicable — aggregate counts only
#   # pii-mask: not-applicable — webhook receiver, no PII in response
#   # pii-mask: not-applicable — internal-only IDs / metadata, no customer fields
#   # pii-mask: not-applicable — RedirectResponse / HTMLResponse, no JSON body
#   # pii-mask: not-applicable — mutation returning ack only
#
# File-level escape hatch: `# pii-mask-lint: ignore` (use sparingly).
#
# Doctrine: ~/.claude/rules/foundations.md §Rigor (Anti-DNA #patch).
# Pairs with lint-pii-allowlist.sh (field-name grep) + value-shape test.
#
# Exit 0 = clean. Exit 1 = ≥1 violation.

set -uo pipefail

RED='\033[0;31m'; GREEN='\033[0;32m'; NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# ── collect files ────────────────────────────────────────────────────────────
FILES=()
if [[ $# -eq 0 ]]; then
    while IFS= read -r f; do FILES+=("$f"); done < <(
        find "${REPO_ROOT}/src/services" \
            \( -name "routes.py" -o -name "routes_*.py" \) -type f \
            -not -path "*/__pycache__/*" | sort
    )
else
    for arg in "$@"; do
        [[ "$arg" == /* ]] && FILES+=("$arg") || FILES+=("${REPO_ROOT}/${arg}")
    done
fi

VIOLATIONS=0; EXEMPTIONS=0; HANDLERS=0; SKIPPED=0; CHECKED=0

# awk pass: emits one record per line:
#   DECO|<lineno>|<verb>|<path>     (path = "?" if not on same line)
#   PATH|<deco-lineno>|<path>       (multi-line decorator path follow-up)
#   BODYEND|<lineno>                (last line of preceding handler body)
# Pairing: each DECO is followed (eventually) by a BODYEND that closes it.

AWK_PROG='
    BEGIN { pending = 0; def_indent = 0 }
    {
        line = $0
        # New @router decorator: flush prior, emit DECO
        if (line ~ /^[[:space:]]*@router\.(get|post|patch|put|delete)[[:space:]]*\(/) {
            if (pending) { printf("BODYEND|%d\n", NR - 1); pending = 0 }
            verb = line
            sub(/^[[:space:]]*@router\./, "", verb)
            sub(/[[:space:]]*\(.*$/, "", verb)
            path = "?"
            if (index(line, "\"") > 0) {
                tmp = line
                sub(/^[^"]*"/, "", tmp); sub(/".*$/, "", tmp)
                if (length(tmp) > 0) path = tmp
            }
            printf("DECO|%d|%s|%s\n", NR, verb, path)
            pending_deco_line = NR; pending = 1; in_body = 0
            decorator_pending_path = (path == "?")
            next
        }
        # Multi-line decorator path follow-up
        if (pending == 1 && in_body == 0 && decorator_pending_path == 1) {
            if (index(line, "\"") > 0) {
                tmp = line
                sub(/^[^"]*"/, "", tmp); sub(/".*$/, "", tmp)
                if (length(tmp) > 0) {
                    printf("PATH|%d|%s\n", pending_deco_line, tmp)
                    decorator_pending_path = 0
                }
            }
        }
        # def → start body capture
        if (pending == 1 && in_body == 0 &&
            line ~ /^[[:space:]]*(async[[:space:]]+)?def[[:space:]]+/) {
            def_indent = 0
            for (i = 1; i <= length(line); i++) {
                c = substr(line, i, 1)
                if (c == " ") def_indent++
                else if (c == "\t") def_indent += 4
                else break
            }
            in_body = 1
            next
        }
        # In body: detect end-of-body
        if (pending == 1 && in_body == 1) {
            this_indent = 0
            for (i = 1; i <= length(line); i++) {
                c = substr(line, i, 1)
                if (c == " ") this_indent++
                else if (c == "\t") this_indent += 4
                else break
            }
            # New @router decorator → close prior body, re-emit
            if (line ~ /^[[:space:]]*@router\.(get|post|patch|put|delete)/) {
                printf("BODYEND|%d\n", NR - 1)
                verb = line
                sub(/^[[:space:]]*@router\./, "", verb)
                sub(/[[:space:]]*\(.*$/, "", verb)
                path = "?"
                if (index(line, "\"") > 0) {
                    tmp = line
                    sub(/^[^"]*"/, "", tmp); sub(/".*$/, "", tmp)
                    if (length(tmp) > 0) path = tmp
                }
                printf("DECO|%d|%s|%s\n", NR, verb, path)
                pending_deco_line = NR; pending = 1; in_body = 0
                decorator_pending_path = (path == "?")
                next
            }
            # Top-level def/class at same-or-less indent → body ended
            if ((line ~ /^[[:space:]]*(async[[:space:]]+)?def[[:space:]]+/ ||
                 line ~ /^[[:space:]]*class[[:space:]]+/) &&
                 this_indent <= def_indent) {
                printf("BODYEND|%d\n", NR - 1)
                pending = 0; in_body = 0
            }
        }
    }
    END { if (pending) printf("BODYEND|%d\n", NR) }
'

EXEMPT_RE='#[[:space:]]*pii-mask:[[:space:]]*not-applicable[[:space:]]*[—-]+[[:space:]]*.{10,}'

# ── per-file scan ────────────────────────────────────────────────────────────
for filepath in "${FILES[@]}"; do
    [[ -f "$filepath" ]] || continue
    [[ "$filepath" == *.py ]] || continue
    relpath="${filepath#${REPO_ROOT}/}"

    if grep -q "# pii-mask-lint: ignore" "$filepath" 2>/dev/null; then
        SKIPPED=$(( SKIPPED + 1 )); continue
    fi
    CHECKED=$(( CHECKED + 1 ))

    rec_file="${TMPDIR:-/tmp}/pii-mask-lint-records.$$"
    awk "$AWK_PROG" "$filepath" > "$rec_file"

    # Pair DECO with next BODYEND
    deco_line=""; deco_verb=""; deco_path=""
    HANDLERS_LIST=()
    while IFS='|' read -r kind a b c; do
        case "$kind" in
            DECO)
                if [[ -n "$deco_line" ]]; then
                    HANDLERS_LIST+=("${deco_line}|${deco_verb}|${deco_path}|${deco_line}")
                fi
                deco_line="$a"; deco_verb="$b"; deco_path="$c" ;;
            PATH)
                [[ "$a" == "$deco_line" ]] && deco_path="$b" ;;
            BODYEND)
                if [[ -n "$deco_line" ]]; then
                    HANDLERS_LIST+=("${deco_line}|${deco_verb}|${deco_path}|${a}")
                    deco_line=""; deco_verb=""; deco_path=""
                fi ;;
        esac
    done < "$rec_file"
    rm -f "$rec_file"

    for h in "${HANDLERS_LIST[@]:-}"; do
        [[ -z "$h" ]] && continue
        IFS='|' read -r lineno verb path body_end <<< "$h"
        HANDLERS=$(( HANDLERS + 1 ))

        win_start=$(( lineno - 10 ))
        [[ $win_start -lt 1 ]] && win_start=1
        win_end_above=$(( lineno - 1 ))
        above_window=""
        if [[ $win_end_above -ge $win_start ]]; then
            above_window=$(awk -v s="$win_start" -v e="$win_end_above" 'NR>=s && NR<=e' "$filepath")
        fi
        body_window=$(awk -v s="$lineno" -v e="$body_end" 'NR>=s && NR<=e' "$filepath")

        has_exempt=0; has_mask=0
        check_text="${above_window}
${body_window}"
        printf '%s\n' "$check_text"  | grep -qE "$EXEMPT_RE"            && has_exempt=1
        printf '%s\n' "$body_window" | grep -qE 'mask_pii_for_tier[[:space:]]*\(' && has_mask=1

        if [[ $has_exempt -eq 1 ]]; then EXEMPTIONS=$(( EXEMPTIONS + 1 )); continue; fi
        [[ $has_mask -eq 1 ]] && continue

        printf "${RED}[VIOLATION]${NC} %s:%s @router.%s(\"%s\") — missing mask_pii_for_tier OR exemption comment\n" \
            "$relpath" "$lineno" "$verb" "$path"
        VIOLATIONS=$(( VIOLATIONS + 1 ))
    done
    unset HANDLERS_LIST
done

# ── summary ──────────────────────────────────────────────────────────────────
echo ""
if [[ $VIOLATIONS -gt 0 ]]; then
    echo -e "${RED}[FAIL]${NC} ${HANDLERS} routes audited · ${VIOLATIONS} violations · ${EXEMPTIONS} exemptions" >&2
    cat >&2 <<'HELP'

Each violation handler must either:
  (a) call mask_pii_for_tier(payload, ctx.tier) on its response, OR
  (b) add an exemption comment within 10 lines above the @router decorator:
        # pii-mask: not-applicable — <reason text, ≥10 chars>

Templates:
  # pii-mask: not-applicable — health/observability endpoint, no customer data
  # pii-mask: not-applicable — aggregate counts only
  # pii-mask: not-applicable — webhook receiver, no PII in response
  # pii-mask: not-applicable — internal-only IDs / metadata, no customer fields
  # pii-mask: not-applicable — RedirectResponse / HTMLResponse, no JSON body
  # pii-mask: not-applicable — mutation returning ack only

Doctrine: ~/.claude/rules/foundations.md §Rigor (Anti-DNA #patch).
File-level escape hatch: '# pii-mask-lint: ignore' (use sparingly).
HELP
    exit 1
fi

echo -e "${GREEN}[PASS]${NC} ${HANDLERS} routes audited · 0 violations · ${EXEMPTIONS} exemptions  (skipped: ${SKIPPED})"
exit 0
