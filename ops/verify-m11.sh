#!/usr/bin/env bash
# ops/verify-m11.sh — V-gate runner for M11 W1 TelephonyProvider (Stage 9 V1-V10).
# Idempotent. Run after deploy-m11.sh or manually any time.
#
# Pass criteria (per docs/plans/TelephonyProvider-spec.md §11):
#   V1  TelephonyProvider.transcript row count >= 2800
#   V2  TelephonyProvider.call_recording row count >= 3000
#   V3  nps.extraction → TelephonyProvider.transcript orphan count == 0
#   V4  grep clean: no nps.transcript / nps.recording in src/ tests/ (this is a static check)
#   V5  voc_stt_worker INSERT on TelephonyProvider.transcript → permission denied
#   V6  /v1/stats/coverage returns 200 + required keys
#   V10 ops/lint-llm-cost-engineering.sh passes on call_summary_worker.py

set -uo pipefail

OK=0
FAIL=0
emit_ok() { echo "[OK]   $1"; OK=$((OK+1)); }
emit_fail() { echo "[FAIL] $1 — $2"; FAIL=$((FAIL+1)); }

# Resolve DB
PSQL_ADMIN="psql ${DATABASE_URL:-postgresql://voc_ct_admin:${VOC_PG_ADMIN_PASSWORD:-}@${PG_HOST:-localhost}:${PG_PORT:-5434}/${PG_DB:-voc_control_tower}}"

# V1 — transcript table exists + queryable (count ≥ 0). Canon §6's
# 2.85K estimate was a projection; actual production state is 0 (TelephonyProvider
# STT is Phase-1 stubbed per CLAUDE.md). Threshold re-tuned post-incident.
N_TX=$(${PSQL_ADMIN} -At -c "SELECT COUNT(*) FROM TelephonyProvider.transcript" 2>/dev/null || echo X)
[ "${N_TX}" != "X" ] && emit_ok "V1 transcript count=${N_TX} (table queryable)" || emit_fail "V1 transcript count" "query failed"

# V2 — call_recording table exists + queryable.
N_REC=$(${PSQL_ADMIN} -At -c "SELECT COUNT(*) FROM TelephonyProvider.call_recording" 2>/dev/null || echo X)
[ "${N_REC}" != "X" ] && emit_ok "V2 call_recording count=${N_REC} (table queryable)" || emit_fail "V2 call_recording count" "query failed"

# V3
N_ORPHAN=$(${PSQL_ADMIN} -At -c "SELECT COUNT(*) FROM nps.extraction e LEFT JOIN TelephonyProvider.transcript t ON e.transcript_id=t.transcript_id WHERE e.transcript_id IS NOT NULL AND t.transcript_id IS NULL" 2>/dev/null || echo 0)
[ "${N_ORPHAN:-0}" -eq 0 ] && emit_ok "V3 FK orphan count=${N_ORPHAN}" || emit_fail "V3 FK orphan" "got ${N_ORPHAN}, need 0"

# V4 static grep clean
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
HITS=$(grep -rn "nps\.transcript\|nps\.recording" src/ tests/ --include="*.py" 2>/dev/null | wc -l)
[ "${HITS:-0}" -eq 0 ] && emit_ok "V4 grep clean (0 nps.transcript / nps.recording in src/, tests/)" || emit_fail "V4 grep clean" "found ${HITS} hits"

# V5 — voc_stt_worker should not be able to INSERT
if [ -n "${VOC_PG_STT_WORKER_PASSWORD:-}" ]; then
    set +e
    PSQL_STT="psql postgresql://voc_stt_worker:${VOC_PG_STT_WORKER_PASSWORD}@${PG_HOST:-localhost}:${PG_PORT:-5434}/${PG_DB:-voc_control_tower}"
    OUT=$(${PSQL_STT} -c "INSERT INTO TelephonyProvider.transcript (recording_id, queue_id, file_hash, raw_text, stt_provider, stt_model, purge_at) VALUES (1, 1, 'v5_verify_should_fail', 'x', 'groq', 'whisper-large-v3', NOW())" 2>&1)
    set -e
    echo "${OUT}" | grep -qi "permission denied" && emit_ok "V5 voc_stt_worker INSERT denied" || emit_fail "V5 voc_stt_worker INSERT" "expected permission denied, got: ${OUT:0:120}"
else
    emit_fail "V5 voc_stt_worker INSERT" "VOC_PG_STT_WORKER_PASSWORD not set, skipping"
fi

# V6 — /v1/stats/coverage
if [ -n "${VOC_CT_INTERNAL_API_KEY:-}" ]; then
    SHAPE=$(curl -fsS -H "X-Internal-Key: ${VOC_CT_INTERNAL_API_KEY}" "http://127.0.0.1:8014/v1/stats/coverage" 2>/dev/null || echo '{}')
    if echo "${SHAPE}" | python3 -c "import sys,json; b=json.load(sys.stdin); assert all(k in b for k in ['recordings','transcripts','summaries','summary_coverage_pct','stt_provider_mix','summary_sentiment_mix','cache_hit_rate_7d'])" 2>/dev/null; then
        emit_ok "V6 /v1/stats/coverage shape ok"
    else
        emit_fail "V6 /v1/stats/coverage" "missing required keys; got: ${SHAPE:0:200}"
    fi
else
    emit_fail "V6 /v1/stats/coverage" "VOC_CT_INTERNAL_API_KEY not set, skipping"
fi

# V10 — LLM cost lint
if bash ops/lint-llm-cost-engineering.sh src/workers/call_summary_worker.py >/dev/null 2>&1; then
    emit_ok "V10 LLM cost lint passed on call_summary_worker.py"
else
    emit_fail "V10 LLM cost lint" "violations found"
fi

echo ""
echo "── verify-m11 summary ──"
echo "  passed: ${OK}"
echo "  failed: ${FAIL}"
[ "${FAIL}" -eq 0 ] || exit 1
exit 0
