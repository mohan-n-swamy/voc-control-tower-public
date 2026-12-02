#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LEDGER="${ROOT}/docs/PRD-ACCEPTANCE-LEDGER.md"

fail() { echo "FAIL: PRD acceptance ledger: $*" >&2; exit 1; }
[[ -f "${LEDGER}" ]] || fail "missing ${LEDGER}"

for criterion in '§6.1' '§6.2' '§6.3' '§6.4' '§6.5' '§6.6' \
                 '§7 business-hours availability' '§7 tool-to-Sheet accuracy' \
                 '§7 complaint-data access control' '§7 attributed audit trail' \
                 '§10 average handling time' '§10 manual data-entry steps' \
                 '§10 VoC log completeness' '§10 email draft-to-send' \
                 '§10 history lookup'; do
    grep -Fq "| ${criterion}" "${LEDGER}" || fail "missing row ${criterion}"
done

if grep -Eqi '\b(TBD|should work|done today)\b' "${LEDGER}"; then
    fail "forbidden speculative completion language"
fi

bad_status="$({
    awk -F'|' '
      /^\| (¢|§)/ {
        status=$3
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", status)
        if (status !~ /^(complete|partial|disabled|blocked|unproven)$/) print NR ":" status
      }
    ' "${LEDGER}"
} || true)"
[[ -z "${bad_status}" ]] || fail "invalid status at ${bad_status}"

short_rows="$(awk -F'|' '/^\| (¢|§)/ && NF != 8 {print NR ":" NF}' "${LEDGER}")"
[[ -z "${short_rows}" ]] || fail "rows must have exactly six fields: ${short_rows}"

echo "PASS: PRD acceptance ledger complete and status-valid"
