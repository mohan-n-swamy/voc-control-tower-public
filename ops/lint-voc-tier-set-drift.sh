#!/usr/bin/env bash
# lint-voc-tier-set-drift.sh — G-guard for the VOC tier resolver (commit 392e16e).
#
# ORIGINAL PURPOSE, unchanged: if a VOC tier exists in TIER_ORDER but is missing from
# the resolver's SQL tier filter, the resolver SILENTLY falls through to org_viewer —
# indistinguishable from an expired session, no alarm. That is the 2026-07-09 CRITICAL.
#
# REWRITTEN 2026-08-30 (spec 217 G-9). Two things changed and the old script could not
# express either:
#
#  1. The resolver's SQL is now BUILT from TIER_ORDER (auth_gate._build_tier_query), so
#     it cannot drift by construction. The old check grepped the source for a literal
#     IN list; against an f-string template it matched the template, extracted zero tier
#     names, and — under `set -euo pipefail` — aborted the whole lint before it reached
#     the reveal-PII sites. A guard that dies silently is worse than no guard. Site 1 is
#     now checked by IMPORTING the module and reading the GENERATED query.
#
#  2. The old rule was "every tier list must EQUAL the TIER_ORDER set". That was right
#     when all four VOC tiers could reveal PII. G-9 added five tiers, and the reveal-PII
#     gates must NOT contain them: a trainer (rank 5, one write on its own sessions) has
#     no business revealing customer PII. So the reveal-PII lists are a DELIBERATE SUBSET
#     and get their own invariant — declared below, and asserted exactly.
set -uo pipefail
cd "$(dirname "$0")/.."

# The tiers permitted to reveal PII. A DELIBERATE SUBSET of TIER_ORDER, not derived
# from it. Adding a tier here is a privacy decision and must be made deliberately.
# None of the five G-9 tiers are here, on purpose.
PII_TIERS="rbac_admin,stakeholder,voc_agent"

PII_SITES=(
  "src/services/voc_orchestrator/routes/reveal_pii.py"
  "src/services/specialist_360_api/routes/reveal_pii.py"
)

fail=0

# ── Site 1: the resolver. Check the GENERATED SQL, not the source template. ────────
gen=$(python3 - <<'PY'
import sys
sys.path.insert(0, ".")
try:
    from src.shared.auth_gate import TIER_ORDER, VOC_TIERS, _TIER_QUERY
except Exception as exc:                      # import failure is itself a finding
    print(f"IMPORT_ERROR {exc}")
    raise SystemExit(0)

head = _TIER_QUERY.split("ORDER BY", 1)[0]
if "tier IN (" not in head:
    print("NO_IN_CLAUSE")
    raise SystemExit(0)
inlist = head.split("tier IN (", 1)[1].split(")", 1)[0]
found = sorted(t.strip().strip("'\"") for t in inlist.split(",") if t.strip())
canon = sorted(VOC_TIERS)
expected = sorted(t for t in TIER_ORDER if t != "org_viewer")
print("GEN " + ",".join(found))
print("CANON " + ",".join(canon))
print("EXPECTED " + ",".join(expected))
PY
)
if grep -q 'IMPORT_ERROR\|NO_IN_CLAUSE' <<< "$gen"; then
  echo "TIER-SET GUARD BROKEN: cannot read the generated resolver query — $gen" >&2
  fail=1
else
  g=$(grep '^GEN '      <<< "$gen" | cut -d' ' -f2-)
  c=$(grep '^CANON '    <<< "$gen" | cut -d' ' -f2-)
  e=$(grep '^EXPECTED ' <<< "$gen" | cut -d' ' -f2-)
  echo "resolver IN list (generated): [$g]"
  if [ "$g" != "$c" ] || [ "$c" != "$e" ]; then
    echo "TIER-SET DRIFT in the resolver: generated [$g] vs VOC_TIERS [$c] vs TIER_ORDER [$e]" >&2
    fail=1
  else
    echo "ok: resolver query is derived from TIER_ORDER and agrees with it"
  fi
fi

# ── Sites 2/3: the reveal-PII gates. Must equal the declared subset exactly. ───────
for f in "${PII_SITES[@]}"; do
  [ -f "$f" ] || { echo "MISSING site: $f" >&2; fail=1; continue; }
  hits=$(grep -oE "tier IN \([^)]*\)" "$f" || true)
  if [ -z "$hits" ]; then
    echo "PII GATE MISSING in $f: no tier membership clause found" >&2
    fail=1
    continue
  fi
  while IFS= read -r inlist; do
    [ -z "$inlist" ] && continue
    got=$(grep -oE "'[a-z_]+'" <<< "$inlist" | tr -d "'" | sort -u | paste -sd, - || true)
    [ -z "$got" ] && continue
    if [ "$got" != "$PII_TIERS" ]; then
      echo "PII TIER DRIFT in $f: [$got] != declared PII set [$PII_TIERS]" >&2
      echo "  If this is intentional, change PII_TIERS in this script — that edit IS the privacy decision." >&2
      fail=1
    fi
  done <<< "$hits"
done

# Every declared PII tier must be a real tier, or the gate admits nobody and says nothing.
known=$(python3 -c "
import sys; sys.path.insert(0,'.')
from src.shared.auth_gate import TIER_ORDER
print(','.join(sorted(TIER_ORDER)))" 2>/dev/null || echo "")
if [ -n "$known" ]; then
  IFS=',' read -ra want <<< "$PII_TIERS"
  for t in "${want[@]}"; do
    if ! grep -qE "(^|,)$t(,|$)" <<< "$known"; then
      echo "PII set names '$t', which is not in TIER_ORDER — that gate can never match" >&2
      fail=1
    fi
  done
fi

if [ "$fail" -eq 0 ]; then
  echo "OK: resolver derived from TIER_ORDER; reveal-PII gates == [$PII_TIERS]"
fi
exit "$fail"
