#!/usr/bin/env bash
# G-guard: the ladder CASE has exactly ONE derivation.
#
# C2-LADDER-SERVICE.md owns LADDER_CASE_SQL. C1's mig 173 and lld.md carry
# verbatim copies. This lint normalises whitespace and asserts all three are
# byte-identical, and that no copy reintroduces a NULL-earns-merit form.
#
# Why: pack 075 QA (2026-07-26) found C1's mig 173 had re-derived the CASE with
# `BOOL_AND(COALESCE(ratio >= 0.95, score IS NULL))` and no `score IS NOT NULL`
# filter — a completed assessment with a NULL score earned 'expert_certified',
# violating design/075-DATA-CONTRACT.md:447 and V-3 in lld.md. Two
# implementations of one contract drift. This guard makes that a CI failure.
#
# Usage: bash ops/lint-ladder-sql-single-source.sh [pack-dir]
# Exit 0 = all copies agree. Exit 1 = divergence or NULL-merit form found.

set -euo pipefail

PACK="${1:-specs/075-TrainingAcademy-lms-v3}"
FAIL=0

C1="$PACK/components/C1-MIGRATIONS.md"
C2="$PACK/components/C2-LADDER-SERVICE.md"
LLD="$PACK/lld.md"

for f in "$C1" "$C2" "$LLD"; do
  if [[ ! -f "$f" ]]; then
    echo "FAIL: missing $f"
    exit 1
  fi
done

# --- Check 1: no NULL-earns-merit forms anywhere in the pack -----------------
# Two known-bad shapes:
#   BOOL_AND(... >= 0.95 OR score IS NULL)          <- NULL passes the AND
#   BOOL_AND(COALESCE(... >= 0.95, score IS NULL))  <- NULL coalesces to TRUE
if grep -rn "0\.95 OR score IS NULL" "$PACK" 2>/dev/null; then
  echo "FAIL: 'OR score IS NULL' in a merit test — NULL score would earn Expert Certified."
  FAIL=1
fi
if grep -rn "COALESCE((score" "$PACK" 2>/dev/null; then
  echo "FAIL: COALESCE around the 95% ratio — NULL score would earn Expert Certified."
  FAIL=1
fi

# --- Check 2: the expert_certified arm must filter NULLs out -----------------
# In every copy, the expert_certified subquery must carry `AND score IS NOT NULL`.
for f in "$C1" "$C2" "$LLD"; do
  if ! grep -q "AND score IS NOT NULL" "$f"; then
    echo "FAIL: $f — expert_certified arm lacks 'AND score IS NOT NULL' filter."
    FAIL=1
  fi
done

# --- Check 3: all three CASE blocks are identical ---------------------------
# Extract from the first `CASE` line through the matching `END`, strip leading
# whitespace and blank lines so indentation differences between a Python
# triple-quoted string and inline SQL do not register as divergence.
#
# The trailing `END` is normalised to bare `END`: call sites alias the result
# (`END as rung_id`) while C2's fragment ends at `END`. That alias belongs to
# the caller, not to the shared rule, so it must not count as divergence.
extract_case() {
  awk '/^[[:space:]]*CASE[[:space:]]*$/{f=1} f{print} /^[[:space:]]*END([[:space:]]|$)/{if(f) exit}' "$1" \
    | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' \
    | sed 's/^END .*$/END/' \
    | grep -v '^$' \
    | grep -v '^--'
}

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

extract_case "$C1"  > "$TMP/c1.sql"
extract_case "$C2"  > "$TMP/c2.sql"
extract_case "$LLD" > "$TMP/lld.sql"

for n in c1 c2 lld; do
  if [[ ! -s "$TMP/$n.sql" ]]; then
    echo "FAIL: could not extract a CASE block for '$n' — check the fragment markers."
    FAIL=1
  fi
done

if [[ $FAIL -eq 0 ]]; then
  if ! diff -q "$TMP/c2.sql" "$TMP/c1.sql" >/dev/null; then
    echo "FAIL: C1 mig 173 CASE diverges from C2's LADDER_CASE_SQL:"
    diff "$TMP/c2.sql" "$TMP/c1.sql" || true
    FAIL=1
  fi
  if ! diff -q "$TMP/c2.sql" "$TMP/lld.sql" >/dev/null; then
    echo "FAIL: lld.md CASE diverges from C2's LADDER_CASE_SQL:"
    diff "$TMP/c2.sql" "$TMP/lld.sql" || true
    FAIL=1
  fi
fi

if [[ $FAIL -ne 0 ]]; then
  echo
  echo "The ladder rule lives in ONE place: $C2 (LADDER_CASE_SQL)."
  echo "Edit it there, then paste it verbatim into C1 mig 173 and lld.md."
  exit 1
fi

echo "OK: ladder CASE identical across C1 / C2 / lld.md; no NULL-earns-merit forms."
