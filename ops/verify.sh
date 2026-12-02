#!/usr/bin/env bash
# ops/verify.sh — post-deploy smoke verification voc-control-tower
#
# Checks: healthz (liveness) · readyz (Postgres reachable) · /metrics (Prometheus)
# service logs (no ERROR/FATAL in last 50 lines) · queue depth sample.
#
# Usage:
#   bash ops/verify.sh
#
# Exit codes:
#   0 — all checks pass (green)
#   1 — one or more failed

set -euo pipefail

PASS=0
FAIL=0
RESULTS=()

ok() { PASS=$((PASS+1)); RESULTS+=("[PASS] $*"); }
fail() { FAIL=$((FAIL+1)); RESULTS+=("[FAIL] $*"); }

# ───────────────────────────────────────────────────────────────────────────
# Helper: curl timeout, return HTTP status
# ───────────────────────────────────────────────────────────────────────────
http_status() {
  curl -s -o /dev/null -w "%{http_code}" --max-time 5 "$1" 2>/dev/null || echo "000"
}

http_body() {
  curl -s --max-time 5 "$1" 2>/dev/null || echo ""
}

# ───────────────────────────────────────────────────────────────────────────
# Port list: all 20 services in compose (updated 2026-07-17 — +academy-api :8024)
# To update for Task #12 (service reduction): edit this array only
# ───────────────────────────────────────────────────────────────────────────
PORT_LIST=(8001 8002 8003 8004 8005 8006 8007 8008 8009 8010 8011 8012 8013 8014 8015 8016 8017 8018 8019 8024)

# ───────────────────────────────────────────────────────────────────────────
# 1. Liveness: /healthz → 200 on all 20 services
# ───────────────────────────────────────────────────────────────────────────
for port in "${PORT_LIST[@]}"; do
  url="http://localhost:${port}/healthz"
  status="$(http_status "${url}")"
  if [[ "${status}" == "200" ]]; then
    ok ":${port} /healthz → ${status}"
  else
    fail ":${port} /healthz → ${status} (expected 200)"
  fi
done

# ───────────────────────────────────────────────────────────────────────────
# 2. Readiness: /readyz → 200 (Postgres ok) on all 20 services
# ───────────────────────────────────────────────────────────────────────────
for port in "${PORT_LIST[@]}"; do
  url="http://localhost:${port}/readyz"
  status="$(http_status "${url}")"
  if [[ "${status}" == "200" ]]; then
    ok ":${port} /readyz → ${status}"
  else
    fail ":${port} /readyz → ${status} (expected 200)"
  fi
done

# ───────────────────────────────────────────────────────────────────────────
# 3. Metrics: /metrics → 200 + Prometheus format on all 20 services
# ───────────────────────────────────────────────────────────────────────────
for port in "${PORT_LIST[@]}"; do
  # auth-gate (:8005) has never exposed /metrics — it is the proxy gate, not a
  # prometheus-instrumented service (verified against pre-factory 0f42393,
  # 2026-07-02). Expecting it here kept verify.sh permanently red.
  if [[ "${port}" == "8005" ]]; then
    ok ":${port} /metrics — exempt (auth-gate, never instrumented)"
    continue
  fi
  url="http://localhost:${port}/metrics"
  status="$(http_status "${url}")"
  if [[ "${status}" == "200" ]]; then
    body="$(http_body "${url}")"
    if echo "${body}" | grep -q "# HELP"; then
      ok ":${port} /metrics → 200 Prometheus format"
    else
      fail ":${port} /metrics → 200 but body lacks '# HELP' — not Prometheus format"
    fi
  else
    fail ":${port} /metrics → ${status} (expected 200)"
  fi
done

# ───────────────────────────────────────────────────────────────────────────
# 4. Log scan: last 50 lines of service logs — no ERROR/FATAL
# ───────────────────────────────────────────────────────────────────────────
for container in voc-ct-freshdesk-webhook voc-ct-voc-orchestrator voc-ct-email-dispatch; do
  if ! docker inspect "${container}" &>/dev/null; then
    fail "${container} container not found"
    continue
  fi
  error_lines="$(docker logs --tail 50 "${container}" 2>&1 | grep -E "ERROR|FATAL" || true)"
  if [[ -z "${error_lines}" ]]; then
    ok "${container} logs (last 50) — no ERROR/FATAL"
  else
    fail "${container} logs (last 50) — found ERROR/FATAL:"$'\n'"${error_lines}"
  fi
done

# ─────────────────────────────────────────────────────────────────────────────
# 4b. Prometheus health check + target verification
# ─────────────────────────────────────────────────────────────────────────────
echo "[verify.sh] Checking Prometheus..."

max_retries=10
retry=0
while [ $retry -lt $max_retries ]; do
    if curl -fsS "http://localhost:9090/-/healthy" > /dev/null 2>&1; then
        ok "Prometheus healthy"
        break
    fi
    retry=$((retry + 1))
    echo "  Waiting for Prometheus... ($retry/$max_retries)"
    sleep 2
