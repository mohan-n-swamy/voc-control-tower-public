#!/usr/bin/env bash
# check-deploy-coverage.sh — fail when a merged commit touches a service that
# was never redeployed.
#
# Why this exists: on 2026-08-31 PR #245 changed people_api (identity gains
# `tier`) AND the frontend (fail-closed governance nav gate). Only the frontend
# and specialist-360-api were shipped; people-api kept serving the old identity, so
# the fail-closed gate hid governance from EVERYONE, including rbac_admin.
# Nothing failed. This gate makes that class of miss exit 1.
#
# Mechanism: for each covered service, read the commit it is SERVING (healthz
# `commit` field, or the frontend's .deployed-commit stamp), then
#   git diff --name-only <served>..<HEAD> -- <the service's owned paths>
# Any hit = the service is stale = FAIL, listing the files.
#
# Coverage (deliberate, not exhaustive): the 217 blast radius —
#   people-api, specialist-360-api (healthz commit), frontend/auth-gate (stamp).
# Shared python (src/lib, src/shared) counts against BOTH backends.
# Other services have their own ship flows; extend SERVICES to adopt them.
#
# Usage:
#   bash ops/check-deploy-coverage.sh                  # from Mac (ssh ops_host)
#   VPS_LOCAL=1 bash ops/check-deploy-coverage.sh      # on the VPS itself
# Test override (fixture only — bypasses docker, uses the LOCAL repo):
#   COVERAGE_SERVED_people_api=<sha> COVERAGE_SERVED_specialist_360_api=skip \
#   COVERAGE_SERVED_frontend=skip bash ops/check-deploy-coverage.sh
set -euo pipefail

SSH_HOST="${SSH_HOST:-ops_host}"
VPS_REPO="${VPS_REPO:-/opt/voc-control-tower}"

run_vps() {
  if [[ "${VPS_LOCAL:-0}" == "1" ]]; then bash -c "$1"; else ssh "${SSH_HOST}" "$1"; fi
}

# name|healthz container:port OR stamp:<container>:<path>|owned paths (space-sep)
SERVICES=(
  "people_api|voc-ct-people-api:8025|src/services/people_api src/lib src/shared"
  "specialist_360_api|voc-ct-specialist-360:8006|src/services/specialist_360_api src/lib src/shared"
  "frontend|stamp:voc-ct-auth-gate:/app/src/services/auth_gate/static/dashboard/v2/.deployed-commit|frontend src/services/auth_gate"
)

overridden=0
for svc in "${SERVICES[@]}"; do
  name="${svc%%|*}"
  ov_var="COVERAGE_SERVED_${name}"
  [[ -n "${!ov_var:-}" ]] && overridden=1
done

if [[ "${overridden}" == "1" ]]; then
  # Fixture mode: diff against the LOCAL repo checkout.
  HEAD_COMMIT=$(git rev-parse HEAD)
  git_diff() { git diff --name-only "$1..${HEAD_COMMIT}" -- $2; }
else
  HEAD_COMMIT=$(run_vps "cd ${VPS_REPO} && git rev-parse HEAD")
  git_diff() { run_vps "cd ${VPS_REPO} && git diff --name-only $1..${HEAD_COMMIT} -- $2"; }
fi

fail=0
for svc in "${SERVICES[@]}"; do
  IFS='|' read -r name source paths <<< "${svc}"
  ov_var="COVERAGE_SERVED_${name}"
  served="${!ov_var:-}"
  if [[ "${served}" == "skip" ]]; then continue; fi
  if [[ -z "${served}" ]]; then
    if [[ "${source}" == stamp:* ]]; then
      c="${source#stamp:}"; container="${c%%:*}"; stamp="${c#*:}"
      served=$(run_vps "docker exec ${container} cat ${stamp} 2>/dev/null" | tr -d '[:space:]' || true)
    else
      container="${source%%:*}"; port="${source##*:}"
      served=$(run_vps "docker exec ${container} sh -c 'wget -qO- http://127.0.0.1:${port}/healthz 2>/dev/null || curl -s http://127.0.0.1:${port}/healthz'" \
        | python3 -c 'import json,sys; print(json.load(sys.stdin).get("commit",""))' 2>/dev/null || true)
    fi
  fi
  if [[ -z "${served}" ]]; then
    echo "FAIL ${name}: served commit UNKNOWN (no healthz commit / no stamp) — coverage unprovable."
    echo "     frontend stamp: ship-frontend.sh writes it; backfill: docker exec <c> sh -c 'echo <sha> > <stamp>'"
    fail=1; continue
  fi
  changed=$(git_diff "${served}" "${paths}") || { echo "FAIL ${name}: git diff failed (served=${served} not in repo?)"; fail=1; continue; }
  if [[ -n "${changed}" ]]; then
    n=$(wc -l <<< "${changed}" | tr -d ' ')
    echo "FAIL ${name}: serving ${served:0:12} but ${n} owned file(s) changed since then:"
    sed 's/^/       /' <<< "${changed}" | head -20
    fail=1
  else
    echo "OK   ${name}: serving ${served:0:12} == HEAD for its owned paths."
  fi
done

exit "${fail}"
