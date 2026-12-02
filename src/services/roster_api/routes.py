"""roster_api /v1/* read endpoints. X-Internal-Key gated."""

from __future__ import annotations

from datetime import date as date_type
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from src.services.roster_api.deps import pg_conn, require_internal_key

router = APIRouter(prefix="/v1", tags=["roster"])


def _row_to_dict(cur, row) -> dict[str, Any]:
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


COLS = """
    calendar_date, specialist_id, is_off, hub_id, hub_name, city_code,
    shift_tags, task_count, is_pte, synced_at
"""


# pii-mask: not-applicable — FieldSpecialist roster/shift data - employee data, not customer PII
@router.get(
    "/specialist/{specialist_id}/current",
    summary="Most-recent roster row for an FieldSpecialist",
    dependencies=[Depends(require_internal_key)],
)
async def specialist_current(specialist_id: int) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {COLS} FROM roster.current WHERE specialist_id = %s",
                (specialist_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"specialist_id {specialist_id} not in roster (never routed)")
            return _row_to_dict(cur, row)


# pii-mask: not-applicable — FieldSpecialist roster/shift data - employee data, not customer PII
@router.get(
    "/specialist/{specialist_id}/history",
    summary="Daily roster history for an FieldSpecialist",
    dependencies=[Depends(require_internal_key)],
)
async def specialist_history(
    specialist_id: int,
    days: int = Query(30, ge=1, le=365),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {COLS} FROM roster.daily
                 WHERE specialist_id = %s
                   AND calendar_date >= CURRENT_DATE - %s
                 ORDER BY calendar_date DESC
                """,
                (specialist_id, days),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"specialist_id": specialist_id, "days": days, "count": len(rows), "history": rows}


# pii-mask: not-applicable — FieldSpecialist roster/shift data - employee data, not customer PII
@router.get(
    "/by-hub/{hub_id}",
    summary="Roster snapshot for a hub on a date (defaults to most-recent)",
    dependencies=[Depends(require_internal_key)],
)
async def by_hub(
    hub_id: int,
    date: Optional[date_type] = Query(None),
) -> dict[str, Any]:
    if date is None:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT MAX(calendar_date) FROM roster.daily WHERE hub_id = %s", (hub_id,))
                date = cur.fetchone()[0]
        if date is None:
            raise HTTPException(status_code=404, detail=f"hub_id {hub_id} has no roster rows")
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {COLS} FROM roster.daily
                 WHERE hub_id = %s AND calendar_date = %s
                 ORDER BY is_off, specialist_id
                """,
                (hub_id, date),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"hub_id": hub_id, "date": str(date), "count": len(rows), "roster": rows}


# pii-mask: not-applicable — FieldSpecialist roster/shift data - employee data, not customer PII
@router.get(
    "/by-date/{date}",
    summary="Full roster for a specific date",
    dependencies=[Depends(require_internal_key)],
)
async def by_date(date: date_type) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {COLS} FROM roster.daily
                 WHERE calendar_date = %s
                 ORDER BY hub_id, specialist_id
                """,
                (date,),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"date": str(date), "count": len(rows), "roster": rows}


# pii-mask: not-applicable — FieldSpecialist roster/shift data - employee data, not customer PII
@router.get(
    "/derosters",
    summary="Active-identity FieldSpecialist not rostered for N+ days",
    dependencies=[Depends(require_internal_key)],
)
async def derosters(
    days: int = Query(30, ge=3, le=180, description="threshold; default 30"),
) -> dict[str, Any]:
    """
    Derostered = present in specialist_360.identity (status=active) but no
    roster.daily row in last `days`. Excludes FieldSpecialist who have NEVER been
    rostered (HMOs, runners, lab staff — not in field-routing pool).
    """
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                  ia.specialist_id, ia.name_canonical, ia.emp_id, ia.persona_raw,
                  lr.last_date AS last_rostered_date,
                  (CURRENT_DATE - lr.last_date) AS days_since
                FROM specialist_360.identity ia
                JOIN (
                  SELECT specialist_id, MAX(calendar_date) AS last_date
                    FROM roster.daily GROUP BY 1
                ) lr ON lr.specialist_id = ia.specialist_id
                WHERE ia.status='active' AND ia.is_deleted=FALSE
                  AND lr.last_date < CURRENT_DATE - %s
                ORDER BY lr.last_date DESC, ia.specialist_id
                """,
                (days,),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"threshold_days": days, "count": len(rows), "derosters": rows}


# pii-mask: not-applicable — FieldSpecialist roster/shift data - employee data, not customer PII
@router.get(
    "/stats/by-date",
    summary="Daily roster stats (count rostered, is_off, avg task_count)",
    dependencies=[Depends(require_internal_key)],
)
async def stats_by_date(days: int = Query(30, ge=1, le=180)) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT calendar_date,
                       COUNT(*) AS rostered_total,
                       COUNT(*) FILTER (WHERE is_off=TRUE) AS off_count,
                       COUNT(*) FILTER (WHERE is_off=FALSE) AS working_count,
                       ROUND(AVG(task_count)::numeric, 1) AS avg_task_count
                  FROM roster.daily
                 WHERE calendar_date >= CURRENT_DATE - %s
                 GROUP BY 1 ORDER BY 1 DESC
                """,
                (days,),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"days": days, "count": len(rows), "by_date": rows}
