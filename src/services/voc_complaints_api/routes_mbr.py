"""S9 MBR fresh-SQL endpoints — 5 routes on voc-complaints-api (:8019).

Backs S9 Metrics dashboard's MBR tab via live SQL over voc_complaints.case +
customer_360.order_patient + nps.response + voc_complaints.case_tat_v.

Routes:
  GET /v1/metrics/mbr/dashboard?month_offset=0                 (M10 / SQL-J fan-out)
  GET /v1/metrics/mbr/kpi-row?month_offset=0                   (M10.1 / SQL-K)
  GET /v1/metrics/mbr/category-donut?month_offset=0            (M10.3 / SQL-L)
  GET /v1/metrics/mbr/cat-channel-heatmap?month_offset=0       (M10.10 / SQL-S)
  GET /v1/metrics/mbr/heatmap-subcat-month?months=12           (M10.11 / SQL-T)

MBR fan-out runs 10 sub-queries SEQUENTIALLY via the sync pg_conn (psycopg).
Each sub-query wrapped in try/except so a single failure degrades that slice
to `null` in the response — the other 9 slices still ship. This keeps the
dashboard usable even when one panel has a stale grant / migration drift.

DPMO ratios are NULL when `voc_metrics.daily_rollup WHERE metric_key='orders_count'`
is empty (Task #12 sequencing). Spec §5 caveat. Never returns 0/0 NaN.

Spec: docs/plans/s9-fresh-sql-endpoints-spec.md §3.4-3.8.
"""

from __future__ import annotations

import logging
import time
from datetime import date, timedelta
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from prometheus_client import Counter, Histogram

from src.services.voc_complaints_api.deps import (
    get_ctx,
    pg_conn,
    require_internal_key,
)
from src.services.voc_complaints_api.routes_wbr import _ist_today
from src.services.voc_complaints_api.schemas_s9 import (
    DPMO_EXCLUDE,
    DPMO_OPPORTUNITIES,
    CatChannelHeatmapResponse,
    CategoryDonutResponse,
    CategoryDonutRow,
    HeatmapSubcatMonthResponse,
    MbrDashboardResponse,
    MbrKpiRowResponse,
    MonthWindow,
    SubcatMonthCell,
)
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/v1/metrics", tags=["s9_mbr"])
logger = logging.getLogger("voc-complaints-api.s9.mbr")


REQ_COUNTER = Counter(
    "voc_complaints_api_s9_mbr_requests_total",
    "S9 MBR endpoint request count by route + status",
    ["endpoint", "status"],
)
REQ_LATENCY = Histogram(
    "voc_complaints_api_s9_mbr_request_latency_seconds",
    "S9 MBR endpoint latency seconds by route",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


# --------------------------------------------------------------------------- #
# Filter builder — channel / city / voc_category                                #
# --------------------------------------------------------------------------- #


def _build_voc_filters(
    channel: Optional[str],
    city: Optional[str],
    voc_category: Optional[str],
) -> tuple[str, list[Any]]:
    """Build AND-prefixed WHERE fragment for voc_complaints.case slices.

    Returns (' AND col=%s AND ...', [params...]). Empty fragment + empty
    list when no filters supplied — caller can splice unconditionally
    into existing WHERE blocks.

    Filters are EXACT-match. v1 only — facet/multi-select lands in v1.1.
    """
    parts: list[str] = []
    params: list[Any] = []
    if channel:
        parts.append("channel = %s")
        params.append(channel)
    if city:
        parts.append("city = %s")
        params.append(city)
    if voc_category:
        parts.append("voc_category = %s")
        params.append(voc_category)
    if not parts:
        return "", []
    return " AND " + " AND ".join(parts), params


# --------------------------------------------------------------------------- #
# IST month bounds                                                              #
# --------------------------------------------------------------------------- #


def _ist_month_bounds(month_offset: int) -> tuple[date, date]:
    """(first_of_month, last_of_month) IST, month_offset relative to today.

    month_offset > 0 rejected with 422.
    """
    if month_offset > 0:
        raise HTTPException(status_code=422, detail="month_offset must be <= 0")
    today_ist = _ist_today()
    y, m = today_ist.year, today_ist.month + month_offset
    while m <= 0:
        y -= 1
        m += 12
    first = date(y, m, 1)
    if m == 12:
        nxt = date(y + 1, 1, 1)
    else:
        nxt = date(y, m + 1, 1)
    last = nxt - timedelta(days=1)
    return first, last


# --------------------------------------------------------------------------- #
# GET /v1/metrics/mbr/dashboard — fan-out (sequential, per-slice try/except)    #
# --------------------------------------------------------------------------- #


def _run_slice(cur, sql: str, params: tuple, slice_name: str) -> Any:
    """Per-slice query runner. Returns rows OR None on failure.

    Each slice is best-effort — a single permission_denied / column-missing
    error degrades that panel only, NOT the whole dashboard.
    """
    try:
        cur.execute(sql, params)
        return cur.fetchall()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "mbr_dashboard_slice_failed",
            extra={"slice": slice_name, "reason": str(exc)[:200]},
        )
        return None


