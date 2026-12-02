"""S9 DPMO fresh-SQL endpoints — 2 routes on voc-complaints-api (:8019).

Backs S9 Metrics dashboard's WBR DPMO matrix + heatmap via live SQL over
voc_complaints.case + voc_metrics.daily_rollup.

Routes:
  GET /v1/metrics/dpmo-cat-channel-matrix?weeks=6              (M06 / SQL-H)
  GET /v1/metrics/dpmo-subcat-week-heatmap?weeks=6&top=15      (M07 / SQL-I)

Ratios are NULL when voc_metrics.daily_rollup (metric_key='orders_count')
is empty. Spec §5 caveat #1.

Per-channel orders rollup does NOT exist (mig 057 — order_patient has no
channel column). Until per-channel rollup ships, the cat-channel matrix
uses the OVERALL orders denominator across all channels; this is documented
in response `meta.degraded: ["per_channel_orders_pending"]`.

Spec: docs/plans/s9-fresh-sql-endpoints-spec.md §3.9-3.10.
"""

from __future__ import annotations

import logging
import time
from datetime import date, timedelta
from typing import Optional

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
    CatChannelMatrixResponse,
    DpmoCell,
    SubcatWeekCell,
    SubcatWeekHeatmapResponse,
)
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/v1/metrics", tags=["s9_dpmo"])
logger = logging.getLogger("voc-complaints-api.s9.dpmo")


