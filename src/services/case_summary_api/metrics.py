"""
case-summary-api Prometheus metrics.

G-guards (per docs/plans/case-summary-synthesis.md §G-guards):
  G2: voc_case_summary_cost_usd_total — alert if > $5/day
  G3: voc_case_summary_edit_rate — alert if > 40%/week
  G4: voc_case_summary_synthesize_seconds — P95 latency histogram
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

# Counters
SYNTHESIZE_TOTAL = Counter(
    "voc_case_summary_synthesize_total",
    "Total synthesize calls (POST /v1/case-summary/{id}/synthesize)",
    ["status"],  # ok / error / fallback
)

EDIT_TOTAL = Counter(
    "voc_case_summary_edit_total",
    "Total associate edits (PATCH /v1/case-summary/{id})",
)

GET_TOTAL = Counter(
    "voc_case_summary_get_total",
    "Total reads (GET /v1/case-summary/{id})",
    ["cache_status"],  # hit / miss
)

# G2: rolling cost (Counter — Prometheus computes rate)
COST_USD_TOTAL = Counter(
    "voc_case_summary_cost_usd_total",
    "Cumulative LLM cost in USD across all synthesize calls",
)

# Token usage (for cost trend analysis independent of pricing changes)
TOKENS_IN_TOTAL = Counter(
    "voc_case_summary_tokens_in_total",
    "Total input tokens billed across all synthesize calls",
    ["token_type"],  # base / cache_read / cache_write
)
TOKENS_OUT_TOTAL = Counter(
    "voc_case_summary_tokens_out_total",
    "Total output tokens (incl. extended-thinking) across all synthesize calls",
)

# G4: latency histogram (synchronous synthesize end-to-end)
SYNTHESIZE_LATENCY = Histogram(
    "voc_case_summary_synthesize_seconds",
    "End-to-end latency for /synthesize endpoint (gather + LLM + INSERT)",
    buckets=(0.5, 1.0, 2.0, 4.0, 6.0, 8.0, 12.0, 20.0, 30.0),
)

# Current state — gauges
CURRENT_VERSION_HIGH_WATERMARK = Gauge(
    "voc_case_summary_max_version_per_case",
    "Highest version number in workbench.case_summary (max across all cases)",
)

# M16 bridge — POST /v1/case-summary/voc-case/{voc_case_id}/synthesize.
# Separate counter so the M16-bridge synthesize path is inspectable
# independently of the legacy nps-queue-keyed path. Persistence in this
# endpoint is OPTIONAL: it returns the synthesis but does NOT persist
# (the bridge worker handles persistence via voc-complaints-api PATCH).
VOC_CASE_SYNTHESIZE_TOTAL = Counter(
    "case_summary_api_voc_case_synthesize_total",
    "POST /v1/case-summary/voc-case/{voc_case_id}/synthesize calls by status",
    ["status"],  # ok / 404 / 502
)
