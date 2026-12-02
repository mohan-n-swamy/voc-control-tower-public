#!/usr/bin/env bash
# ops/verify-m12.sh — post-deploy verification for M12 W3 freshdesk_recent.
#
# Runs the V-gates from docs/plans/freshdesk-recent-spec.md against the
# live freshdesk-recent-api service on :8016. Idempotent. Safe to re-run.
#
# Pass criteria:
#   V1 service /healthz returns 200 + status=ok
#   V2 service /readyz returns 200 + interaction_row_count >= 0 + schema_present=true
#   V3 /metrics returns Prometheus exposition format (text/plain; version=0.0.4)
#   V4 /v1/case/{queue_id}/recent-tickets returns JSON shape (when queue_id provided)
#   V5 worker module is importable (smoke check: python -m … --help)
#   G1 freshdesk_recent schema is owned by voc_freshdesk_recent (single-writer)
#
# Usage:
#   bash ops/verify-m12.sh
#   VERIFY_M12_QUEUE_ID=12345 bash ops/verify-m12.sh
#   VOC_CT_INTERNAL_API_KEY=… DATABASE_URL=postgresql://… bash ops/verify-m12.sh

set -uo pipefail

HOST="${VERIFY_M12_HOST:-127.0.0.1}"
PORT="${VERIFY_M12_PORT:-8016}"
BASE="http://${HOST}:${PORT}"

OK=0
FAIL=0
emit_ok()   { echo "[OK]   $1"; OK=$((OK+1)); }
emit_fail() { echo "[FAIL] $1 — $2" >&2; FAIL=$((FAIL+1)); }

# ─── V1: /healthz ─────────────────────────────────────────────────────────
H=$(curl -fsS "${BASE}/healthz" 2>/dev/null || echo '')
if echo "${H}" | python3 -c "import sys,json; b=json.load(sys.stdin); assert b.get('status')=='ok'" 2>/dev/null; then
    emit_ok "V1 /healthz status=ok"
else
    emit_fail "V1 /healthz" "expected status=ok, got: ${H:0:200}"
fi

# ─── V2: /readyz ──────────────────────────────────────────────────────────
R=$(curl -fsS "${BASE}/readyz" 2>/dev/null || echo '')
if echo "${R}" | python3 -c "
import sys,json
b=json.load(sys.stdin)
assert b.get('status')=='ready', 'status!=ready'
assert b.get('schema_present') is True, 'schema_present!=True'
n = b.get('interaction_row_count')
assert isinstance(n,int) and n>=0, f'interaction_row_count not int>=0: {n!r}'
" 2>/dev/null; then
    N=$(echo "${R}" | python3 -c "import sys,json; print(json.load(sys.stdin)['interaction_row_count'])" 2>/dev/null)
    emit_ok "V2 /readyz schema_present=true, interaction_row_count=${N}"
else
    emit_fail "V2 /readyz" "shape mismatch: ${R:0:200}"
fi

# ─── V3: /metrics ─────────────────────────────────────────────────────────
M=$(curl -fsS -D /tmp/m12-metrics-hdr -o /tmp/m12-metrics-body "${BASE}/metrics" 2>/dev/null && cat /tmp/m12-metrics-hdr 2>/dev/null || echo '')
CT=$(echo "${M}" | grep -i '^content-type:' | head -1 | tr -d '\r')
if echo "${CT}" | grep -qi 'text/plain'; then
    # Check at least one HELP line in body (Prometheus exposition contains them)
    if grep -q '^# HELP\|^# TYPE\|_total' /tmp/m12-metrics-body 2>/dev/null; then
        emit_ok "V3 /metrics Prometheus exposition (${CT})"
    else
        emit_fail "V3 /metrics" "no Prometheus markers in body"
    fi
else
    emit_fail "V3 /metrics" "expected text/plain, got: ${CT:-no Content-Type}"
fi

# ─── V4: /v1/case/{id}/recent-tickets (auth-gated) ─────────────────────────
QID="${VERIFY_M12_QUEUE_ID:-}"
if [ -z "${VOC_CT_INTERNAL_API_KEY:-}" ]; then
    emit_fail "V4 /v1/case/{id}/recent-tickets" "VOC_CT_INTERNAL_API_KEY not set, skipping"
