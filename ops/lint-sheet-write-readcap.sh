#!/usr/bin/env bash
# lint-sheet-write-readcap.sh — G-guard for the aligned-write truncation bug class.
#
# WHY: build_wbr_channel.py wrote in [aligned] mode — computed values mapped onto
# EXISTING column-A labels to preserve conditional-format rules. The read of those
# labels was capped at a FIXED range `A1:A60`, but the label block grew past row 60,
# so trailing rows were never re-emitted and kept STALE values. Symptom: wk-29
# NPS-detractor channel row showed 25 while Overall showed 40 — a silent 15-row gap
# that survived a full re-run. Fixed 2026-07-07 (PR #72) by reading whole-column A:A.
#
# WHAT: flag any FIXED-height single-column read range (A1:A<N>, B1:B<N>, ...) used to
# read existing labels for an aligned/layout-preserving sheet write. A fixed cap can
# always be outgrown; whole-column `A:A` (Sheets returns up to the last non-empty row)
# can't. This is the durable detector so the same truncation never ships again.
#
# SCOPE: scripts that both (a) read a fixed A1:A<N> col range AND (b) write to a sheet
# (update_values / aligned_grid / _read_colA). Pure fresh-writers (full-grid overwrite)
# are exempt — they can't truncate.
#
# ESCAPE HATCH: `# guard:sheet-readcap ignore` on the offending line (rare — a genuinely
# fixed-height header block that will never grow).
#
# EXIT: 0 clean, 1 on any un-exempted fixed-cap read in an aligned-writer.

set -uo pipefail
cd "$(dirname "$0")/.." || exit 2

RED=$'\033[0;31m'; GRN=$'\033[0;32m'; CYN=$'\033[0;36m'; NC=$'\033[0m'
fail=0
checked=0

# Fixed single-column read range: A1:A60, B2:B80, etc. (col letter, digit start, digit end).
CAP_RE='["'\''!]([A-Z])1?[0-9]*:\1[0-9]+["'\'']'

# Only scripts that are aligned-writers: they call _read_colA or aligned_grid.
while IFS= read -r f; do
  grep -qE '_read_colA|aligned_grid' "$f" || continue
  checked=$((checked+1))
  while IFS=: read -r ln text; do
    [ -z "$ln" ] && continue
    printf '%s' "$text" | grep -q 'guard:sheet-readcap ignore' && continue
    echo "${RED}[ERROR]${NC} $f:$ln — fixed-height colA read cap in an aligned-writer"
    echo "        $(printf '%s' "$text" | sed -E 's/^[[:space:]]+//')"
    echo "        Fix: read whole column (A:A) — Sheets returns up to the last non-empty"
    echo "             row, so the label block can never be silently truncated."
    fail=1
  done < <(grep -nE "$CAP_RE" "$f")
done < <(find scripts -name 'build_wbr_*.py' -o -name '*.py' 2>/dev/null | grep -E 'scripts/' | sort -u)

if [ "$fail" -eq 0 ]; then
  echo "${GRN}[sheet-readcap-lint] PASSED.${NC} Checked $checked aligned-writer(s); no fixed-cap reads."
else
  echo "${CYN}[sheet-readcap-lint]${NC} Checked $checked aligned-writer(s)."
  echo "${RED}[sheet-readcap-lint] FAILED — fixed-height colA read cap(s) found.${NC}"
  echo "  A fixed A1:A<N> read truncates the label block when it grows (the 2026-07-07"
  echo "  WBR wk-29 stale-cell bug). Use A:A, or exempt with '# guard:sheet-readcap ignore'."
fi
exit "$fail"
