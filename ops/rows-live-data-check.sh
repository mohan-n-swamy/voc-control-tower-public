#!/bin/sh
# ops/rows-live-data-check.sh — fails the DQ run when V2-RAW's numbers stop being checkable
# (spec 217 V2-RAW C7 §2 guard script). Three checks, each prints OK or the offending row.
#
#   1. /v1/rows reachable and total_rows == count(*) on the fact table for the same
#      WHERE (same builder, live check — R4 one-family).
#   2. a test-excluded entity with a completed order in the window → FAIL (R42, read side).
#   3. a 3040 Suspended partition older than 24h → FAIL (stale suspension, never silent).
#
# Env: ROWS_API (default http://localhost:8006) · INTERNAL_KEY (X-Internal-Key) ·
#      DATABASE_URL (psql). A timeout or missing tool prints UNRUN and exits 2 — a
#      timeout and a clean result must never look alike.
#
# Excluded from the DQ sweep's self-count (commit e477db24's rule).
set -u

ROWS_API="${ROWS_API:-http://localhost:8006}"
PERIOD_START="${PERIOD_START:-$(date -u +%Y-%m-01)}"
fail=0

command -v psql >/dev/null 2>&1 || { echo "UNRUN: psql not on PATH"; exit 2; }
command -v curl >/dev/null 2>&1 || { echo "UNRUN: curl not on PATH"; exit 2; }
[ -n "${DATABASE_URL:-}" ] || { echo "UNRUN: DATABASE_URL unset"; exit 2; }

q() { psql "$DATABASE_URL" -At -v ON_ERROR_STOP=1 -c "$1" 2>&1; }

# ── 1. payload == table ────────────────────────────────────────────────────────────
url="$ROWS_API/v1/rows?metric_id=orders-completed&side=denominator&period_type=month&period_start=$PERIOD_START&scope=national&page_size=1"
body=$(curl -s -m 20 -H "X-Internal-Key: ${INTERNAL_KEY:-}" "$url") || { echo "UNRUN: /v1/rows did not answer within 20s"; exit 2; }
api_total=$(printf '%s' "$body" | python3 -c 'import json,sys; print(json.load(sys.stdin)["total_rows"])' 2>/dev/null)
if [ -z "$api_total" ]; then
  echo "FAIL 1: /v1/rows returned no total_rows — $(printf '%s' "$body" | head -c 200)"
  fail=1
else
  db_total=$(q "SELECT count(*) FROM specialist_wbr.order_fact f WHERE f.e_date >= DATE '$PERIOD_START' AND f.e_date < (DATE '$PERIOD_START' + INTERVAL '1 month') AND f.state_code <> 3070 AND f.state_code <> 3060 AND f.task_status = 3")
  if [ "$api_total" = "$db_total" ]; then
    echo "OK 1: total_rows=$api_total == count(*)=$db_total"
  else
    echo "FAIL 1: total_rows=$api_total != count(*)=$db_total for $PERIOD_START"
    fail=1
  fi
fi

# ── 2. no test entity carries a completed order in the window ─────────────────────
bad=$(q "SELECT f.request_id || ' specialist ' || f.specialist_id FROM specialist_wbr.order_fact f WHERE f.is_test AND f.task_status = 3 AND f.e_date >= DATE '$PERIOD_START' LIMIT 5")
if [ -z "$bad" ]; then
  echo "OK 2: no test-entity completed orders in window"
else
  echo "FAIL 2: test-entity rows present:"; echo "$bad"
  fail=1
fi

# ── 3. no 3040 partition older than 24h ───────────────────────────────────────────
stale=$(q "SELECT DISTINCT f.partition_month FROM specialist_wbr.order_fact f WHERE f.state_code = 3040 AND f.built_at < now() - INTERVAL '24 hours' LIMIT 5")
if [ -z "$stale" ]; then
  echo "OK 3: no stale 3040 partition"
else
  echo "FAIL 3: 3040 Suspended partitions older than 24h:"; echo "$stale"
  fail=1
fi

exit "$fail"
