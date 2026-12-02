"""S9 WBR grid endpoint — fan-out for all 16 WBR metric cards.

Route:
  GET /v1/metrics/wbr-grid?weeks=6&months=12

Returns an array of WBRMetric objects matching the frontend WBRMetric interface.
Each row contains trailing `weeks` and `months` value arrays.

Live from Postgres:
  - NPS avg    (nps.response.nps, grouped by IST week/month)
  - DPMO       (voc_complaints.case defects / voc_metrics.daily_rollup orders × 1M)
  - Orders     (voc_metrics.daily_rollup metric_key='orders_count')
  - VPP /1K    (nps.response.is_painful / orders × 1000)
  - Defects    (voc_complaints.case count, DPMO-exclude applied)
  - Category DPMO × 7 functions (Booking/SampleColl/Lab/Logistic/CRM/Medical/Technical)
  - TAT P50    (request_journey — reuses _tat_weekly helper)

NULL / fixture for:
  - Google Ratings (no local table), Negative Ratings, Social Media mentions
  → frontend falls back to fixture for those 3 cards

IST canonical bucketing: all AT TIME ZONE 'Asia/Kolkata' per Track-1 tenet.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from prometheus_client import Counter, Histogram
from pydantic import BaseModel, ConfigDict, Field

from src.services.voc_complaints_api.deps import (
    pg_conn,
    require_internal_key,
)
from src.services.voc_complaints_api.schemas_s9 import DPMO_EXCLUDE, DPMO_OPPORTUNITIES

router = APIRouter(prefix="/v1/metrics", tags=["s9_wbr_grid"])
logger = logging.getLogger("voc-complaints-api.s9.wbr_grid")

REQ_COUNTER = Counter(
    "voc_complaints_api_wbr_grid_requests_total",
    "wbr-grid request count",
    ["status"],
)
REQ_LATENCY = Histogram(
    "voc_complaints_api_wbr_grid_latency_seconds",
    "wbr-grid latency",
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)


# --------------------------------------------------------------------------- #
# Response models                                                               #
# --------------------------------------------------------------------------- #


class WBRMetricRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    owner: str
    target: str
    rag_dir: str  # "high" | "low"
    green: float
    amber: float
    weeks: list[float | None] = Field(default_factory=list)
    months: list[float | None] = Field(default_factory=list)
    live: bool = True  # False = fixture placeholder


class WBRGridResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metrics: list[WBRMetricRow]
    weeks_count: int
    months_count: int
    meta: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


def _ist_today() -> date:
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()


def _trailing_week_starts(n: int) -> list[date]:
    """ISO-Monday-anchored IST week starts, oldest first, newest last."""
    today = _ist_today()
    monday_this = today - timedelta(days=today.weekday())
    return [monday_this - timedelta(weeks=(n - 1 - i)) for i in range(n)]


def _trailing_month_starts(n: int) -> list[date]:
    """First day of each of the trailing n IST months, oldest first."""
    today = _ist_today()
    months = []
    for i in range(n - 1, -1, -1):
        today.year - ((today.month - 1 - i) // 12 + 1 if (today.month - 1 - i) < 0 else 0)
        ((today.month - 1 - i) % 12) + 1
        if (today.month - 1 - i) < 0:
            today.year + (today.month - 1 - i) // 12
        # Simpler: compute offset
        m = today.month - i
        y = today.year
        while m <= 0:
            m += 12
            y -= 1
        months.append(date(y, m, 1))
    return months


def _to_week_array(rows: list[tuple], week_starts: list[date], val_idx: int = 1) -> list[float | None]:
    """Map (week_start_date, value, ...) rows into a fixed-length array keyed by week_starts."""
    lookup = {r[0]: float(r[val_idx]) if r[val_idx] is not None else None for r in rows}
    return [lookup.get(ws) for ws in week_starts]


def _to_month_array(rows: list[tuple], month_starts: list[date], val_idx: int = 1) -> list[float | None]:
    """Map (month_start_date, value, ...) rows into a fixed-length array."""
    lookup = {r[0]: float(r[val_idx]) if r[val_idx] is not None else None for r in rows}
    return [lookup.get(ms) for ms in month_starts]


def _fill(arr: list[float | None], default: float = 0.0) -> list[float]:
    return [v if v is not None else default for v in arr]


# --------------------------------------------------------------------------- #
# SQL queries — all use IST bucketing                                           #
# --------------------------------------------------------------------------- #

_NPS_WEEK_SQL = """
    SELECT
        date_trunc('week',
            (completed_at AT TIME ZONE 'Asia/Kolkata'))::date AS week_start,
        AVG(nps)::numeric(5,2)                               AS avg_nps
    FROM nps.response_live
    WHERE completed_at IS NOT NULL
      AND completed_at >= %s AT TIME ZONE 'Asia/Kolkata'
    GROUP BY 1
    ORDER BY 1
