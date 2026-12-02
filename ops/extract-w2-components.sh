#!/usr/bin/env bash
# ops/extract-w2-components.sh — assemble wave W2 (S1b fact build, S1c reconcile + guards)
# VERBATIM from the pack, addressed by FENCE not line number.
#
# Same mechanism as ops/extract-w1-migrations.sh, and for the same reason: a line range
# silently truncates the moment its source is edited, and a byte-diff against that range
# still reports OK. W1 shipped a truncated view that way; only a live apply found it.
set -uo pipefail
cd "$(dirname "$0")/.."
PACK="specs/217-specialist-360-v2"
OUT="${W2_OUT:-.}"

# spec-file | lang | fence-index | destination
MANIFEST='
S1b|python|1|src/workers/specialist_wbr_fact_build.py
S1b|ini|1|ops/systemd/voc-ct-specialist-wbr-fact-build.service
S1b|ini|2|ops/systemd/voc-ct-specialist-wbr-fact-build.timer
S1b|python|3|tests/workers/test_specialist_wbr_fact_build.py
S1c|python|1|scripts/reconcile_wbr_week.py
S1c|python|2|tests/workers/test_reconcile_wbr_week.py
'

fence() {  # fence <file> <lang> <index>
  FENCE_LANG="$2" FENCE_IDX="$3" python3 - "$1" <<'PY'
import os, sys
lang = os.environ["FENCE_LANG"]; idx = int(os.environ["FENCE_IDX"])
n, out, inside = 0, [], False
for ln in open(sys.argv[1]).read().split("\n"):
    if ln.startswith("```"):
        if not inside:
            if ln.strip() == "```" + lang:
                n += 1
                inside = (n == idx)
            continue
        inside = False
        break
    elif inside:
        out.append(ln)
print("\n".join(out))
PY
}

FAIL=0
echo "=== W2 EXTRACTION ==="
while IFS='|' read -r spec lang idx dest; do
  [ -z "$spec" ] && continue
  src="$PACK/components/$spec.md"
  [ -f "$src" ] || { echo "  MISSING SPEC $src"; FAIL=1; continue; }
  body=$(fence "$src" "$lang" "$idx")
  if [ -z "$body" ]; then echo "  EMPTY FENCE $spec#$lang$idx"; FAIL=1; continue; fi
  mkdir -p "$(dirname "$OUT/$dest")"
  printf '%s\n' "$body" > "$OUT/$dest"

  # Structural gate, per language. A truncated file must not pass.
  case "$lang" in
    python)
      if python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" "$OUT/$dest" 2>/dev/null; then
        st="parses"
      else st="SYNTAX ERROR"; FAIL=1; fi ;;
    ini)
      if grep -qE '^\[(Unit|Service|Timer|Install)\]' "$OUT/$dest"; then st="has systemd sections"
      else st="NO SYSTEMD SECTION"; FAIL=1; fi ;;
    *) st="-" ;;
  esac
  printf '  %-46s %-5s lines=%-4s %s\n' "$dest" "$lang" "$(wc -l < "$OUT/$dest" | tr -d ' ')" "$st"
done <<< "$MANIFEST"
echo "=== FAIL=$FAIL ==="
exit "$FAIL"
