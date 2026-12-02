#!/usr/bin/env bash
# lint-r69-no-regression.sh — R69 gate: a v1 view the redesign does not replace must
# not go dark at the 217 cutover.
#
# Mohan, 2026-08-29: "when you change screene in specialist 360 make sure you dont kill the
# view we have already and not covered by our redesign … like the sertahc window."
#
# Two halves, because they fail differently:
#   API  — the specialist-360 service's route table. Derived from the app object itself and
#          diffed against the frozen baseline. v2 may ADD; a MISSING route is exit 1.
#   SPA  — hash routes. A curl cannot test one (every #x returns the same index.html),
#          so the router's own code is asserted by vitest.
#
# Usage:
#   bash ops/lint-r69-no-regression.sh              # both halves, exit 0/1
#   bash ops/lint-r69-no-regression.sh --emit-api   # print the derived API surface
#   bash ops/lint-r69-no-regression.sh --served     # + probe the RUNNING service (deploy-time)
#
# --served is the only half that proves the SERVED artefact matches the built one; it
# needs :8006 reachable (VPS, or an ssh tunnel). Without it this script proves the TREE
# is clean, not the deployment.
#
# Exit codes: 0 all pass · 1 a route the baseline lists is gone · 2 the gate could not run.
set -uo pipefail
cd "$(dirname "$0")/.."

API_BASELINE="specs/217-specialist-360-v2/.qa/r69-v1-api-routes.txt"
SPA_BASELINE="specs/217-specialist-360-v2/.qa/r69-v1-spa-routes.tsv"
SPA_TEST="src/lib/__tests__/r69-spa-routes.test.ts"
SPECIALIST_360_ORIGIN="${SPECIALIST_360_ORIGIN:-http://localhost:8006}"

emit_api() {
  python3 - <<'PY'
import inspect, os, sys
sys.path.insert(0, ".")
from src.services.specialist_360_api.main import app
root = os.path.abspath(".")
out = []
for r in app.routes:
    for m in sorted(getattr(r, "methods", None) or []):
        if m == "HEAD":
            continue
        ep = inspect.unwrap(getattr(r, "endpoint", None) or (lambda: None))
        try:
            src = os.path.relpath(inspect.getsourcefile(ep), root)
        except Exception:
            continue
        # Framework-generated routes (/docs, /openapi.json, /redoc) live in site-packages.
        # They are FastAPI's surface, not this service's — excluded from the baseline.
        if src.startswith(".."):
            continue
        out.append(f"{m} {r.path}")
print("\n".join(set(out)))
PY
}

if [ "${1:-}" = "--emit-api" ]; then emit_api; exit $?; fi

fail=0
step() { printf '\n── %s\n' "$*"; }

# ───────────────────────────────────────────────────────────────────────────
# 1. API surface — derived from the tree, diffed against the frozen baseline
# ───────────────────────────────────────────────────────────────────────────
step "R69/A · specialist-360 API surface vs $API_BASELINE"
[ -f "$API_BASELINE" ] || { echo "[FAIL] baseline missing: $API_BASELINE"; exit 2; }
grep -v '^#' "$API_BASELINE" | grep -v '^[[:space:]]*$' | cut -f1 | LC_ALL=C sort -u > /tmp/r69-want.txt
if ! emit_api | LC_ALL=C sort -u > /tmp/r69-have.txt 2>/tmp/r69-err.txt; then
  echo "[FAIL] could not import the app — the gate did not run (UNRUN, not green):"
  sed 's/^/        /' /tmp/r69-err.txt
  exit 2
fi
missing="$(LC_ALL=C comm -23 /tmp/r69-want.txt /tmp/r69-have.txt)"
if [ -n "$missing" ]; then
  echo "[FAIL] v1 routes no longer registered — R69 breach:"
  echo "$missing" | sed 's/^/        /'
  fail=1
else
  echo "[PASS] all $(wc -l < /tmp/r69-want.txt | tr -d ' ') baselined routes still registered"
fi
added="$(LC_ALL=C comm -13 /tmp/r69-want.txt /tmp/r69-have.txt)"
[ -n "$added" ] && { echo "[INFO] v2 additions (allowed, execution-plan.md:221):"; echo "$added" | sed 's/^/        /'; }

# ───────────────────────────────────────────────────────────────────────────
# 2. SPA destinations — the router's own code, via vitest
# ───────────────────────────────────────────────────────────────────────────
step "R69/B · SPA destinations vs $SPA_BASELINE"
[ -f "$SPA_BASELINE" ] || { echo "[FAIL] baseline missing: $SPA_BASELINE"; exit 2; }
if (cd frontend && npx --no-install vitest run "$SPA_TEST" >/tmp/r69-vitest.log 2>&1); then
  echo "[PASS] $(grep -oE 'Tests +[0-9]+ passed' /tmp/r69-vitest.log | tail -1)"
else
  echo "[FAIL] a v1 destination stopped resolving — R69 breach:"
  sed 's/^/        /' /tmp/r69-vitest.log | tail -40
  fail=1
fi

# ───────────────────────────────────────────────────────────────────────────
# 3. Served == built (deploy-time only, --served). Reachable-but-gated passes;
#    404 / 405 is a dead route. Never treat a connection failure as green.
# ───────────────────────────────────────────────────────────────────────────
if [ "${1:-}" = "--served" ]; then
  step "R69/C · SERVED surface at $SPECIALIST_360_ORIGIN"
  if ! curl -sf --max-time 5 "$SPECIALIST_360_ORIGIN/openapi.json" -o /tmp/r69-openapi.json; then
    echo "[UNRUN] $SPECIALIST_360_ORIGIN/openapi.json unreachable — NOT a pass. Run this on the VPS."
    fail=1
  else
    jq -r '.paths | to_entries[] | .key as $p | .value | keys[] | (ascii_upcase + " " + $p)' \
      /tmp/r69-openapi.json | LC_ALL=C sort -u > /tmp/r69-served.txt
    gone="$(LC_ALL=C comm -23 /tmp/r69-want.txt /tmp/r69-served.txt)"
    if [ -n "$gone" ]; then
      echo "[FAIL] the RUNNING service no longer serves:"; echo "$gone" | sed 's/^/        /'; fail=1
    else
      echo "[PASS] every baselined route is in the served openapi"
    fi
  fi

  step "R69/C · Netra still answers (absolute href out of the SPA, AppShell.tsx:77)"
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 https://app.example.org/netra/ || echo 000)"
  case "$code" in
    200|301|302|401|403) echo "[PASS] /netra/ → $code (reachable or gated)" ;;
    *) echo "[FAIL] /netra/ → $code (expected 200/30x/401/403; 404 = dead)"; fail=1 ;;
  esac
fi

printf '\n'
[ "$fail" -eq 0 ] && echo "R69 gate: PASS" || echo "R69 gate: FAIL"
exit "$fail"
