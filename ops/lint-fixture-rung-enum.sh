#!/usr/bin/env bash
# G-guard: test fixtures may not carry retired ladder rung names.
#
# The failure this prevents (074, 2026-07-26): the ladder went 5 rungs -> 4.
# The frontend suite stayed GREEN through the change because its FIXTURES also
# used the retired names — the tests agreed with themselves while disagreeing
# with the contract. Green tests are not evidence on a contract change unless
# the fixtures are pinned to the live enum.
#
# Rule: the only rung names allowed in a fixture literal are the four in
# frontend/src/lib/ladder-levels.ts. Retired names may still appear in:
#   - negative assertions  (expect(...).not.toContain('Audited'))
#   - comments             (// migration 177 retired 'Distinction')
# ...because those document the retirement rather than depend on it.
#
# Usage: bash ops/lint-fixture-rung-enum.sh [repo-root]
# Exit 0 = no retired rung names in fixture data. Exit 1 = drift found.

set -euo pipefail

ROOT="${1:-.}"
cd "$ROOT"

# Retired 5-tier rung names, restricted to the ones that are UNAMBIGUOUS.
#
# Deliberately EXCLUDED: 'Assigned' and 'Certified' on their own. Both are
# ordinary English that the UI uses as column labels ("label: 'Assigned'") and
# as part of the CURRENT rung name ("Expert Certified"). Matching them produced
# hundreds of false hits and a lint nobody would keep running.
#
# 'Audited' and 'Distinction' have no meaning in the four-rung ladder, so any
# appearance as fixture data is drift by definition. Retired names that ARE
# ambiguous get caught by the key check below instead, which flags any ladder
# object keyed by something outside the four live rung ids.
RETIRED=(
  "Completed with Distinction"
  "Distinction"
  "Audited"
)

SEARCH_DIRS=()
[[ -d frontend/src ]] && SEARCH_DIRS+=(frontend/src)
[[ -d tests ]]        && SEARCH_DIRS+=(tests)
[[ -d src ]]          && SEARCH_DIRS+=(src)

# Built bundles are generated output, not authored fixtures. Minified JS also
# blows the output up to hundreds of KB and buries the real hits.
EXCLUDES=(
  --exclude-dir=node_modules
  --exclude-dir=dist
  --exclude-dir=build
  --exclude-dir=assets
  --exclude-dir=static
  --exclude-dir=__snapshots__
  --exclude='*.min.js'
  --exclude='*-[A-Za-z0-9_]*.js'   # vite/rollup content-hashed bundles
)

if [[ ${#SEARCH_DIRS[@]} -eq 0 ]]; then
  echo "FAIL: no source directories found under $ROOT"
  exit 1
fi

FAIL=0
HITS=$(mktemp); trap 'rm -f "$HITS"' EXIT

for name in "${RETIRED[@]}"; do
  # Fixture-shaped usage only: the name as an object key or quoted value.
  # Matches:  Audited: 0   |   'Audited':   |   "Audited":   |   : 'Audited'
  grep -rnE "(['\"]?${name}['\"]?[[:space:]]*:)|(:[[:space:]]*['\"]${name}['\"])" \
    "${SEARCH_DIRS[@]}" \
    --include='*.ts' --include='*.tsx' --include='*.js' \
    --include='*.py' --include='*.json' "${EXCLUDES[@]}" \
    2>/dev/null \
    | grep -v "\.not\.toContain" \
    | grep -v "notToContain" \
    | grep -vE "^[^:]+:[0-9]+:[[:space:]]*(//|#|\*)" \
    >> "$HITS" || true
done

# --- Key check: a ladder object keyed by anything outside the four rungs -----
# Any `by_ladder` / `ladder_counts` / `ladder_distribution` object literal must
# be keyed ONLY by the four live rung ids. A key outside that set is the old
# ladder, whatever it is called. This catches drift the name list would miss.
#
# Object literals only — a bare positional array (`ladder_counts: [0,0,0,0]`)
# is a separate defect class covered by the states-as-numbers review, not here.
grep -rnE "(by_ladder|ladder_counts|ladder_distribution)[[:space:]]*:[[:space:]]*\{" \
  "${SEARCH_DIRS[@]}" \
  --include='*.ts' --include='*.tsx' --include='*.js' \
  --include='*.py' --include='*.json' "${EXCLUDES[@]}" \
  2>/dev/null \
  | grep -vE "^[^:]+:[0-9]+:[[:space:]]*(//|#|\*)" \
  > "$HITS.shape" || true

while IFS= read -r line; do
  [[ -z "$line" ]] && continue
  # Isolate the ladder object's OWN brace — the text after `<ladder-key>: {`,
  # up to its closing brace. Splitting on the first `{` in the line would grab
  # an enclosing object and leave `by_ladder:` itself looking like a stray key.
  literal=$(printf '%s' "$line" \
    | sed -E 's/^.*(by_ladder|ladder_counts|ladder_distribution)[[:space:]]*:[[:space:]]*\{//')
  literal="${literal%%\}*}"
  stripped=$(printf '%s' "$literal" \
    | sed -E "s/['\"]?(expert_certified|completed|incomplete|not_started)['\"]?[[:space:]]*:[[:space:]]*[0-9]+//g")
  # Anything left that looks like `key:` is a rung name outside the contract.
  if printf '%s' "$stripped" | grep -qE "[A-Za-z'\"][A-Za-z ']*['\"]?[[:space:]]*:"; then
    printf '%s\n' "$line" >> "$HITS"
  fi
done < "$HITS.shape"
rm -f "$HITS.shape"

if [[ -s "$HITS" ]]; then
  echo "FAIL: retired ladder rung name(s) used as fixture data:"
  echo
  sort -u "$HITS"
  echo
  echo "These fixtures encode the pre-migration-177 five-rung ladder. A test"
  echo "built on them passes even when the four-rung contract is broken —"
  echo "which is exactly how the 074 regression stayed green."
  echo
  echo "Fix: rebuild the fixture from the live enum in"
  echo "     frontend/src/lib/ladder-levels.ts"
  echo "     (expert_certified | completed | incomplete | not_started)."
  FAIL=1
fi

if [[ $FAIL -eq 0 ]]; then
  echo "OK: no retired rung names in fixture data."
fi
exit $FAIL
