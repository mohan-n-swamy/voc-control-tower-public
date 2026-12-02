#!/usr/bin/env bash
# ops/lint-sf-timestamp-window.sh — G-guard: no inclusive `BETWEEN lo AND hi`
# (or `<= hi`) window on Snowflake TIMESTAMP columns completion_date /
# completed_timestamp.
#
# Why (2026-07-21 WBR↔360 recon): these columns are TIMESTAMP_NTZ, so
# `BETWEEN lo AND hi` truncates hi to midnight and drops the ENTIRE hi-day of
# orders — VPP denominator low, rates inflated ~15-19% on past-day windows.
# PR #73 fixed the pattern across scripts/build_wbr_*.py but its sweep missed
# src/lib/wbr_queries.py (the canonical lib every surface imports). This lint
# is the sweep, made durable, over BOTH src/ and scripts/.
#
# Correct pattern: completion_date >= '{lo}' AND completion_date <
# DATEADD(day, 1, '{hi}'::TIMESTAMP)   (half-open on hi+1day).
#
# Exit 1 on any inclusive-upper-bound window on these columns.
set -euo pipefail
cd "$(dirname "$0")/.."

violations=$(grep -rnE "(completion_date|completed_timestamp)[[:space:]]+(BETWEEN|<=)" \
    src/ scripts/ --include="*.py" || true)

if [[ -n "$violations" ]]; then
    echo "[lint-sf-timestamp-window] FAIL — inclusive hi-bound on TIMESTAMP window (drops the hi-day):"
    echo "$violations"
    echo "Use half-open: col >= '{lo}' AND col < DATEADD(day, 1, '{hi}'::TIMESTAMP)"
    exit 1
fi
echo "[lint-sf-timestamp-window] OK — all completion_date/completed_timestamp windows half-open"
