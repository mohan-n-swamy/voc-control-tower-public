#!/usr/bin/env bash
# ops/lint-nps-response-live.sh — G-guard: service/worker READS of nps.response
# must go through nps.response_live (soft-delete-filtered view, mig 168).
#
# Why (2026-07-21 adversarial-verify): 0 of ~30 read sites ever filtered
# source_deleted_at, so soft-deleted surveys were counted in every painful/NPS
# metric while the Snowflake canonical excludes DELETED_AT. The view is the
# single substrate fix; this lint stops new base-table reads from creeping in.
#
# Allowlist (reads the BASE table deliberately):
#   - src/workers/nps_response_sync.py — the single writer (UPSERT target)
#   - ops/data-quality-check.sh — table-health invariants (row count,
#     synced_at freshness, NPS scale) that must see deleted rows too
#   - db/migrations/ — DDL
#   - tests/ — fixtures may build/see the base table
#
# Exit 1 on any FROM/JOIN nps.response outside the allowlist.
set -euo pipefail
cd "$(dirname "$0")/.."

violations=$(grep -rnE "(FROM|JOIN) nps\.response\b" src/ \
    --include="*.py" \
    | grep -v "src/workers/nps_response_sync.py" || true)

if [[ -n "$violations" ]]; then
    echo "[lint-nps-response-live] FAIL — base-table nps.response reads outside allowlist:"
    echo "$violations"
    echo "Use nps.response_live (mig 168) — or extend the allowlist in this script with justification."
    exit 1
fi
echo "[lint-nps-response-live] OK — all src/ reads use nps.response_live"