"""

_NPS_MONTH_SQL = """
    SELECT
        date_trunc('month',
            (completed_at AT TIME ZONE 'Asia/Kolkata'))::date AS month_start,
        AVG(nps)::numeric(5,2)                                AS avg_nps
    FROM nps.response_live
    WHERE completed_at IS NOT NULL
      AND completed_at >= %s AT TIME ZONE 'Asia/Kolkata'
    GROUP BY 1
    ORDER BY 1
"""

# VPP painful: bucket by source_created_at (survey CREATED_AT); no nps gate
# (autosaved prick answers are real pain data — canonical WBR doctrine).
_VPP_WEEK_SQL = """
    SELECT
        date_trunc('week',
            (source_created_at AT TIME ZONE 'Asia/Kolkata'))::date AS week_start,
        COUNT(CASE WHEN is_painful THEN 1 END)::float          AS painful_count,
        COUNT(*)::float                                         AS total_responses
    FROM nps.response_live
    WHERE source_created_at IS NOT NULL
      AND source_created_at >= %s AT TIME ZONE 'Asia/Kolkata'
    GROUP BY 1
    ORDER BY 1
"""

_VPP_MONTH_SQL = """
    SELECT
        date_trunc('month',
            (source_created_at AT TIME ZONE 'Asia/Kolkata'))::date AS month_start,
        COUNT(CASE WHEN is_painful THEN 1 END)::float          AS painful_count,
        COUNT(*)::float                                         AS total_responses
    FROM nps.response_live
    WHERE source_created_at IS NOT NULL
      AND source_created_at >= %s AT TIME ZONE 'Asia/Kolkata'
    GROUP BY 1
    ORDER BY 1
"""

_ORDERS_WEEK_SQL = """
    SELECT
        date_trunc('week', rollup_date)::date AS week_start,
        SUM(metric_value)::float              AS orders
    FROM voc_metrics.daily_rollup
    WHERE metric_key = 'orders_count'
      AND dimension  = 'overall'
      AND rollup_date >= %s
    GROUP BY 1
    ORDER BY 1
"""

_ORDERS_MONTH_SQL = """
    SELECT
        date_trunc('month', rollup_date)::date AS month_start,
        SUM(metric_value)::float               AS orders
    FROM voc_metrics.daily_rollup
    WHERE metric_key = 'orders_count'
      AND dimension  = 'overall'
      AND rollup_date >= %s
    GROUP BY 1
    ORDER BY 1
"""

_DEFECTS_WEEK_SQL = """
    SELECT
        date_trunc('week',
            (received_at AT TIME ZONE 'Asia/Kolkata')::timestamp)::date AS week_start,
        COUNT(*)::float                                                   AS defects
    FROM voc_complaints.case
    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date >= %s
      AND (voc_category IS NULL OR voc_category != ALL(%s::text[]))
    GROUP BY 1
    ORDER BY 1
