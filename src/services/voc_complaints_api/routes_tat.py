"""S9 TAT fresh-SQL endpoints — 2 routes on voc-complaints-api (:8019).

Backs S9 Metrics dashboard's WBR Resolution TAT card via live SQL over
freshdesk_voc.ticket (M6, mig 083).

Routes:
  GET /v1/metrics/tat?weeks=6                                  (M11 / SQL-W)
  GET /v1/metrics/tat/by-agent?weeks=4&page=1&page_size=50     (M11 / SQL-W2)

Source: freshdesk_voc.ticket (mig 083 — fd_created_at, fd_resolved_at,
status_label generated column). SLA threshold = 24h wall-clock (v1
parity with voc-dashboard). Business-hours TAT is v1.1.

Spec: docs/plans/s9-fresh-sql-endpoints-spec.md §3.11-3.12.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from prometheus_client import Counter, Histogram

from src.services.voc_complaints_api.deps import (
    get_ctx,
    pg_conn,
    require_internal_key,
)
from src.services.voc_complaints_api.routes_wbr import _ist_today
from src.services.voc_complaints_api.schemas_s9 import (
    TatByAgentResponse,
    TatByAgentRow,
    TatResponse,
    TatWeekRow,
    WeekWindow,
)
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/v1/metrics", tags=["s9_tat"])
logger = logging.getLogger("voc-complaints-api.s9.tat")


REQ_COUNTER = Counter(
    "voc_complaints_api_s9_tat_requests_total",
    "S9 TAT endpoint request count by route + status",
    ["endpoint", "status"],
)
REQ_LATENCY = Histogram(
    "voc_complaints_api_s9_tat_request_latency_seconds",
    "S9 TAT endpoint latency seconds by route",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/tat — P50/P90 weekly TAT (M11 / SQL-W)                        #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate TAT percentiles only, no customer data
@router.get(
    "/tat",
    response_model=TatResponse,
    summary="Resolution TAT P50/P90 weekly, trailing N IST weeks (M11 / SQL-W)",
    dependencies=[Depends(require_internal_key)],
)
def get_tat_weekly(
    ctx: AccessContext = Depends(get_ctx),
    weeks: int = Query(6, ge=1, le=26, description="trailing weeks"),
) -> TatResponse:
    """P50 / P90 resolution hours + 24h SLA% per IST week."""
    endpoint = "tat-weekly"
    t0 = time.monotonic()
    try:
        today_ist = _ist_today()
        since = today_ist - timedelta(days=weeks * 7)
        until = today_ist

        sql = """
            WITH resolved AS (
                SELECT
                    (date_trunc('week',
                        (fd_created_at AT TIME ZONE 'Asia/Kolkata')::timestamp
                    )::date) AS week_start_ist,
                    EXTRACT(EPOCH FROM (fd_resolved_at - fd_created_at)) / 3600.0
                        AS resolution_hours
                FROM freshdesk_voc.ticket
                WHERE fd_resolved_at IS NOT NULL
                  AND status_label IN ('Resolved', 'Closed')
                  AND (fd_created_at AT TIME ZONE 'Asia/Kolkata')::date
                      BETWEEN %s AND %s
            )
            SELECT week_start_ist,
                   COUNT(*)::int AS resolved_count,
                   percentile_cont(0.50) WITHIN GROUP (ORDER BY resolution_hours)
                       AS p50_hours,
                   percentile_cont(0.90) WITHIN GROUP (ORDER BY resolution_hours)
                       AS p90_hours,
                   AVG(CASE WHEN resolution_hours <= 24 THEN 1.0 ELSE 0.0 END) * 100
                       AS sla_pct_24h
            FROM resolved
            GROUP BY week_start_ist
            ORDER BY week_start_ist DESC
            LIMIT %s
        """
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (since, until, weeks))
                rows = cur.fetchall()

        out_rows = [
            TatWeekRow(
                week_start_ist=r[0],
                resolved_count=int(r[1]),
                p50_hours=float(r[2]) if r[2] is not None else None,
                p90_hours=float(r[3]) if r[3] is not None else None,
                sla_pct_24h=float(r[4]) if r[4] is not None else None,
            )
            for r in rows
        ]
        resp = TatResponse(
            rows=out_rows,
            window=WeekWindow(since_ist=since, until_ist=until, weeks=weeks),
            count=len(out_rows),
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("s9_tat_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"tat failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/tat/by-agent — per-agent SLA leaderboard (M11 / SQL-W2)       #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — per-agent TAT aggregates - employee names, not customer PII
@router.get(
    "/tat/by-agent",
    response_model=TatByAgentResponse,
    summary="Per-agent SLA leaderboard (M11 / SQL-W2)",
    dependencies=[Depends(require_internal_key)],
)
def get_tat_by_agent(
    ctx: AccessContext = Depends(get_ctx),
    weeks: int = Query(4, ge=1, le=12, description="trailing weeks"),
    page: int = Query(1, ge=1, description="page (1-indexed)"),
    page_size: int = Query(50, ge=1, le=100, description="page size (1..100)"),
) -> TatByAgentResponse:
    """Per-agent P50/P90 + 24h SLA% over trailing N weeks. Paginated.

    Note: assigned_agent_name is ORG-internal employee name, not customer PII
    (per feedback_hmo_email_not_pii.md). Safe to ship in response.
    """
    endpoint = "tat-by-agent"
    t0 = time.monotonic()
    try:
        today_ist = _ist_today()
        since = today_ist - timedelta(days=weeks * 7)
        until = today_ist
        offset = (page - 1) * page_size

        sql = """
            SELECT assigned_agent_name,
                   COUNT(*) FILTER (WHERE fd_resolved_at IS NOT NULL)::int
                       AS resolved_count,
                   percentile_cont(0.50) WITHIN GROUP (
                       ORDER BY EXTRACT(EPOCH FROM (fd_resolved_at - fd_created_at)) / 3600.0
                   ) FILTER (WHERE fd_resolved_at IS NOT NULL) AS p50_hours,
                   percentile_cont(0.90) WITHIN GROUP (
                       ORDER BY EXTRACT(EPOCH FROM (fd_resolved_at - fd_created_at)) / 3600.0
                   ) FILTER (WHERE fd_resolved_at IS NOT NULL) AS p90_hours,
                   AVG(CASE
                       WHEN fd_resolved_at IS NULL THEN NULL
                       WHEN EXTRACT(EPOCH FROM (fd_resolved_at - fd_created_at)) / 3600.0 <= 24 THEN 1.0
                       ELSE 0.0
                   END) * 100 AS sla_pct_24h
            FROM freshdesk_voc.ticket
            WHERE (fd_created_at AT TIME ZONE 'Asia/Kolkata')::date BETWEEN %s AND %s
              AND status_label IN ('Resolved', 'Closed')
              AND assigned_agent_name IS NOT NULL
              AND assigned_agent_name != ''
              AND assigned_agent_name NOT IN ('Unassigned', 'unassigned')
            GROUP BY assigned_agent_name
            ORDER BY resolved_count DESC, sla_pct_24h ASC NULLS LAST
            LIMIT %s OFFSET %s
        """
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (since, until, page_size, offset))
                rows = cur.fetchall()

        out_rows = [
            TatByAgentRow(
                assigned_agent_name=r[0],
                resolved_count=int(r[1]),
                p50_hours=float(r[2]) if r[2] is not None else None,
                p90_hours=float(r[3]) if r[3] is not None else None,
                sla_pct_24h=float(r[4]) if r[4] is not None else None,
            )
            for r in rows
        ]
        resp = TatByAgentResponse(
            rows=out_rows,
            window=WeekWindow(since_ist=since, until_ist=until, weeks=weeks),
            page=page,
            page_size=page_size,
            count=len(out_rows),
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("s9_tat_by_agent_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"tat/by-agent failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(time.monotonic() - t0)


__all__ = ["router"]