REQ_COUNTER = Counter(
    "voc_complaints_api_s9_dpmo_requests_total",
    "S9 DPMO endpoint request count by route + status",
    ["endpoint", "status"],
)
REQ_LATENCY = Histogram(
    "voc_complaints_api_s9_dpmo_request_latency_seconds",
    "S9 DPMO endpoint latency seconds by route",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/dpmo-cat-channel-matrix                                       #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate DPMO metrics only, no customer data
@router.get(
    "/dpmo-cat-channel-matrix",
    response_model=CatChannelMatrixResponse,
    summary="Category × Channel DPMO matrix, trailing N weeks (M06 / SQL-H)",
    dependencies=[Depends(require_internal_key)],
)
def get_dpmo_cat_channel_matrix(
    ctx: AccessContext = Depends(get_ctx),
    weeks: int = Query(6, ge=1, le=26, description="trailing weeks"),
) -> CatChannelMatrixResponse:
    """7 cats × 5 channels DPMO over trailing N IST weeks.

    Numerator: voc_complaints.case counts grouped by (channel, voc_category).
    Denominator: voc_metrics.daily_rollup metric_key='orders_count' overall
                 — shared across channels until per-channel rollup ships
                 (Task #12 v1.1).
    """
    endpoint = "dpmo-cat-channel-matrix"
    t0 = time.monotonic()
    try:
        today_ist = _ist_today()
        since = today_ist - timedelta(days=weeks * 7)
        until = today_ist

        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Numerator: per (channel, voc_category)
                cur.execute(
                    """
                    SELECT COALESCE(channel, 'Unknown') AS channel,
                           voc_category,
                           COUNT(*)::int AS num
                    FROM voc_complaints.case
                    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      AND voc_category IS NOT NULL
                      AND voc_category != ALL(%s::text[])
                    GROUP BY channel, voc_category
                    ORDER BY channel, voc_category
                    """,
                    (since, until, list(DPMO_EXCLUDE)),
                )
                num_rows = cur.fetchall()

                # Denominator: overall orders count from voc_metrics.daily_rollup.
                orders_total: Optional[int] = None
                try:
                    cur.execute(
                        """
                        SELECT COALESCE(SUM(metric_value), 0)::int
                        FROM voc_metrics.daily_rollup
                        WHERE metric_key = 'orders_count'
                          AND dimension = 'overall'
                          AND rollup_date BETWEEN %s AND %s
                        """,
                        (since, until),
                    )
                    r = cur.fetchone()
                    orders_total = int(r[0]) if r and r[0] else 0
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "dpmo_cat_channel_orders_failed",
                        extra={"reason": str(exc)[:200]},
                    )
                    orders_total = None

        degraded: list[str] = ["per_channel_orders_pending"]  # always true Phase 1
        if orders_total is None:
            degraded.append("orders_count_rollup_unavailable")
        elif orders_total <= 0:
            degraded.append("orders_count_rollup_empty")

        categories: list[str] = []
        channels: list[str] = []
        matrix: dict[str, dict[str, DpmoCell]] = {}
        seen_cats: set = set()
        seen_chs: set = set()
        for ch, cat, num in num_rows:
            if ch not in matrix:
                matrix[ch] = {}
                channels.append(ch)
                seen_chs.add(ch)
            if cat not in seen_cats:
                categories.append(cat)
                seen_cats.add(cat)
            if orders_total and orders_total > 0:
                ratio = float(num) / (DPMO_OPPORTUNITIES * orders_total) * 1_000_000
                cell = DpmoCell(num=int(num), orders=orders_total, ratio=ratio)
            else:
                cell = DpmoCell(num=int(num), orders=None, ratio=None)
            matrix[ch][cat] = cell

        resp = CatChannelMatrixResponse(
            weeks=weeks,
            categories=categories,
            channels=channels,
            matrix=matrix,
            meta={"degraded": degraded, "since_ist": since.isoformat(), "until_ist": until.isoformat()},
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("s9_dpmo_cat_channel_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(
            status_code=500,
            detail=f"dpmo-cat-channel-matrix failed: {str(exc)[:200]}",
        )
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/dpmo-subcat-week-heatmap                                      #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate DPMO metrics only, no customer data
@router.get(
    "/dpmo-subcat-week-heatmap",
    response_model=SubcatWeekHeatmapResponse,
    summary="DPMO subcat × week heatmap, top-N subcats (M07 / SQL-I)",
    dependencies=[Depends(require_internal_key)],
)
def get_dpmo_subcat_week_heatmap(
    ctx: AccessContext = Depends(get_ctx),
    weeks: int = Query(6, ge=1, le=26, description="trailing weeks"),
    top: int = Query(15, ge=1, le=50, description="top-N subcategories"),
) -> SubcatWeekHeatmapResponse:
    """Top-N subcategories × trailing-N-weeks DPMO ratio heatmap."""
    endpoint = "dpmo-subcat-week-heatmap"
    t0 = time.monotonic()
    try:
        today_ist = _ist_today()
        since = today_ist - timedelta(days=weeks * 7)
        until = today_ist

        degraded: list[str] = []
        subcategories: list[str] = []
        cells: list[SubcatWeekCell] = []

        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Top-N subcats by total defects in window.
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
                    resp = SubcatWeekHeatmapResponse(
                        weeks=weeks,
                        top=top,
                        subcategories=[],
                        cells=[],
                        meta={"degraded": degraded},
                    )
                    REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
                    return resp

                # Defects per (subcat, week).
                cur.execute(
                    """
                    SELECT voc_subcategory,
                           date_trunc('week',
                               (received_at AT TIME ZONE 'Asia/Kolkata')::timestamp
                           )::date AS week_start_ist,
                           COUNT(*)::int AS defects
                    FROM voc_complaints.case
                    WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                          BETWEEN %s AND %s
                      AND voc_subcategory = ANY(%s::text[])
                    GROUP BY voc_subcategory, week_start_ist
                    """,
                    (since, until, subcategories),
                )
                defect_rows = cur.fetchall()

                # Orders per week from voc_metrics.daily_rollup.
                orders_by_week: dict[date, int] = {}
                try:
                    cur.execute(
                        """
                        SELECT date_trunc('week', rollup_date)::date AS week_start_ist,
                               COALESCE(SUM(metric_value), 0)::int AS orders
                        FROM voc_metrics.daily_rollup
                        WHERE metric_key = 'orders_count'
                          AND dimension = 'overall'
                          AND rollup_date BETWEEN %s AND %s
                        GROUP BY week_start_ist
                        """,
                        (since, until),
                    )
                    for r in cur.fetchall():
                        orders_by_week[r[0]] = int(r[1])
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "dpmo_heatmap_orders_failed",
                        extra={"reason": str(exc)[:200]},
                    )
                    degraded.append("orders_count_rollup_unavailable")

                if not orders_by_week and "orders_count_rollup_unavailable" not in degraded:
                    degraded.append("orders_count_rollup_empty")

                for sub, week_start, defects in defect_rows:
                    orders = orders_by_week.get(week_start)
                    if orders and orders > 0:
                        dpmo = float(defects) / (DPMO_OPPORTUNITIES * orders) * 1_000_000
                    else:
                        dpmo = None
                    cells.append(
                        SubcatWeekCell(
                            voc_subcategory=sub,
                            week_start_ist=week_start,
                            complaints=int(defects),
                            orders=orders,
                            dpmo=dpmo,
                        )
                    )

        resp = SubcatWeekHeatmapResponse(
            weeks=weeks,
            top=top,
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
        logger.error("s9_dpmo_heatmap_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(
            status_code=500,
            detail=f"dpmo-subcat-week-heatmap failed: {str(exc)[:200]}",
        )
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(time.monotonic() - t0)


__all__ = ["router"]