"""

_DEFECTS_MONTH_SQL = """
    SELECT
        date_trunc('month',
            (received_at AT TIME ZONE 'Asia/Kolkata')::timestamp)::date AS month_start,
        COUNT(*)::float                                                   AS defects
    FROM voc_complaints.case
    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date >= %s
      AND (voc_category IS NULL OR voc_category != ALL(%s::text[]))
    GROUP BY 1
    ORDER BY 1
"""

# Category DPMO — per voc_category per week (only categorized cases)
_CAT_DEFECTS_WEEK_SQL = """
    SELECT
        date_trunc('week',
            (received_at AT TIME ZONE 'Asia/Kolkata')::timestamp)::date AS week_start,
        voc_category,
        COUNT(*)::float AS defects
    FROM voc_complaints.case
    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date >= %s
      AND voc_category IS NOT NULL
      AND voc_category != ALL(%s::text[])
    GROUP BY 1, 2
    ORDER BY 1, 2
"""

_CAT_DEFECTS_MONTH_SQL = """
    SELECT
        date_trunc('month',
            (received_at AT TIME ZONE 'Asia/Kolkata')::timestamp)::date AS month_start,
        voc_category,
        COUNT(*)::float AS defects
    FROM voc_complaints.case
    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date >= %s
      AND voc_category IS NOT NULL
      AND voc_category != ALL(%s::text[])
    GROUP BY 1, 2
    ORDER BY 1, 2
"""

_TAT_WEEK_SQL = """
    SELECT
        date_trunc('week',
            (closed_at AT TIME ZONE 'Asia/Kolkata'))::date         AS week_start,
        percentile_cont(0.5) WITHIN GROUP
            (ORDER BY EXTRACT(EPOCH FROM (closed_at - received_at))/3600)  AS p50_hours
    FROM voc_complaints.case
    WHERE pipeline_status = 'closed'
      AND closed_at IS NOT NULL
      AND received_at IS NOT NULL
      AND (closed_at AT TIME ZONE 'Asia/Kolkata')::date >= %s
    GROUP BY 1
    ORDER BY 1
"""

# --------------------------------------------------------------------------- #
# Social — Konnect-ingested via M14 (social.post). Three WBR rows:
#   - Google Ratings  > 3  → % of Google Business Reviews with star_rating > 3
#   - Negative ratings ≤ 3 → count of Google Business Reviews with star_rating ≤ 3
#   - Social mentions      → count of brand mentions on LinkedIn + Twitter
#                             (excludes store reviews — Google / Mobile / iOS)
# IST canonical bucketing per feedback_ist_timezone_canonical_bucketing.
# --------------------------------------------------------------------------- #

_GOOGLE_RATE_WEEK_SQL = """
    SELECT
        date_trunc('week',
            (publish_date AT TIME ZONE 'Asia/Kolkata'))::date AS week_start,
        COUNT(*) FILTER (WHERE star_rating  > 3)::float        AS gt3_count,
        COUNT(*) FILTER (WHERE star_rating <= 3
                          AND star_rating  > 0)::float          AS lte3_count,
        COUNT(*) FILTER (WHERE star_rating  > 0)::float         AS rated_total
    FROM social.post
    WHERE media_type   = 'Google Business Reviews'
      AND publish_date >= %s AT TIME ZONE 'Asia/Kolkata'
    GROUP BY 1
    ORDER BY 1
"""

_GOOGLE_RATE_MONTH_SQL = """
    SELECT
        date_trunc('month',
            (publish_date AT TIME ZONE 'Asia/Kolkata'))::date AS month_start,
        COUNT(*) FILTER (WHERE star_rating  > 3)::float        AS gt3_count,
        COUNT(*) FILTER (WHERE star_rating <= 3
                          AND star_rating  > 0)::float          AS lte3_count,
        COUNT(*) FILTER (WHERE star_rating  > 0)::float         AS rated_total
    FROM social.post
    WHERE media_type   = 'Google Business Reviews'
      AND publish_date >= %s AT TIME ZONE 'Asia/Kolkata'
    GROUP BY 1
    ORDER BY 1
