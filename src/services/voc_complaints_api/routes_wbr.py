"""S9 WBR fresh-SQL endpoints — 3 routes on voc-complaints-api (:8019).

Backs S9 Metrics dashboard's WBR tab via live SQL over voc_complaints.case
(mig 076). Replaces the V2 cd-packet WBR mock fixtures.

Routes:
  GET /v1/metrics/wbr-summary-top-cats?week_offset=0           (M03 / SQL-B)
  GET /v1/metrics/wbr-summary-top-subs?week_offset=0           (M04 / SQL-C)
  GET /v1/metrics/wbr-defects?week_offset=0&weeks=6            (M05.7 / SQL-F)

All SQL bodies use AT TIME ZONE 'Asia/Kolkata' for IST canonical bucketing
(per ~/.claude/projects/.../memory/feedback_ist_timezone_canonical_bucketing.md).

DPMO exclude set LOCKED 2026-05-15 — see schemas_s9.DPMO_EXCLUDE.

Spec: docs/plans/s9-fresh-sql-endpoints-spec.md §3.1-3.3.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from prometheus_client import Counter, Histogram

from src.services.voc_complaints_api.deps import (
    get_ctx,
    pg_conn,
    require_internal_key,
)
from src.services.voc_complaints_api.schemas_s9 import (
    DPMO_EXCLUDE,
    DefectsResponse,
    DefectWeekRow,
    TopCatRow,
    TopCatsResponse,
    TopSubRow,
    TopSubsResponse,
    WeekWindow,
)
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/v1/metrics", tags=["s9_wbr"])
logger = logging.getLogger("voc-complaints-api.s9.wbr")


# --------------------------------------------------------------------------- #
# Prom metrics                                                                  #
# --------------------------------------------------------------------------- #

REQ_COUNTER = Counter(
    "voc_complaints_api_s9_wbr_requests_total",
    "S9 WBR endpoint request count by route + status",
    ["endpoint", "status"],
)
REQ_LATENCY = Histogram(
    "voc_complaints_api_s9_wbr_request_latency_seconds",
    "S9 WBR endpoint latency seconds by route",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


# --------------------------------------------------------------------------- #
# IST helpers — single source of truth, reused across S9 route files            #
# --------------------------------------------------------------------------- #


def _ist_today() -> date:
    """IST today (Asia/Kolkata is UTC+5:30 year-round, no DST)."""
    now_utc = datetime.now(timezone.utc)
    return (now_utc + timedelta(hours=5, minutes=30)).date()


def _ist_week_bounds(week_offset: int) -> tuple[date, date]:
    """ISO-Monday-anchored IST week bounds. week_offset=0 = current week.

    week_offset > 0 is REJECTED with 422 (positive future weeks have no data).
    """
    if week_offset > 0:
        raise HTTPException(status_code=422, detail="week_offset must be <= 0 (got %d)" % week_offset)
    today_ist = _ist_today()
    # Monday=0 .. Sunday=6
    weekday = today_ist.weekday()
    monday_this = today_ist - timedelta(days=weekday)
    monday = monday_this + timedelta(weeks=week_offset)
    sunday = monday + timedelta(days=6)
    return monday, sunday


# --------------------------------------------------------------------------- #
# GET /v1/metrics/wbr-summary-top-cats                                          #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate WBR counts only, no customer data
@router.get(
    "/wbr-summary-top-cats",
    response_model=TopCatsResponse,
    summary="WBR top 3 categories for IST week (M03 / SQL-B)",
    dependencies=[Depends(require_internal_key)],
)
def get_wbr_top_cats(
    ctx: AccessContext = Depends(get_ctx),
    week_offset: int = Query(0, description="ISO-Monday IST week offset, <=0"),
    weeks: int = Query(
        1,
        ge=1,
        le=26,
        description=(
            "Trailing-week window size ending at `week_offset`. "
            "Default 1 = single week. Pilot Summary KPI cards use 6."
        ),
    ),
) -> TopCatsResponse:
    """Top 3 voc_category by count over a trailing-week window (DPMO-exclude applied).

    2026-05-17 widening: a fresh week often has zero classified categories yet
    (M16 is recent), so the Summary KPI card looked empty. With `weeks=6` the
    frontend pulls the same trailing window the rest of the WBR dashboard
    visualises and the card always carries signal.
    """
    endpoint = "wbr-summary-top-cats"
    t0 = time.monotonic()
    try:
        end_since, until = _ist_week_bounds(week_offset)
        # Shift the start back (weeks-1) weeks; 1w window keeps prior behaviour.
        since = end_since - timedelta(days=7 * (weeks - 1))

        sql = """
            SELECT voc_category, COUNT(*) AS complaint_count
            FROM voc_complaints.case
            WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                  BETWEEN %s AND %s
              AND voc_category IS NOT NULL
              AND voc_category != ALL(%s::text[])
            GROUP BY voc_category
            ORDER BY complaint_count DESC
            LIMIT 3
        """
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (since, until, list(DPMO_EXCLUDE)))
                rows = cur.fetchall()

        out_rows = [TopCatRow(voc_category=r[0], complaint_count=int(r[1])) for r in rows]
        resp = TopCatsResponse(
            rows=out_rows,
            window=WeekWindow(since_ist=since, until_ist=until, week_offset=week_offset),
            count=len(out_rows),
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("s9_top_cats_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"wbr-summary-top-cats failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/wbr-summary-top-subs                                          #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate WBR counts only, no customer data
@router.get(
    "/wbr-summary-top-subs",
    response_model=TopSubsResponse,
    summary="WBR top 3 subcategories for IST week (M04 / SQL-C)",
    dependencies=[Depends(require_internal_key)],
)
def get_wbr_top_subs(
    ctx: AccessContext = Depends(get_ctx),
    week_offset: int = Query(0, description="ISO-Monday IST week offset, <=0"),
    weeks: int = Query(
        1,
        ge=1,
        le=26,
        description=(
            "Trailing-week window size ending at `week_offset`. "
            "Default 1 = single week. Pilot Summary KPI cards use 6."
        ),
    ),
) -> TopSubsResponse:
    """Top 3 voc_subcategory over a trailing-week window;
    extra exclude of 'No Record Found' per handover."""
    endpoint = "wbr-summary-top-subs"
    t0 = time.monotonic()
    try:
        end_since, until = _ist_week_bounds(week_offset)
        since = end_since - timedelta(days=7 * (weeks - 1))

        sql = """
            SELECT voc_subcategory, COUNT(*) AS complaint_count
            FROM voc_complaints.case
            WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                  BETWEEN %s AND %s
              AND voc_subcategory IS NOT NULL
              AND voc_subcategory != 'No Record Found'
              AND (voc_category IS NULL
                   OR voc_category != ALL(%s::text[]))
            GROUP BY voc_subcategory
            ORDER BY complaint_count DESC
            LIMIT 3
        """
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (since, until, list(DPMO_EXCLUDE)))
                rows = cur.fetchall()

        out_rows = [TopSubRow(voc_subcategory=r[0], complaint_count=int(r[1])) for r in rows]
        resp = TopSubsResponse(
            rows=out_rows,
            window=WeekWindow(since_ist=since, until_ist=until, week_offset=week_offset),
            count=len(out_rows),
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("s9_top_subs_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"wbr-summary-top-subs failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/wbr-defects                                                   #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate WBR counts only, no customer data
@router.get(
    "/wbr-defects",
    response_model=DefectsResponse,
    summary="WBR defects per IST week, trailing N weeks (M05.7 / SQL-F)",
    dependencies=[Depends(require_internal_key)],
)
def get_wbr_defects(
    ctx: AccessContext = Depends(get_ctx),
    week_offset: int = Query(0, description="anchor week offset, <=0"),
    weeks: int = Query(6, ge=1, le=26, description="trailing weeks (1..26)"),
) -> DefectsResponse:
    """Weekly defect counts (complaints minus 'Not A Complaint' family)."""
    endpoint = "wbr-defects"
    t0 = time.monotonic()
    try:
        # Anchor end at the IST week-end of week_offset; start = anchor - (weeks-1)*7d.
        _, until = _ist_week_bounds(week_offset)
        start_anchor, _ = _ist_week_bounds(week_offset - (weeks - 1))
        since = start_anchor

        sql = """
            SELECT (date_trunc('week',
                       (received_at AT TIME ZONE 'Asia/Kolkata')::timestamp
                   )::date) AS week_start_ist,
                   COUNT(*) AS defects
            FROM voc_complaints.case
            WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date
                  BETWEEN %s AND %s
              AND (voc_category IS NULL
                   OR voc_category != ALL(%s::text[]))
            GROUP BY week_start_ist
            ORDER BY week_start_ist DESC
            LIMIT %s
        """
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (since, until, list(DPMO_EXCLUDE), weeks))
                rows = cur.fetchall()

        out_rows = [DefectWeekRow(week_start_ist=r[0], defects=int(r[1])) for r in rows]
        resp = DefectsResponse(
            rows=out_rows,
            window=WeekWindow(
                since_ist=since,
                until_ist=until,
                week_offset=week_offset,
                weeks=weeks,
            ),
            count=len(out_rows),
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("s9_defects_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"wbr-defects failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(time.monotonic() - t0)


__all__ = ["router", "_ist_today", "_ist_week_bounds"]