elif [ -z "${QID}" ]; then
    # No queue_id provided — exercise the auth gate only (expect 401/403 without key,
    # then 4xx/200 with key on a probe id). Smoke: with key, request a sentinel id
    # and accept any 2xx/4xx (NOT 5xx) as "service is live + auth honored".
    CODE=$(curl -s -o /dev/null -w '%{http_code}' \
        -H "X-Internal-Key: ${VOC_CT_INTERNAL_API_KEY}" \
        "${BASE}/v1/case/0/recent-tickets" 2>/dev/null || echo 000)
    if [[ "${CODE}" =~ ^(2|4) ]]; then
        emit_ok "V4 /v1/case/0/recent-tickets reachable (${CODE}); set VERIFY_M12_QUEUE_ID for shape check"
    else
        emit_fail "V4 /v1/case/0/recent-tickets" "expected 2xx/4xx, got ${CODE}"
    fi
else
    BODY=$(curl -fsS -H "X-Internal-Key: ${VOC_CT_INTERNAL_API_KEY}" \
        "${BASE}/v1/case/${QID}/recent-tickets" 2>/dev/null || echo '')
    if echo "${BODY}" | python3 -c "
import sys,json
b=json.load(sys.stdin)
# Spec §6: response is a list (possibly empty) OR an object with a 'tickets' key.
assert isinstance(b, (list, dict)), f'expected list/dict, got {type(b).__name__}'
if isinstance(b, dict):
    assert 'tickets' in b or 'recent_tickets' in b or 'items' in b, 'no list field in response'
" 2>/dev/null; then
        emit_ok "V4 /v1/case/${QID}/recent-tickets JSON shape ok"
    else
        emit_fail "V4 /v1/case/${QID}/recent-tickets" "shape mismatch: ${BODY:0:200}"
    fi
fi

# ─── V5: worker module importable ─────────────────────────────────────────
# cd to repo root + add to PYTHONPATH so flat `import src.…` works without
# a venv. Works in both dev (venv active) and prod (containerised worker).
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
if PYTHONPATH="$(pwd):${PYTHONPATH:-}" python3 -c "import importlib; importlib.import_module('src.workers.freshdesk_recent_sync')" 2>/dev/null; then
    emit_ok "V5 worker module importable"
elif command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -q '^voc-ct-freshdesk-recent$'; then
    # Fall back to docker exec — production deploy runs without a host-side venv.
    if docker exec voc-ct-freshdesk-recent python3 -c "import importlib; importlib.import_module('src.workers.freshdesk_recent_sync')" 2>/dev/null; then
        emit_ok "V5 worker module importable (via docker exec)"
    else
        emit_fail "V5 worker module" "import failed in container too"
    fi
else
    emit_fail "V5 worker module" "import failed (run from repo root with venv active, or with the container running)"
fi

# ─── G1: freshdesk_recent schema owned by voc_freshdesk_recent ─────────────
# Branch ORDER matters. DATABASE_URL on the VPS uses container-DNS hostname
# `@voc-ct-db:5432/…` which fails to resolve from the host shell. So we
# prefer (a) explicit override, (b) docker exec into the DB container
# (always works on the VPS), (c) admin password + explicit host (when env
# is sourced), and only fall back to DATABASE_URL last.
if [[ -n "${DATA_QUALITY_PSQL_CMD:-}" ]]; then
    PSQL="${DATA_QUALITY_PSQL_CMD}"
elif command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' 2>/dev/null | grep -q '^voc-ct-db$'; then
    PSQL="docker exec voc-ct-db psql -U voc_ct_admin -d voc_control_tower"
elif [[ -n "${VOC_PG_ADMIN_PASSWORD:-}" ]]; then
    PSQL="env PGPASSWORD=${VOC_PG_ADMIN_PASSWORD} psql -h ${PG_HOST:-localhost} -p ${PG_PORT:-5434} -U voc_ct_admin -d ${PG_DB:-voc_control_tower}"
elif [[ -n "${DATABASE_URL:-}" ]]; then
    PSQL="psql ${DATABASE_URL}"
else
    PSQL=""
fi

if [[ -n "${PSQL}" ]]; then
    OWNER=$(${PSQL} -At -c "SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname='freshdesk_recent'" 2>/dev/null || echo X)
    if [[ "${OWNER}" == "voc_freshdesk_recent" ]]; then
        emit_ok "G1 freshdesk_recent owner=voc_freshdesk_recent (single-writer)"
    else
        emit_fail "G1 freshdesk_recent owner" "expected voc_freshdesk_recent, got: ${OWNER}"
    fi
else
    emit_fail "G1 freshdesk_recent owner" "no psql invocation available (set DATA_QUALITY_PSQL_CMD or DATABASE_URL), skipping"
fi

echo ""
echo "── verify-m12 summary ──"
echo "  passed: ${OK}"
echo "  failed: ${FAIL}"
[ "${FAIL}" -eq 0 ] || exit 1
echo "[verify-m12] all verifications PASSED"
exit 0