done

if [ $retry -eq $max_retries ]; then
    fail "Prometheus failed to start"
    docker logs voc-ct-prometheus 2>/dev/null || echo "  (Prometheus container not running)"
fi

echo "[verify.sh] Verifying Prometheus scrape targets..."
if python3 ops/verify_prometheus_targets.py; then
    ok "All required Prometheus scrape targets UP"
else
    fail "Required Prometheus scrape target DOWN, missing, or malformed"
fi

echo "[verify.sh] Checking Prometheus /metrics endpoint..."
prometheus_metrics="$(curl -fsS "http://localhost:9090/metrics" 2>/dev/null || true)"
if grep -q "prometheus_tsdb_symbol_table_size_bytes" <<< "${prometheus_metrics}"; then
    ok "Prometheus /metrics valid"
else
    fail "Prometheus /metrics malformed"
fi

# ─────────────────────────────────────────────────────────────────────────────
# 4c. TrainingAcademy API smoke (spec 068 / C28) — body + summary contract
#
# PORT_LIST already exercised :8024 /healthz /readyz /metrics (HTTP 200).
# This block proves the SERVED shape matches C10/C11 contracts:
#   /healthz body  → status=ok + service=academy-api  (fastapi_base, not "healthy")
#   /v1/TrainingAcademy/summary → 200 + OrgKPI keys (lld.md §1.1)
# Contract: current models.OrgKPI and frontend OrgKPI (spec 075 dashboard);
# spec 068 lld.md headcount_active predates the assigned-learner summary:
#   headcount_assigned · pct_completed · by_ladder
# Auth: human path = X-Auth-Email (floor org_viewer). Synthetic smoke
# address only — never log a real user email/PII here.
# ─────────────────────────────────────────────────────────────────────────────
echo "[verify.sh] TrainingAcademy API smoke (:8024)..."

ACADEMY_HEALTHZ_URL="http://localhost:8024/healthz"
ACADEMY_SUMMARY_URL="http://localhost:8024/v1/TrainingAcademy/summary"
ACADEMY_SMOKE_EMAIL="${ACADEMY_SMOKE_EMAIL:staff24@ops.example.org}"

academy_healthz_body="$(http_body "${ACADEMY_HEALTHZ_URL}")"
if echo "${academy_healthz_body}" | grep -q '"status"[[:space:]]*:[[:space:]]*"ok"' \
   && echo "${academy_healthz_body}" | grep -q '"service"[[:space:]]*:[[:space:]]*"academy-api"'; then
  ok "academy-api /healthz body → status=ok service=academy-api"
else
  fail "academy-api /healthz body mismatch (got: ${academy_healthz_body:0:200})"
fi

academy_summary_file="$(mktemp "${TMPDIR:-/tmp}/voc_ct_academy_summary.XXXXXX")"
if ! academy_summary_status="$(curl -sS -o "${academy_summary_file}" -w "%{http_code}" --max-time 10 \
  -H "X-Auth-Email: ${ACADEMY_SMOKE_EMAIL}" \
  "${ACADEMY_SUMMARY_URL}" 2>/dev/null)"; then
  academy_summary_status="000"
fi
if [[ "${academy_summary_status}" == "200" ]] \
   && grep -q '"headcount_assigned"' "${academy_summary_file}" \
   && grep -q '"pct_completed"' "${academy_summary_file}" \
   && grep -q '"by_ladder"' "${academy_summary_file}"; then
  ok "academy-api /v1/TrainingAcademy/summary → 200 OrgKPI shape"
else
  fail "academy-api /v1/TrainingAcademy/summary → ${academy_summary_status} (expected 200 + OrgKPI keys headcount_assigned/pct_completed/by_ladder)"
fi
rm -f "${academy_summary_file}"

# ─────────────────────────────────────────────────────────────────────────────
# 5. Queue depth sample (informational — never fails verify)
# ─────────────────────────────────────────────────────────────────────────────
echo ""
echo "[verify.sh] Queue depth sample (nps.callback_queue):"
docker exec voc-ct-db psql \
  -U voc_ct_admin \
  -d voc_control_tower \
  -c "SELECT status, COUNT(*) FROM nps.callback_queue GROUP BY status ORDER BY status;" \
  2>/dev/null \
  || echo " (queue table not yet available — skipped)"
echo ""

# ───────────────────────────────────────────────────────────────────────────
# Summary
# ───────────────────────────────────────────────────────────────────────────
echo "[verify.sh] Results:"
for r in "${RESULTS[@]}"; do
  echo " ${r}"
done
echo ""
echo "[verify.sh] PASS: ${PASS} FAIL: ${FAIL}"

if [[ ${FAIL} -gt 0 ]]; then
  exit 1
else
  exit 0
fi