"""

# Social media mentions — LinkedIn + Twitter scope. Excludes store reviews.
_SOCIAL_MENTIONS_MEDIA = (
    "LinkedIn Mentions",
    "LinkedIn Comments",
    "Twitter Mentions",
    "Twitter DMs",
)

_SOCIAL_MENTIONS_WEEK_SQL = """
    SELECT
        date_trunc('week',
            (publish_date AT TIME ZONE 'Asia/Kolkata'))::date AS week_start,
        COUNT(*)::float                                        AS mentions
    FROM social.post
    WHERE media_type   = ANY(%s::text[])
      AND publish_date >= %s AT TIME ZONE 'Asia/Kolkata'
    GROUP BY 1
    ORDER BY 1
"""

_SOCIAL_MENTIONS_MONTH_SQL = """
    SELECT
        date_trunc('month',
            (publish_date AT TIME ZONE 'Asia/Kolkata'))::date AS month_start,
        COUNT(*)::float                                        AS mentions
    FROM social.post
    WHERE media_type   = ANY(%s::text[])
      AND publish_date >= %s AT TIME ZONE 'Asia/Kolkata'
    GROUP BY 1
    ORDER BY 1
"""

_TAT_MONTH_SQL = """
    SELECT
        date_trunc('month',
            (closed_at AT TIME ZONE 'Asia/Kolkata'))::date         AS month_start,
        percentile_cont(0.5) WITHIN GROUP
            (ORDER BY EXTRACT(EPOCH FROM (closed_at - received_at))/3600)  AS p50_hours
    FROM voc_complaints.case
    WHERE pipeline_status = 'closed'
      AND closed_at IS NOT NULL
      AND received_at IS NOT NULL
      AND (closed_at AT TIME ZONE 'Asia/Kolkata')::date >= %s
    GROUP BY 1
    ORDER BY 1
