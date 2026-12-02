"""penalty_api routes — /v1/* read endpoints.

All /v1/* gated by X-Internal-Key. Read-only over penalty.* tables.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from src.services.penalty_api.deps import pg_conn, require_internal_key

router = APIRouter(prefix="/v1", tags=["penalty"])


def _row_to_dict(cur, row) -> dict[str, Any]:
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


EVENT_COLS = """
    penalty_event_id, specialist_id, penalty_date, category, issue_type, reason,
    points, penalty_rs, request_id, auditor_user_id,
    shift_code, shift_observed_at, extra_remark,
    is_active, source, source_natural_id,
    inserted_at, updated_at
"""


# pii-mask: not-applicable — penalty events are FieldSpecialist-scoped - ids/categories/amounts, no customer fields
@router.get(
    "/specialist/{specialist_id}/penalties",
    summary="List penalties for an FieldSpecialist (windowed)",
    dependencies=[Depends(require_internal_key)],
)
async def by_specialist(
    specialist_id: int,
    date_from: Optional[datetime] = Query(None, alias="from"),
    date_to: Optional[datetime] = Query(None, alias="to"),
    active_only: bool = Query(True),
    limit: int = Query(200, ge=1, le=2000),
) -> dict[str, Any]:
    sql = f"SELECT {EVENT_COLS} FROM penalty.event WHERE specialist_id = %s"
    params: list[Any] = [specialist_id]
    if active_only:
        sql += " AND is_active = TRUE"
    if date_from is not None:
        sql += " AND penalty_date >= %s"
        params.append(date_from.date())
    if date_to is not None:
        sql += " AND penalty_date < %s"
        params.append(date_to.date())
    sql += " ORDER BY penalty_date DESC, penalty_event_id DESC LIMIT %s"
    params.append(limit)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"specialist_id": specialist_id, "count": len(rows), "penalties": rows}


# pii-mask: not-applicable — penalty events are FieldSpecialist-scoped - ids/categories/amounts, no customer fields
@router.get(
    "/specialist/{specialist_id}/summary",
    summary="Penalty aggregates per FieldSpecialist (active vs voided counts + ₹ + points)",
    dependencies=[Depends(require_internal_key)],
)
async def specialist_summary(
    specialist_id: int,
    date_from: Optional[datetime] = Query(None, alias="from"),
    date_to: Optional[datetime] = Query(None, alias="to"),
) -> dict[str, Any]:
    sql = """
        SELECT
          COUNT(*) FILTER (WHERE is_active=TRUE) AS active_count,
          COUNT(*) FILTER (WHERE is_active=FALSE) AS voided_count,
          COALESCE(SUM(penalty_rs) FILTER (WHERE is_active=TRUE), 0) AS active_rs,
          COALESCE(SUM(points) FILTER (WHERE is_active=TRUE), 0) AS active_points,
          COALESCE(SUM(penalty_rs), 0) AS total_rs,
          COALESCE(SUM(points), 0) AS total_points,
          MAX(penalty_date) AS latest_date,
          MIN(penalty_date) AS earliest_date
        FROM penalty.event
        WHERE specialist_id = %s
    """
    params: list[Any] = [specialist_id]
    if date_from is not None:
        sql += " AND penalty_date >= %s"
        params.append(date_from.date())
    if date_to is not None:
        sql += " AND penalty_date < %s"
        params.append(date_to.date())
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            result = _row_to_dict(cur, row)
    result["specialist_id"] = specialist_id
    return result


# pii-mask: not-applicable — penalty events are FieldSpecialist-scoped - ids/categories/amounts, no customer fields
@router.get(
    "/event/{penalty_event_id}",
    summary="Single penalty event detail",
    dependencies=[Depends(require_internal_key)],
)
async def get_event(penalty_event_id: int) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {EVENT_COLS} FROM penalty.event WHERE penalty_event_id = %s",
                (penalty_event_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"penalty_event_id {penalty_event_id} not found")
            return _row_to_dict(cur, row)


# pii-mask: not-applicable — penalty events are FieldSpecialist-scoped - ids/categories/amounts, no customer fields
@router.get(
    "/stats/by-category",
    summary="Active counts + ₹ by category",
    dependencies=[Depends(require_internal_key)],
)
async def stats_by_category(
    date_from: Optional[datetime] = Query(None, alias="from"),
    date_to: Optional[datetime] = Query(None, alias="to"),
) -> dict[str, Any]:
    sql = """
        SELECT category,
               COUNT(*) FILTER (WHERE is_active=TRUE) AS active_count,
               COUNT(*) AS total_count,
               COALESCE(SUM(penalty_rs) FILTER (WHERE is_active=TRUE), 0) AS active_rs,
               COALESCE(SUM(points) FILTER (WHERE is_active=TRUE), 0) AS active_points
          FROM penalty.event
         WHERE 1=1
    """
    params: list[Any] = []
    if date_from is not None:
        sql += " AND penalty_date >= %s"
        params.append(date_from.date())
    if date_to is not None:
        sql += " AND penalty_date < %s"
        params.append(date_to.date())
    sql += " GROUP BY category ORDER BY active_rs DESC"
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"count": len(rows), "by_category": rows}


# pii-mask: not-applicable — penalty events are FieldSpecialist-scoped - ids/categories/amounts, no customer fields
@router.get(
    "/unmatched",
    summary="enrich_unmatched backlog (paginated)",
    dependencies=[Depends(require_internal_key)],
)
async def unmatched(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM penalty.enrich_unmatched")
            total = cur.fetchone()[0]
            cur.execute(
                """
                SELECT *
                  FROM penalty.enrich_unmatched
                 ORDER BY id DESC
                 LIMIT %s OFFSET %s
                """,
                (limit, offset),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"total": total, "count": len(rows), "limit": limit, "offset": offset, "unmatched": rows}
