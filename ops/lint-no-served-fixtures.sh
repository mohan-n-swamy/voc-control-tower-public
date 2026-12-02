#!/usr/bin/env bash
# lint-no-served-fixtures.sh — fail if the served workbench renders data.jsx MOCK
# CASE DATA. G-guard for spec 060: the UI must fetch live data via VocApi, never
# mock ticket/case globals.
#
# NOTE: this bundle uses Babel-Standalone GLOBAL SCRIPT loading, not ES modules —
# the coupling is a <script src> tag + global-name references, not `import`. The
# ES-import greps in the first draft could never fire (false-green). This guard
# detects the mock CASE-DATA globals directly.
#
# ALLOWED (NOT banned): data.jsx STAYS loaded because it still supplies static
# UI-config maps (SLA_STATES, DOMAIN_TO_PILL) + SELF identity (AGENTS) — none of
# which are mock case data. Extracting those to a ui_config.jsx so data.jsx can be
# dropped is an out-of-scope follow-up.
set -euo pipefail
cd "$(dirname "$0")/.."
# Both the SOURCE prototype and the DEPLOYED copy (served at /dashboard/workbench-proto/
# by auth-gate) must be fixture-free — else a fixture could sneak back into the served
# copy without the source failing. Guard both.
UI_DIRS="ui_kits/voc_workbench src/services/auth_gate/static/dashboard/workbench-proto"
SERVED="app.jsx components.jsx leaderboard.jsx"
# Mock CASE-DATA globals = "rendering a fake case/ticket". AGENTS/SLA_STATES/
# DOMAIN_TO_PILL are deliberately EXCLUDED (UI config / identity, allowed).
FIXTURE_GLOBALS='GENERATED_TICKETS|TICKET_FIXTURES|window\.CUSTOMERS|window\.specialist|KANBAN_FIXTURE|CASE_FIXTURE|mockData|SAMPLE_CASE'
fail=0
for UI in $UI_DIRS; do
  [ -d "$UI" ] || continue
  for f in $SERVED; do
    [ -f "$UI/$f" ] || continue
    if grep -nE "$FIXTURE_GLOBALS" "$UI/$f"; then
      echo "FIXTURE-GLOBAL (mock case data) used in served file $UI/$f — spec 060 forbids it (wire VocApi)" >&2
      fail=1
    fi
  done
  # index.html must load the live seam.
  if [ -f "$UI/index.html" ] && ! grep -q "api_client.jsx" "$UI/index.html"; then
    echo "index.html does not load api_client.jsx in $UI — live seam missing" >&2
    fail=1
  fi
done
[ "$fail" -eq 0 ] && echo "OK: no served mock case-data globals; live seam present (source + deployed)"
exit "$fail"
