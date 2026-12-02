"""audit_api routes — /v1/* read endpoints over audit.pii_access (M18).

All /v1/* gated by X-Internal-Key. Read-only. Per docs/plans/audit-spec.md §6.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from src.services.audit_api.deps import pg_conn, require_internal_key

router = APIRouter(prefix="/v1", tags=["audit"])


# Column set for /v1/access-log responses — order matches the
# customer_360-api pattern (idiomatic _row_to_dict shape).
_ACCESS_LOG_COLS = """
    audit_id, specialist_id, customer_id, request_id,
    field, accessor, accessor_role,
    request_id_context, batch_request_id, reason,
    accessed_at
"""


def _row_to_dict(cur, row) -> dict[str, Any]:
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


# ----------------------------------------------------------------------------
# GET /v1/access-log — filterable list
# ----------------------------------------------------------------------------


# pii-mask: not-applicable — internal-key-gated audit metadata - field names + ids + accessor, no customer values
@router.get(
    "/access-log",
    summary="List PII-access audit rows (filterable)",
    dependencies=[Depends(require_internal_key)],
)
async def list_access_log(
    days: int = Query(30, ge=1, le=365, description="Lookback window (days)"),
    actor: Optional[str] = Query(None, description="Exact match on accessor email"),
    customer_id: Optional[int] = Query(None, description="Filter by customer_id"),
    request_id: Optional[int] = Query(None, description="Filter by request_id"),
    accessor_role: Optional[str] = Query(None, description="Filter by accessor_role"),
    limit: int = Query(200, ge=1, le=2000),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    sql = f"SELECT {_ACCESS_LOG_COLS} FROM audit.pii_access WHERE accessed_at >= NOW() - INTERVAL '%s days'"
    params: list[Any] = [days]
    if actor is not None:
        sql += " AND accessor = %s"
        params.append(actor)
    if customer_id is not None:
        sql += " AND customer_id = %s"
        params.append(customer_id)
    if request_id is not None:
        sql += " AND request_id = %s"
        params.append(request_id)
    if accessor_role is not None:
        sql += " AND accessor_role = %s"
        params.append(accessor_role)
    sql += " ORDER BY accessed_at DESC, audit_id DESC LIMIT %s OFFSET %s"
    params.extend([limit, offset])

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            cur.execute(
                "SELECT COUNT(*) FROM audit.pii_access WHERE accessed_at >= NOW() - INTERVAL %s",
                (f"{days} days",),
            )
            total = cur.fetchone()[0]
    return {
        "window_days": days,
        "total_in_window": total,
        "count": len(rows),
        "limit": limit,
        "offset": offset,
        "rows": rows,
    }


# ----------------------------------------------------------------------------
# GET /v1/access-log/{access_id} — single row
# ----------------------------------------------------------------------------


# pii-mask: not-applicable — internal-key-gated audit metadata - field names + ids + accessor, no customer values
@router.get(
    "/access-log/{access_id}",
    summary="Single PII-access audit row by audit_id",
    dependencies=[Depends(require_internal_key)],
)
async def get_access_log(access_id: int) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_ACCESS_LOG_COLS} FROM audit.pii_access WHERE audit_id = %s",
                (access_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"audit_id {access_id} not found")
            return _row_to_dict(cur, row)


# ----------------------------------------------------------------------------
# GET /v1/access-log/by-batch/{batch_request_id} — all reveals in a batch
# ----------------------------------------------------------------------------


# pii-mask: not-applicable — internal-key-gated audit metadata - field names + ids + accessor, no customer values
@router.get(
    "/access-log/by-batch/{batch_request_id}",
    summary="All audit rows under a single batch_request_id",
    dependencies=[Depends(require_internal_key)],
)
async def get_access_log_by_batch(batch_request_id: str) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_ACCESS_LOG_COLS} FROM audit.pii_access "
                "WHERE batch_request_id = %s ORDER BY accessed_at ASC, audit_id ASC",
                (batch_request_id,),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {
        "batch_request_id": batch_request_id,
        "count": len(rows),
        "rows": rows,
    }


# ----------------------------------------------------------------------------
# GET /v1/access-log/stats — counts by actor / role / hour
# ----------------------------------------------------------------------------


# pii-mask: not-applicable — aggregate audit access stats only, no customer data
@router.get(
    "/access-log/stats",
    summary="Aggregate counts: by actor, by accessor_role, by hour-of-day",
    dependencies=[Depends(require_internal_key)],
)
async def access_log_stats(
    days: int = Query(30, ge=1, le=365),
    top_n: int = Query(20, ge=1, le=200),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT accessor, COUNT(*) AS n FROM audit.pii_access "
                "WHERE accessed_at >= NOW() - INTERVAL %s GROUP BY accessor "
                "ORDER BY n DESC LIMIT %s",
                (f"{days} days", top_n),
            )
            by_actor = [{"accessor": r[0], "count": r[1]} for r in cur.fetchall()]

            cur.execute(
                "SELECT accessor_role, COUNT(*) AS n FROM audit.pii_access "
                "WHERE accessed_at >= NOW() - INTERVAL %s GROUP BY accessor_role "
                "ORDER BY n DESC",
                (f"{days} days",),
            )
            by_role = [{"accessor_role": r[0], "count": r[1]} for r in cur.fetchall()]

            cur.execute(
                "SELECT EXTRACT(HOUR FROM accessed_at)::int AS hour, COUNT(*) AS n "
                "FROM audit.pii_access WHERE accessed_at >= NOW() - INTERVAL %s "
                "GROUP BY hour ORDER BY hour",
                (f"{days} days",),
            )
            by_hour = [{"hour": r[0], "count": r[1]} for r in cur.fetchall()]

            cur.execute(
                "SELECT COUNT(*) FROM audit.pii_access " "WHERE accessed_at >= NOW() - INTERVAL %s",
                (f"{days} days",),
            )
            total = cur.fetchone()[0]

    return {
        "window_days": days,
        "total": total,
        "by_actor": by_actor,
        "by_role": by_role,
        "by_hour": by_hour,
    }