"""


# --------------------------------------------------------------------------- #
# Endpoint                                                                      #
# --------------------------------------------------------------------------- #

# Map voc_category values → WBR function names
_CAT_MAP = {
    "Sample Collection": ("Sample Collection DPMO", "S. Coll.", "<28", 28, 32),
    "Lab Excellence": ("Lab DPMO", "Lab", "<12", 12, 16),
    "Logistics": ("Logistic DPMO", "Log.", "<6", 6, 9),
    "Customer Support": ("CRM DPMO", "CS", "<9", 9, 12),
    "Behavioural": ("Booking DPMO", "Booking", "<8", 8, 10),
    "Medical": ("Medical DPMO", "Medical", "<5", 5, 7),
    "Technical": ("Technical DPMO", "Tech", "<3", 3, 4.5),
}

_PLACEHOLDER = WBRMetricRow(
    name="—",
    owner="—",
    target="—",
    rag_dir="low",
    green=0,
    amber=0,
    weeks=[],
    months=[],
    live=False,
)


# pii-mask: not-applicable — aggregate WBR metric cards only, no customer data
@router.get(
    "/wbr-grid",
    response_model=WBRGridResponse,
    summary="WBR 16-card metric grid — live data from nps.response + voc_complaints + voc_metrics",
    dependencies=[Depends(require_internal_key)],
)
def get_wbr_grid(
    weeks: int = Query(6, ge=1, le=26, description="trailing weeks"),
    months: int = Query(12, ge=1, le=24, description="trailing months"),
) -> WBRGridResponse:
    """Fan-out returning all wirable WBR metric card rows.

    13 of 16 cards are live; 3 (Google Ratings, Negative Ratings, Social Media)
    are returned as live=False placeholders — frontend keeps fixture for those.
    """
    t0 = time.monotonic()
    try:
        today = _ist_today()
        week_starts = _trailing_week_starts(weeks)
        month_starts = _trailing_month_starts(months)
        week_since = week_starts[0]
        month_since = month_starts[0]

        # --- All queries in one connection ---
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # NPS
                cur.execute(_NPS_WEEK_SQL, (week_since,))
                nps_w = cur.fetchall()
                cur.execute(_NPS_MONTH_SQL, (month_since,))
                nps_m = cur.fetchall()

                # VPP
                cur.execute(_VPP_WEEK_SQL, (week_since,))
                vpp_w = cur.fetchall()
                cur.execute(_VPP_MONTH_SQL, (month_since,))
                vpp_m = cur.fetchall()

                # Orders
                cur.execute(_ORDERS_WEEK_SQL, (week_since,))
                ord_w = cur.fetchall()
                cur.execute(_ORDERS_MONTH_SQL, (month_since,))
                ord_m = cur.fetchall()

                # Defects
                exclude = list(DPMO_EXCLUDE)
                cur.execute(_DEFECTS_WEEK_SQL, (week_since, exclude))
                def_w = cur.fetchall()
                cur.execute(_DEFECTS_MONTH_SQL, (month_since, exclude))
                def_m = cur.fetchall()

                # Category DPMO
                cur.execute(_CAT_DEFECTS_WEEK_SQL, (week_since, exclude))
                cat_def_w = cur.fetchall()
                cur.execute(_CAT_DEFECTS_MONTH_SQL, (month_since, exclude))
                cat_def_m = cur.fetchall()

                # TAT
                cur.execute(_TAT_WEEK_SQL, (week_since,))
                tat_w = cur.fetchall()
                cur.execute(_TAT_MONTH_SQL, (month_since,))
                tat_m = cur.fetchall()

                # Social — Google ratings + brand mentions (M14 social.post)
                try:
                    cur.execute(_GOOGLE_RATE_WEEK_SQL, (week_since,))
                    goog_w = cur.fetchall()
                    cur.execute(_GOOGLE_RATE_MONTH_SQL, (month_since,))
                    goog_m = cur.fetchall()
                    cur.execute(_SOCIAL_MENTIONS_WEEK_SQL, (list(_SOCIAL_MENTIONS_MEDIA), week_since))
                    soc_w = cur.fetchall()
                    cur.execute(_SOCIAL_MENTIONS_MONTH_SQL, (list(_SOCIAL_MENTIONS_MEDIA), month_since))
                    soc_m = cur.fetchall()
                    social_has_data = True
                except Exception as soc_exc:
                    # M14 schema absent / role grant missing — degrade gracefully
                    # so the rest of the WBR grid still renders.
                    logger.warning("social_query_skipped: %s", soc_exc)
                    goog_w = goog_m = soc_w = soc_m = []
                    social_has_data = False

        # --- Build lookup maps ---
        nps_weeks = _to_week_array(nps_w, week_starts)
        nps_months = _to_month_array(nps_m, month_starts)

        ord_w_map = {r[0]: float(r[1]) for r in ord_w if r[1]}
        ord_m_map = {r[0]: float(r[1]) for r in ord_m if r[1]}
        orders_weeks = [ord_w_map.get(ws) for ws in week_starts]
        orders_months = [ord_m_map.get(ms) for ms in month_starts]

        def_w_map = {r[0]: float(r[1]) for r in def_w}
        def_m_map = {r[0]: float(r[1]) for r in def_m}
        defects_weeks = [def_w_map.get(ws, 0.0) for ws in week_starts]
        defects_months = [def_m_map.get(ms, 0.0) for ms in month_starts]

        # DPMO = (defects × 1,000,000) / (orders × DPMO_OPPORTUNITIES)
        # DPMO_OPPORTUNITIES = 86 (imported from schemas_s9, canonical per
        # voc-dashboard/config.py:137 and routes_mbr.py / routes_dpmo.py).
        # Bug fix 2026-05-17: prior code divided by orders only, inflating
        # every DPMO 86×.
        def dpmo(def_arr, ord_arr):
            return [
                round((d / (o * DPMO_OPPORTUNITIES)) * 1_000_000, 1) if o and o > 0 else None
                for d, o in zip(def_arr, ord_arr, strict=False)
            ]

        dpmo_weeks = dpmo(defects_weeks, orders_weeks)
        dpmo_months = dpmo(defects_months, orders_months)

        def vpp_rate(vpp_rows, ord_map, time_starts):
            lookup = {r[0]: (float(r[1] or 0), float(r[2] or 0)) for r in vpp_rows}
            out = []
            for ts in time_starts:
                painful, total = lookup.get(ts, (0.0, 0.0))
                orders = ord_map.get(ts)
                if orders and orders > 0:
                    out.append(round((painful / orders) * 1000, 1))
                else:
                    out.append(None)
            return out

        vpp_weeks = vpp_rate(vpp_w, ord_w_map, week_starts)
        vpp_months = vpp_rate(vpp_m, ord_m_map, month_starts)

        # Category DPMO
        def cat_dpmo(cat_rows, ord_map, time_starts):
            # Returns dict: category → time-array of DPMO
            cat_def: dict[str, dict] = {}
            for row in cat_rows:
                ts, cat, cnt = row[0], row[1], float(row[2])
                cat_def.setdefault(cat, {})[ts] = cnt
            result: dict[str, list] = {}
            for cat, ts_map in cat_def.items():
                result[cat] = [
                    round((ts_map.get(ts, 0.0) / (ord_map[ts] * DPMO_OPPORTUNITIES)) * 1_000_000, 1)
                    if ord_map.get(ts)
                    else None
                    for ts in time_starts
                ]
            return result

        cat_dpmo_weeks = cat_dpmo(cat_def_w, ord_w_map, week_starts)
        cat_dpmo_months = cat_dpmo(cat_def_m, ord_m_map, month_starts)

        tat_weeks = _to_week_array(tat_w, week_starts)
        tat_months = _to_month_array(tat_m, month_starts)

        # --- Social bucket maps ---
        # Google ratings normalized to /1K completed orders (Mohan 2026-05-16).
        # Per-1K is the right scale because order volume varies week-to-week —
        # raw count of 5 negative reviews means different things at 20K vs 5K
        # orders. Mirrors the existing `vpp_rate` helper pattern (line ~492).
        # None when orders=0 (true gap); 0.0 when reviews=0 but orders>0 (real zero).
        def _goog_per_1k(rows: list, time_starts: list[date], col_idx: int, ord_map: dict) -> list[float | None]:
            count_map = {r[0]: float(r[col_idx]) for r in rows}
            out: list[float | None] = []
            for ts in time_starts:
                cnt = count_map.get(ts, 0.0)
                orders = ord_map.get(ts)
                if orders and orders > 0:
                    out.append(round(cnt * 1000.0 / orders, 2))
                else:
                    out.append(None)
            return out

        goog_gt3_weeks = _goog_per_1k(goog_w, week_starts, 1, ord_w_map)
        goog_gt3_months = _goog_per_1k(goog_m, month_starts, 1, ord_m_map)
        goog_lte3_weeks = _goog_per_1k(goog_w, week_starts, 2, ord_w_map)
        goog_lte3_months = _goog_per_1k(goog_m, month_starts, 2, ord_m_map)

        soc_w_map = {r[0]: float(r[1]) for r in soc_w}
        soc_m_map = {r[0]: float(r[1]) for r in soc_m}
        social_weeks = [soc_w_map.get(ws, 0.0) for ws in week_starts]
        social_months = [soc_m_map.get(ms, 0.0) for ms in month_starts]

        # Three states (per A4 fix 2026-05-16):
        #   TRUE live  — queries ran + ≥1 week-bucket returned (even if all pct=None) → live=True
        #   ZERO live  — queries ran + all counts = 0 (best outcome!) → still live=True, show 0
        #   DEGRADED   — try/except triggered (social_has_data=False) → live=False, frontend may fixture
        #
        # google_has_data: True iff queries succeeded AND google returned ≥1 row (any week bucket).
        # We use len(goog_w) > 0 (raw row count) not "any non-None pct", because a week with
        # 0 ratings yields no row at all — that's a true gap, not a zero.
        google_has_data = social_has_data and len(goog_w) > 0
        # social_has_mentions: True iff queries ran successfully — zero mentions IS live data (not fixture).
        # Drop the `any(v > 0 ...)` clause: 0 negative mentions is the best outcome, not missing data.
        social_has_mentions = social_has_data

        orders_has_data = any(v is not None for v in orders_weeks)

        # --- Build 16-card array ---
        metrics: list[WBRMetricRow] = []

        # Row 1: NPS (0-5 scale per Track-1 tenet, green=4.0 amber=3.5)
        metrics.append(
            WBRMetricRow(
                name="NPS",
                owner="Mohan N",
                target="≥4.0",
                rag_dir="high",
                green=4.0,
                amber=3.5,
                weeks=_fill(nps_weeks, 0.0),
                months=_fill(nps_months, 0.0),
            )
        )

        # Row 2: Company Overall DPMO
        metrics.append(
            WBRMetricRow(
                name="Company Overall DPMO",
                owner="Mohan N",
                target="<50",
                rag_dir="low",
                green=50,
                amber=55,
                weeks=_fill(dpmo_weeks, 0.0),
                months=_fill(dpmo_months, 0.0),
                live=orders_has_data,
            )
        )

        # Row 3: Orders count (absolute, no target)
        metrics.append(
            WBRMetricRow(
                name="No. of orders",
                owner="Ops",
                target="—",
                rag_dir="high",
                green=19000,
                amber=17000,
                weeks=_fill(orders_weeks, 0.0),
                months=_fill(orders_months, 0.0),
                live=orders_has_data,
            )
        )

        # Row 4: VPP painful prick rate /1K orders
        metrics.append(
            WBRMetricRow(
                name="Painful Prick Rate /1K",
                owner="S. Coll.",
                target="<2",
                rag_dir="low",
                green=2,
                amber=3,
                weeks=_fill(vpp_weeks, 0.0),
                months=_fill(vpp_months, 0.0),
                live=orders_has_data,
            )
        )

        # Rows 5-6: Google Ratings / Negative ratings — LIVE from social.post
        # (M14 Konnect ingest, Google Business Reviews only).
        metrics.append(
            WBRMetricRow(
                name="Google Ratings > 3 /1K",
                owner="Mkt.",
                target="≥15",
                rag_dir="high",
                green=15,
                amber=10,
                weeks=_fill(goog_gt3_weeks, 0.0),
                months=_fill(goog_gt3_months, 0.0),
                live=google_has_data,
            )
        )
        metrics.append(
            WBRMetricRow(
                name="Negative ratings ≤ 3 /1K",
                owner="Mkt.",
                target="<0.5",
                rag_dir="low",
                green=0.5,
                amber=1.0,
                weeks=_fill(goog_lte3_weeks, 0.0),
                months=_fill(goog_lte3_months, 0.0),
                live=google_has_data,
            )
        )

        # Row 7: Defect count (raw)
        metrics.append(
            WBRMetricRow(
                name="Defects (count)",
                owner="QC",
                target="—",
                rag_dir="low",
                green=200,
                amber=250,
                weeks=[round(v) for v in defects_weeks],
                months=[round(v) for v in defects_months],
            )
        )

        # Row 8: Social mentions — LIVE (LinkedIn + Twitter scope, excludes
        # Google/Mobile/iOS store reviews which are reviews not mentions).
        metrics.append(
            WBRMetricRow(
                name="Social Media (mentions)",
                owner="Mkt.",
                target="—",
                rag_dir="low",
                green=30,
                amber=50,
                weeks=[round(v) for v in social_weeks],
                months=[round(v) for v in social_months],
                live=social_has_mentions,
            )
        )

        # Rows 9-15: Category DPMO × 7 functions
        for cat_label, (name, owner, target, green, amber) in _CAT_MAP.items():
            w = _fill(cat_dpmo_weeks.get(cat_label, [None] * weeks), 0.0)
            m = _fill(cat_dpmo_months.get(cat_label, [None] * months), 0.0)
            metrics.append(
                WBRMetricRow(
                    name=name,
                    owner=owner,
                    target=target,
                    rag_dir="low",
                    green=green,
                    amber=amber,
                    weeks=w,
                    months=m,
                    live=orders_has_data and bool(cat_dpmo_weeks.get(cat_label)),
                )
            )

        # Row 16: TAT avg hours
        metrics.append(
            WBRMetricRow(
                name="TAT (avg hours)",
                owner="Ops",
                target="<6",
                rag_dir="low",
                green=6,
                amber=8,
                weeks=_fill(tat_weeks, 0.0),
                months=_fill(tat_months, 0.0),
            )
        )

        latency = time.monotonic() - t0
        REQ_COUNTER.labels(status="ok").inc()
        REQ_LATENCY.observe(latency)

        return WBRGridResponse(
            metrics=metrics,
            weeks_count=weeks,
            months_count=months,
            meta={
                "orders_available": orders_has_data,
                "latency_ms": round(latency * 1000, 1),
                "generated_ist": today.isoformat(),
                "live_cards": sum(1 for m in metrics if m.live),
                "fixture_cards": sum(1 for m in metrics if not m.live),
            },
        )

    except Exception as exc:
        REQ_COUNTER.labels(status="error").inc()
        logger.error("wbr-grid failed: %s", exc, exc_info=True)
        raise


# ─────────────────────────────────────────────────────────────────────────────
# GET /v1/metrics/training-wbr
# ─────────────────────────────────────────────────────────────────────────────


class TrainingModuleRow(BaseModel):
    name: str
    completed: int
    total: int
    pct: float


class TrainingWBRResponse(BaseModel):
    total_specialists: int
    overall_completion_pct: float
    specialists_with_any_completion: int
    modules: list[TrainingModuleRow]
    meta: dict[str, Any] = Field(default_factory=dict)


# pii-mask: not-applicable — aggregate WBR metric cards only, no customer data
@router.get(
    "/training-wbr",
    summary="Training module completion stats from Mple",
    dependencies=[Depends(require_internal_key)],
)
async def training_wbr() -> TrainingWBRResponse:
    """Per-module completion stats from training.mple_module_event."""
    import asyncio

    return await asyncio.to_thread(_fetch_training_wbr)


def _fetch_training_wbr() -> TrainingWBRResponse:
    t0 = time.monotonic()
    with pg_conn() as conn:
        with conn.cursor() as cur:
            # Per-module stats
            cur.execute("""
                SELECT
                  module_name,
                  COUNT(CASE WHEN completed THEN 1 END) AS completed,
                  COUNT(*) AS total,
                  ROUND(100.0 * COUNT(CASE WHEN completed THEN 1 END) / COUNT(*), 1) AS pct
                FROM training.mple_module_event
                GROUP BY module_name
                ORDER BY module_name
            """)
            module_rows = [
                TrainingModuleRow(
                    name=r[0],
                    completed=r[1],
                    total=r[2],
                    pct=float(r[3]),
                )
                for r in cur.fetchall()
            ]

            # Overall stats
            cur.execute("""
                SELECT
                  COUNT(DISTINCT mple_user_id)                                           AS total_specialists,
                  COUNT(DISTINCT CASE WHEN completed THEN mple_user_id END)              AS with_any,
                  ROUND(100.0 * COUNT(CASE WHEN completed THEN 1 END) / NULLIF(COUNT(*), 0), 1) AS overall_pct
                FROM training.mple_module_event
            """)
            row = cur.fetchone()
            total_specialists = row[0] or 0
            with_any = row[1] or 0
            overall_pct = float(row[2] or 0.0)

    return TrainingWBRResponse(
        total_specialists=total_specialists,
        overall_completion_pct=overall_pct,
        specialists_with_any_completion=with_any,
        modules=module_rows,
        meta={"latency_ms": round((time.monotonic() - t0) * 1000, 1)},
    )
