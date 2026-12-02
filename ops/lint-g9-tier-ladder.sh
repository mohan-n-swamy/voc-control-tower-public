#!/usr/bin/env bash
# G-9 tier-ladder guard — ban-the-shape.
#
# The ladder has exactly ONE source: specs/217-specialist-360-v2/decisions-G9-R6-R49-LOCKED.md §G-9.
# This lint DERIVES the ranks from that table and fails if any pack file, or the live
# auth_gate.py, asserts a different number for the same tier.
#
# Why it exists: the pack shipped `trainer = 15` in 15 places. At 15 a trainer outranks
# voc_agent (10) and passes require_tier("voc_agent") — a VoC case-rights leak. Mohan locked
# trainer = 5 on 2026-08-30. A number restated in 15 files WILL drift again; this makes the
# drift fail loudly instead of shipping.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2
LOCK="specs/217-specialist-360-v2/decisions-G9-R6-R49-LOCKED.md"
PACK="specs/217-specialist-360-v2"
[ -f "$LOCK" ] || { echo "FAIL: locked source missing: $LOCK"; exit 2; }

# Derive: rows look like  | `trainer` | **5** | who | new |
declare -a TIERS RANKS
while IFS='|' read -r _ t r _rest; do
  t=$(echo "$t" | sed 's/(.*)//' | tr -d ' `*'); r=$(echo "$r" | tr -d ' `*')
  [[ "$t" =~ ^[a-z_]+$ ]] || continue
  [[ "$r" =~ ^[0-9]+$ ]] || continue
  TIERS+=("$t"); RANKS+=("$r")
done < <(sed -n '/^## G-9/,/^---/p' "$LOCK")

[ "${#TIERS[@]}" -ge 5 ] || { echo "FAIL: parsed only ${#TIERS[@]} tiers from $LOCK — table shape changed"; exit 2; }
echo "ladder (derived from $LOCK):"
for i in "${!TIERS[@]}"; do printf '  %-18s %s\n' "${TIERS[$i]}" "${RANKS[$i]}"; done

FAIL=0
# 1. No pack file may assert a DIFFERENT rank for a locked tier.
#    .qa/ is excluded: those are audit receipts that deliberately quote superseded values
#    when recording what was found and fixed. Spec files are not.
for i in "${!TIERS[@]}"; do
  t="${TIERS[$i]}"; want="${RANKS[$i]}"
  # forms: "trainer": N   |   TIER_ORDER['trainer'] = N   |   trainer N   |   TIER_ORDER["trainer"] == N
  hits=$(grep -rnoE "(\"$t\"[[:space:]]*:[[:space:]]*[0-9]+|TIER_ORDER\[['\"]$t['\"]\][[:space:]]*[=]{1,2}[[:space:]]*[0-9]+|\b$t[[:space:]]+[0-9]+\b)" \
          "$PACK" --include='*.md' 2>/dev/null \
        | grep -v "$(basename "$LOCK")" | grep -v '/\.qa/' || true)
  while IFS= read -r h; do
    [ -z "$h" ] && continue
    got=$(echo "$h" | grep -oE '[0-9]+$')
    [ -z "$got" ] && continue
    if [ "$got" != "$want" ]; then
      echo "FAIL rank-drift: $h   (locked $t = $want)"
      FAIL=1
    fi
  done <<< "$hits"
done

# 2. trainer must sit strictly below voc_agent — the capability-leak invariant.
tr_rank=""; va_rank=""
for i in "${!TIERS[@]}"; do
  [ "${TIERS[$i]}" = "trainer" ]   && tr_rank="${RANKS[$i]}"
  [ "${TIERS[$i]}" = "voc_agent" ] && va_rank="${RANKS[$i]}"
done
if [ -n "$tr_rank" ] && [ -n "$va_rank" ]; then
  if [ "$tr_rank" -ge "$va_rank" ]; then
    echo "FAIL invariant: trainer ($tr_rank) must be < voc_agent ($va_rank) — VoC case-rights leak"
    FAIL=1
  else
    echo "ok: trainer ($tr_rank) < voc_agent ($va_rank)"
  fi
fi

# 3. If C2g has landed in real code, auth_gate.py must match the locked ladder.
AG="src/shared/auth_gate.py"
if [ -f "$AG" ] && grep -q '"trainer"' "$AG"; then
  for i in "${!TIERS[@]}"; do
    t="${TIERS[$i]}"; want="${RANKS[$i]}"
    got=$(grep -oE "\"$t\"[[:space:]]*:[[:space:]]*[0-9]+" "$AG" | grep -oE '[0-9]+$' | head -1)
    if [ -n "$got" ] && [ "$got" != "$want" ]; then
      echo "FAIL live-code: $AG has $t = $got, locked = $want"; FAIL=1
    fi
  done
  echo "ok: $AG checked against the locked ladder"
else
  echo "note: $AG has no trainer key yet (C2g not landed) — live-code check skipped"
fi

[ "$FAIL" = 0 ] && echo "G-9 LADDER OK" || echo "G-9 LADDER DRIFT"
exit $FAIL