# pii-mask: not-applicable — aggregate MBR metrics only, no customer data
@router.get(
    "/mbr/dashboard",
    response_model=MbrDashboardResponse,
    summary="MBR fan-out: 10 slices over IST month (M10 / SQL-J)",
    dependencies=[Depends(require_internal_key)],
)
def get_mbr_dashboard(
    ctx: AccessContext = Depends(get_ctx),
    month_offset: int = Query(0, description="IST month offset, <=0"),
    date_from: Optional[date] = Query(
        None,
        alias="from",
        description="Explicit window start (IST date). If supplied with `to`, overrides month_offset.",
    ),
    date_to: Optional[date] = Query(
        None,
        alias="to",
        description="Explicit window end (IST date, inclusive). Requires `from`.",
    ),
    channel: Optional[str] = Query(
        None,
        max_length=64,
        description="Exact-match filter on voc_complaints.case.channel.",
    ),
    city: Optional[str] = Query(
        None,
        max_length=64,
        description="Exact-match filter on voc_complaints.case.city.",
    ),
    voc_category: Optional[str] = Query(
        None,
        max_length=128,
        alias="category",
        description="Exact-match filter on voc_complaints.case.voc_category.",
    ),
) -> MbrDashboardResponse:
    """Fan-out endpoint backing the entire MBR tab in one request.

    Window: explicit `from`/`to` overrides `month_offset`. Filters
    (channel / city / category) apply to every voc_complaints.case slice
    (1-9). Slice 10 (nps_monthly_trend) is on nps.response and is NOT
    filtered by channel/city/category — those columns don't exist there.

    Sub-queries:
      1  by_category        (SQL-L)
      2  by_subcategory     (LIMIT 30)
      3  by_city            (SQL-Q)
      4  by_channel         (SQL-O)
      5  by_source          (SQL-P)
      6  dpmo_by_category   (numerator JOIN orders_count rollup)
      7  top10_subcats      (with M/M delta)
      8  top_issue_by_city  (SQL-R)
      9  monthly_trend      (12-mo cross-tab)
      10 nps_monthly_trend  (nps.response monthly)
    """
    endpoint = "mbr-dashboard"
    t0 = time.monotonic()
    try:
        # Window resolution: explicit from/to wins; else month_offset.
        if (date_from is None) != (date_to is None):
            raise HTTPException(
                status_code=422,
                detail="`from` and `to` must be supplied together",
            )
        if date_from is not None and date_to is not None:
            if date_from > date_to:
                raise HTTPException(
                    status_code=422,
                    detail="`from` must be <= `to`",
                )
            since, until = date_from, date_to
            # Prev window = same length, ending day-before `since`.
            window_days = (until - since).days + 1
            prev_until = since - timedelta(days=1)
            prev_since = prev_until - timedelta(days=window_days - 1)
            # 12-month trend anchor: 11 months before `since`.
            trend_start = since.replace(day=1) - timedelta(days=365)
        else:
            since, until = _ist_month_bounds(month_offset)
            prev_since, prev_until = _ist_month_bounds(month_offset - 1)
            # 12-month window for trend slices.
            trend_start, _ = _ist_month_bounds(month_offset - 11)

        # Build the shared filter fragment ONCE.
        f_sql, f_params = _build_voc_filters(channel, city, voc_category)

        slices: dict[str, Any] = {}
        degraded: list[str] = []
        record_count = 0

        with pg_conn() as conn:
            with conn.cursor() as cur:
                # 1 — by_category
                rows = _run_slice(
                    cur,
                    f"""
                    SELECT voc_category, COUNT(*)::int
                    FROM voc_complaints.case
                    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      AND voc_category IS NOT NULL
                      {f_sql}
                    GROUP BY voc_category
                    ORDER BY 2 DESC
                    """,
                    (since, until, *f_params),
                    "by_category",
                )
                if rows is None:
                    degraded.append("by_category")
                    slices["by_category"] = None
                else:
                    slices["by_category"] = {r[0]: r[1] for r in rows}
                    record_count = sum(r[1] for r in rows)

                # 2 — by_subcategory (top 30)
                rows = _run_slice(
                    cur,
                    f"""
                    SELECT voc_subcategory, COUNT(*)::int
                    FROM voc_complaints.case
                    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      AND voc_subcategory IS NOT NULL
                      {f_sql}
                    GROUP BY voc_subcategory
                    ORDER BY 2 DESC
                    LIMIT 30
                    """,
                    (since, until, *f_params),
                    "by_subcategory",
                )
                if rows is None:
                    degraded.append("by_subcategory")
                    slices["by_subcategory"] = None
                else:
                    slices["by_subcategory"] = {r[0]: r[1] for r in rows}

                # 3 — by_city
                rows = _run_slice(
                    cur,
                    f"""
                    SELECT city, COUNT(*)::int
                    FROM voc_complaints.case
                    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      AND city IS NOT NULL
                      {f_sql}
                    GROUP BY city
                    ORDER BY 2 DESC
                    """,
                    (since, until, *f_params),
                    "by_city",
                )
                if rows is None:
                    degraded.append("by_city")
                    slices["by_city"] = None
                else:
                    slices["by_city"] = {r[0]: r[1] for r in rows}

                # 4 — by_channel
                rows = _run_slice(
                    cur,
                    f"""
                    SELECT channel, COUNT(*)::int
                    FROM voc_complaints.case
                    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      AND channel IS NOT NULL
                      {f_sql}
                    GROUP BY channel
                    ORDER BY 2 DESC
                    """,
                    (since, until, *f_params),
                    "by_channel",
                )
                if rows is None:
                    degraded.append("by_channel")
                    slices["by_channel"] = None
                else:
                    slices["by_channel"] = {r[0]: r[1] for r in rows}

                # 5 — by_source
                rows = _run_slice(
                    cur,
                    f"""
                    SELECT source, COUNT(*)::int
                    FROM voc_complaints.case
                    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      {f_sql}
                    GROUP BY source
                    ORDER BY 2 DESC
                    """,
                    (since, until, *f_params),
                    "by_source",
                )
                if rows is None:
                    degraded.append("by_source")
                    slices["by_source"] = None
                else:
                    slices["by_source"] = {r[0]: r[1] for r in rows}

                # 6 — dpmo_by_category: numerator + orders_count rollup join
                # Compute numerator per category (DPMO exclude applied), then
                # fetch total orders for the window via voc_metrics.daily_rollup.
                num_rows = _run_slice(
                    cur,
                    f"""
                    SELECT voc_category, COUNT(*)::int
                    FROM voc_complaints.case
                    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      AND voc_category IS NOT NULL
                      AND voc_category != ALL(%s::text[])
                      {f_sql}
                    GROUP BY voc_category
                    """,
                    (since, until, list(DPMO_EXCLUDE), *f_params),
                    "dpmo_by_category_num",
                )
                orders_row = _run_slice(
                    cur,
                    """
                    SELECT COALESCE(SUM(metric_value), 0)::int AS orders
                    FROM voc_metrics.daily_rollup
                    WHERE metric_key = 'orders_count'
                      AND dimension = 'overall'
                      AND rollup_date BETWEEN %s AND %s
                    """,
                    (since, until),
                    "dpmo_by_category_den",
                )
                if num_rows is None or orders_row is None:
                    degraded.append("dpmo_by_category")
                    slices["dpmo_by_category"] = None
                else:
                    orders_total = orders_row[0][0] if orders_row else 0
                    if not orders_total or orders_total <= 0:
                        # Graceful degrade: numerator known, denom missing.
                        slices["dpmo_by_category"] = {r[0]: None for r in num_rows}
                        if "orders_count_rollup_empty" not in degraded:
                            degraded.append("orders_count_rollup_empty")
                    else:
                        slices["dpmo_by_category"] = {
                            r[0]: float(r[1]) / (DPMO_OPPORTUNITIES * orders_total) * 1_000_000 for r in num_rows
                        }

                # 7 — top10_subcats with M/M delta
                cur_rows = _run_slice(
                    cur,
                    f"""
                    SELECT voc_subcategory, COUNT(*)::int
                    FROM voc_complaints.case
                    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      AND voc_subcategory IS NOT NULL
                      {f_sql}
                    GROUP BY voc_subcategory
                    ORDER BY 2 DESC
                    LIMIT 10
                    """,
                    (since, until, *f_params),
                    "top10_subcats_cur",
                )
                prev_rows = _run_slice(
                    cur,
                    f"""
                    SELECT voc_subcategory, COUNT(*)::int
                    FROM voc_complaints.case
                    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      AND voc_subcategory IS NOT NULL
                      {f_sql}
                    GROUP BY voc_subcategory
                    """,
                    (prev_since, prev_until, *f_params),
                    "top10_subcats_prev",
                )
                if cur_rows is None:
                    degraded.append("top10_subcats")
                    slices["top10_subcats"] = None
                else:
                    prev_map = {r[0]: r[1] for r in (prev_rows or [])}
                    top10 = []
                    for sub, n in cur_rows:
                        prev_n = prev_map.get(sub, 0)
                        if prev_n > 0:
                            mom = (n - prev_n) / prev_n * 100.0
                        else:
                            mom = None
                        top10.append({"name": sub, "count": n, "mom_pct": mom})
                    slices["top10_subcats"] = top10

                # 8 — top_issue_by_city  (SQL-R)
                rows = _run_slice(
                    cur,
                    f"""
                    SELECT city, voc_subcategory, c FROM (
                        SELECT city, voc_subcategory,
                               COUNT(*)::int AS c,
                               ROW_NUMBER() OVER (
                                   PARTITION BY city
                                   ORDER BY COUNT(*) DESC NULLS LAST
                               ) AS rn
                        FROM voc_complaints.case
                        WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                              BETWEEN %s AND %s
                          AND city IS NOT NULL
                          AND voc_subcategory IS NOT NULL
                          {f_sql}
                        GROUP BY city, voc_subcategory
                    ) ranked
                    WHERE rn = 1
                    """,
                    (since, until, *f_params),
                    "top_issue_by_city",
                )
                if rows is None:
                    degraded.append("top_issue_by_city")
                    slices["top_issue_by_city"] = None
                else:
                    slices["top_issue_by_city"] = {r[0]: {"subcategory": r[1], "count": int(r[2])} for r in rows}

                # 9 — monthly_trend (12 trailing months × channel cross-tab)
                rows = _run_slice(
                    cur,
                    f"""
                    SELECT to_char(
                               date_trunc('month',
                                   (received_at AT TIME ZONE 'Asia/Kolkata')::timestamp
                               ),
                               'YYYY-MM') AS month_label,
                           COALESCE(channel, 'Unknown') AS channel,
                           COUNT(*)::int AS n
                    FROM voc_complaints.case
                    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      {f_sql}
                    GROUP BY month_label, channel
                    ORDER BY month_label ASC, channel
                    """,
                    (trend_start, until, *f_params),
                    "monthly_trend",
                )
                if rows is None:
                    degraded.append("monthly_trend")
                    slices["monthly_trend"] = None
                else:
                    by_month: dict[str, dict[str, Any]] = {}
                    for month, ch, n in rows:
                        by_month.setdefault(month, {"month": month})[ch] = n
                    slices["monthly_trend"] = sorted(by_month.values(), key=lambda d: d["month"])

                # 10 — nps_monthly_trend
                rows = _run_slice(
                    cur,
                    """
                    SELECT to_char(
                               date_trunc('month',
                                   (completed_at AT TIME ZONE 'Asia/Kolkata')::timestamp
                               ),
                               'YYYY-MM') AS month_label,
                           AVG(nps)::float8 AS avg_nps,
                           COUNT(*) FILTER (WHERE nps >= 4)::int AS promoters,
                           COUNT(*) FILTER (WHERE nps <= 2)::int AS detractors,
                           COUNT(*) FILTER (WHERE nps = 3)::int AS passives
                    FROM nps.response_live
                    WHERE (completed_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      AND nps IS NOT NULL
                    GROUP BY month_label
                    ORDER BY month_label ASC
                    """,
                    (trend_start, until),
                    "nps_monthly_trend",
                )
                if rows is None:
                    degraded.append("nps_monthly_trend")
                    slices["nps_monthly_trend"] = None
                else:
                    slices["nps_monthly_trend"] = [
                        {
                            "month": r[0],
                            "score": float(r[1]) if r[1] is not None else None,
                            "promoters": r[2],
                            "detractors": r[3],
                            "passives": r[4],
                        }
                        for r in rows
                    ]

        resp = MbrDashboardResponse(
            filter={
                "month_offset": month_offset,
                "since_ist": since.isoformat(),
                "until_ist": until.isoformat(),
            },
            record_count=record_count,
            by_category=slices.get("by_category"),
            by_subcategory=slices.get("by_subcategory"),
            by_city=slices.get("by_city"),
            by_channel=slices.get("by_channel"),
            by_source=slices.get("by_source"),
            dpmo_by_category=slices.get("dpmo_by_category"),
            top10_subcats=slices.get("top10_subcats"),
            top_issue_by_city=slices.get("top_issue_by_city"),
            monthly_trend=slices.get("monthly_trend"),
            nps_monthly_trend=slices.get("nps_monthly_trend"),
            meta={"degraded": degraded},
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("s9_mbr_dashboard_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"mbr/dashboard failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/mbr/kpi-row                                                   #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate MBR metrics only, no customer data
@router.get(
    "/mbr/kpi-row",
    response_model=MbrKpiRowResponse,
    summary="MBR KPI row: complaints · orders · DPMO · NPS · P90 TAT (M10.1 / SQL-K)",
    dependencies=[Depends(require_internal_key)],
)
def get_mbr_kpi_row(
    ctx: AccessContext = Depends(get_ctx),
    month_offset: int = Query(0, description="IST month offset, <=0"),
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    channel: Optional[str] = Query(None, max_length=64),
    city: Optional[str] = Query(None, max_length=64),
    voc_category: Optional[str] = Query(None, max_length=128, alias="category"),
) -> MbrKpiRowResponse:
    """5-scalar KPI row — composed via single SQL-K block.

    Window: `from`/`to` (both required together) overrides `month_offset`.
    Filters (channel/city/category) apply to the 2 voc_complaints.case
    subselects (total_complaints + p90_tat_hours JOIN). total_orders +
    avg_nps stay window-only because order_patient / nps.response don't
    carry the same filter columns.
    """
    endpoint = "mbr-kpi-row"
    t0 = time.monotonic()
    try:
        if (date_from is None) != (date_to is None):
            raise HTTPException(
                status_code=422,
                detail="`from` and `to` must be supplied together",
            )
        if date_from is not None and date_to is not None:
            if date_from > date_to:
                raise HTTPException(
                    status_code=422,
                    detail="`from` must be <= `to`",
                )
            since, until = date_from, date_to
        else:
            since, until = _ist_month_bounds(month_offset)

        f_sql, f_params = _build_voc_filters(channel, city, voc_category)
        # Two voc_complaints.case sub-selects → filter applied to each.
        # In the p90 sub-select the table alias is `c` (joined with case_tat_v),
        # so the filter columns are unqualified — same column names work
        # because the JOIN doesn't introduce ambiguity.

        sql = f"""
            WITH counts AS (
                SELECT
                    (SELECT COUNT(*) FROM voc_complaints.case
                        WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                              BETWEEN %s AND %s
                          {f_sql}) AS total_complaints,
                    (SELECT COUNT(*) FROM customer_360.order_patient
                        WHERE order_completed_at IS NOT NULL
                          AND (order_completed_at AT TIME ZONE 'Asia/Kolkata')::date
                              BETWEEN %s AND %s) AS total_orders,
                    (SELECT AVG(nps) FROM nps.response_live
                        WHERE nps IS NOT NULL
                          AND (completed_at AT TIME ZONE 'Asia/Kolkata')::date
                              BETWEEN %s AND %s) AS avg_nps,
                    (SELECT percentile_cont(0.90) WITHIN GROUP (ORDER BY c2.tat_total_lifecycle_h)
                        FROM voc_complaints.case_tat_v c2
                        JOIN voc_complaints.case c USING (voc_case_id)
                        WHERE (c.received_at AT TIME ZONE 'Asia/Kolkata')::date
                              BETWEEN %s AND %s
                          AND c.closed_at IS NOT NULL
                          {f_sql}) AS p90_tat_hours
            )
            SELECT total_complaints, total_orders,
                   (total_complaints::numeric / NULLIF(86 * total_orders, 0)) * 1000000 AS overall_dpmo,
                   avg_nps, p90_tat_hours
            FROM counts
        """
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (
                        since,
                        until,
                        *f_params,  # total_complaints
                        since,
                        until,  # total_orders
                        since,
                        until,  # avg_nps
                        since,
                        until,
                        *f_params,  # p90_tat_hours
                    ),
                )
                row = cur.fetchone() or (0, 0, None, None, None)

        total_complaints, total_orders, overall_dpmo, avg_nps, p90 = row
        resp = MbrKpiRowResponse(
            total_complaints=int(total_complaints or 0),
            total_orders=int(total_orders or 0),
            overall_dpmo=float(overall_dpmo) if overall_dpmo is not None else None,
            avg_nps=float(avg_nps) if avg_nps is not None else None,
            p90_tat_hours=float(p90) if p90 is not None else None,
            window=MonthWindow(since_ist=since, until_ist=until, month_offset=month_offset),
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("s9_mbr_kpi_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"mbr/kpi-row failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/mbr/category-donut                                            #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate MBR metrics only, no customer data
@router.get(
    "/mbr/category-donut",
    response_model=CategoryDonutResponse,
    summary="MBR category counts donut (M10.3 / SQL-L)",
    dependencies=[Depends(require_internal_key)],
)
def get_mbr_category_donut(
    ctx: AccessContext = Depends(get_ctx),
    month_offset: int = Query(0, description="IST month offset, <=0"),
) -> CategoryDonutResponse:
    endpoint = "mbr-category-donut"
    t0 = time.monotonic()
    try:
        since, until = _ist_month_bounds(month_offset)
        sql = """
            SELECT voc_category, COUNT(*)::int
            FROM voc_complaints.case
            WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                  BETWEEN %s AND %s
              AND voc_category IS NOT NULL
            GROUP BY voc_category
            ORDER BY 2 DESC
        """
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (since, until))
                rows = cur.fetchall()
        out = [CategoryDonutRow(voc_category=r[0], complaint_count=int(r[1])) for r in rows]
        resp = CategoryDonutResponse(
            rows=out,
            window=MonthWindow(since_ist=since, until_ist=until, month_offset=month_offset),
            count=len(out),
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("s9_mbr_donut_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"mbr/category-donut failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/mbr/cat-channel-heatmap                                       #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate MBR metrics only, no customer data
@router.get(
    "/mbr/cat-channel-heatmap",
    response_model=CatChannelHeatmapResponse,
    summary="MBR category × channel counts heatmap (M10.10 / SQL-S)",
    dependencies=[Depends(require_internal_key)],
)
def get_mbr_cat_channel_heatmap(
    ctx: AccessContext = Depends(get_ctx),
    month_offset: int = Query(0, description="IST month offset, <=0"),
) -> CatChannelHeatmapResponse:
    """Counts (NOT DPMO ratio) cross-tab. Server pivots category × channel."""
    endpoint = "mbr-cat-channel-heatmap"
    t0 = time.monotonic()
    try:
        since, until = _ist_month_bounds(month_offset)
        sql = """
            SELECT voc_category, channel, COUNT(*)::int
            FROM voc_complaints.case
            WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                  BETWEEN %s AND %s
              AND voc_category IS NOT NULL
              AND channel IS NOT NULL
            GROUP BY voc_category, channel
            ORDER BY voc_category, channel
        """
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (since, until))
                rows = cur.fetchall()

        categories: list[str] = []
        channels_set: set = set()
        matrix: dict[str, dict[str, int]] = {}
        for cat, ch, n in rows:
            if cat not in matrix:
                matrix[cat] = {}
                categories.append(cat)
            matrix[cat][ch] = int(n)
            channels_set.add(ch)

        resp = CatChannelHeatmapResponse(
            categories=categories,
            channels=sorted(channels_set),
            matrix=matrix,
            window=MonthWindow(since_ist=since, until_ist=until, month_offset=month_offset),
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("s9_mbr_cat_channel_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"mbr/cat-channel-heatmap failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/mbr/heatmap-subcat-month                                      #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate MBR metrics only, no customer data
@router.get(
    "/mbr/heatmap-subcat-month",
    response_model=HeatmapSubcatMonthResponse,
    summary="MBR subcat × month DPMO heatmap (M10.11 / SQL-T)",
    dependencies=[Depends(require_internal_key)],
)
def get_mbr_heatmap_subcat_month(
    ctx: AccessContext = Depends(get_ctx),
    months: int = Query(12, ge=1, le=24, description="trailing months"),
    top: int = Query(15, ge=1, le=50, description="top-N subcats by total"),
) -> HeatmapSubcatMonthResponse:
    """Top-N subcategories × trailing-N-months DPMO ratio heatmap.

    DPMO ratio = NULL when voc_metrics orders_count rollup is empty for the
    month (Task #12 sequencing — see spec §5 caveat #1).
    """
    endpoint = "mbr-heatmap-subcat-month"
    t0 = time.monotonic()
    try:
        # Window = first day of (today - months months) → today IST.
        today_ist = _ist_today()
        # months back, anchored to first of that month
        y, m = today_ist.year, today_ist.month - (months - 1)
        while m <= 0:
            y -= 1
            m += 12
        since = date(y, m, 1)
        until = today_ist

        degraded: list[str] = []
        cells: list[SubcatMonthCell] = []
        subcategories: list[str] = []

        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Top-N subcats over window by total defect count.
                cur.execute(
                    """
                    SELECT voc_subcategory
                    FROM voc_complaints.case
                    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      AND voc_subcategory IS NOT NULL
                      AND voc_subcategory != 'No Record Found'
                      AND (voc_category IS NULL
                           OR voc_category != ALL(%s::text[]))
                    GROUP BY voc_subcategory
                    ORDER BY COUNT(*) DESC
                    LIMIT %s
                    """,
                    (since, until, list(DPMO_EXCLUDE), top),
                )
                subcategories = [r[0] for r in cur.fetchall()]

                if not subcategories:
                    resp = HeatmapSubcatMonthResponse(
                        months=months,
                        subcategories=[],
                        cells=[],
                        meta={"degraded": []},
                    )
                    REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
                    return resp

                # Defect counts per (subcat, month).
                cur.execute(
                    """
                    SELECT voc_subcategory,
                           date_trunc('month',
                               (received_at AT TIME ZONE 'Asia/Kolkata')::timestamp
                           )::date AS month_start_ist,
                           COUNT(*)::int AS defects
                    FROM voc_complaints.case
                    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      AND voc_subcategory = ANY(%s::text[])
                    GROUP BY voc_subcategory, month_start_ist
                    """,
                    (since, until, subcategories),
                )
                defect_rows = cur.fetchall()

                # Orders by month from voc_metrics.daily_rollup.
                orders_by_month: dict[date, int] = {}
                try:
                    cur.execute(
                        """
                        SELECT date_trunc('month', rollup_date)::date AS month_start_ist,
                               COALESCE(SUM(metric_value), 0)::int AS orders
                        FROM voc_metrics.daily_rollup
                        WHERE metric_key = 'orders_count'
                          AND dimension = 'overall'
                          AND rollup_date BETWEEN %s AND %s
                        GROUP BY month_start_ist
                        """,
                        (since, until),
                    )
                    for r in cur.fetchall():
                        orders_by_month[r[0]] = int(r[1])
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "heatmap_subcat_month_orders_failed",
                        extra={"reason": str(exc)[:200]},
                    )
                    degraded.append("orders_count_rollup_unavailable")

                if not orders_by_month:
                    if "orders_count_rollup_empty" not in degraded:
                        degraded.append("orders_count_rollup_empty")

                for sub, month_start, defects in defect_rows:
                    orders = orders_by_month.get(month_start)
                    if orders and orders > 0:
                        ratio = float(defects) / (DPMO_OPPORTUNITIES * orders) * 1_000_000
                    else:
                        ratio = None
                    cells.append(
                        SubcatMonthCell(
                            voc_subcategory=sub,
                            month_start_ist=month_start,
                            defects=int(defects),
                            orders=orders,
                            ratio=ratio,
                        )
                    )

        resp = HeatmapSubcatMonthResponse(
            months=months,
            subcategories=subcategories,
            cells=cells,
            meta={"degraded": degraded},
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("s9_mbr_heatmap_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"mbr/heatmap-subcat-month failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(time.monotonic() - t0)


__all__ = ["router", "_ist_month_bounds"]
