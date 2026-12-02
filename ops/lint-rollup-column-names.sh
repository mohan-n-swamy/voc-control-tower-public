#!/usr/bin/env bash
# ops/lint-rollup-column-names.sh
#
# G-guard for the 2026-05-17 dashboard-zero bug.
#
# Bug: voc_metrics.daily_rollup PK column is `rollup_date` (writer worker
# uses it correctly). Five reader queries across routes_mbr.py +
# routes_dpmo.py used phantom column `bucket_date`. Each silently caught
# by try/except → dashboard "orders in month" = 0, DPMO ratios = NULL.
#
# Why this lint exists: the typo leaked from the worker's Snowflake-side
# alias `bucket_date_ist` into reader queries by copy-paste. The
# read-side has its own try/except → the failure was invisible to ops
# and to the dashboard caller. Honor-system DNA.
#
# Fails the build if `bucket_date` appears in src/services/ Python files.
# Worker code (src/workers/voc_metrics_orders_count_sync.py) is allowed
# to use `bucket_date_ist` because that's the Snowflake-side query alias
# (intentional, named distinct from the Postgres column).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

HITS=$(grep -rnE 'bucket_date\b' "${REPO_ROOT}/src/services/" --include="*.py" 2>/dev/null || true)

if [[ -n "${HITS}" ]]; then
    echo "[lint-rollup-column-names] ERROR — phantom column 'bucket_date' found in src/services/."
    echo ""
    echo "  voc_metrics.daily_rollup uses 'rollup_date' as the PK column."
    echo "  Reader queries must use 'rollup_date', not 'bucket_date'."
    echo "  Worker-side Snowflake alias 'bucket_date_ist' is allowed in src/workers/ only."
    echo ""
    echo "  Offending lines:"
    echo "${HITS}" | sed 's/^/    /'
    exit 1
fi

echo "[lint-rollup-column-names] ok — no phantom bucket_date references in src/services/."
exit 0
