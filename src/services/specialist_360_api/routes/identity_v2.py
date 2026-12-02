"""M4 — /v2/identity routes backed by specialist_360.identity schema.

Additive: legacy /v1/* routes (reading specialist.master) remain untouched until
M9 composition layer ships. Cutover documented in
docs/plans/specialist_360-identity-spec.md §9.

All /v2/* routes gated by verify_internal_key (mirrors /v1).
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from src.services.specialist_360_api import pool as pool_module
from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.photo_store import apply_photo_overrides

router = APIRouter(prefix="/v2/identity", tags=["identity_v2"])


IDENTITY_COLS = (
    "specialist_id, emp_id, name_canonical, name_variants, "
    # PII-A 2026-05-14: strip raw mobile_number + dob from default response.
    # Expose masked surrogates only. To get full mobile/dob, callers must
    # POST /v1/specialist/{id}/reveal-pii with field=phone or field=dob (role-gated
    # + audit-logged via audit.log_reveal). Closes PII-audit finding §5.1.
    "RIGHT(mobile_number, 4) AS mobile_last4, "
    "photo_url, "
    "EXTRACT(YEAR FROM dob)::int AS dob_year, "
    "doj, leaver_date, is_part_time, persona_raw, "
    "status, is_deleted, "
    "snowflake_synced_at, created_at, updated_at, "
    # Computed: tenure_days = days served (leaver_date if set, else today) - doj
    "CASE WHEN doj IS NULL THEN NULL "
    "     ELSE (COALESCE(leaver_date, CURRENT_DATE) - doj)::int END AS tenure_days"
)


@router.get(
    "/_stats",
    summary="Identity counts by status",
    dependencies=[Depends(verify_internal_key)],
)
async def identity_stats() -> dict[str, Any]:
    async with pool_module.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT
              COUNT(*) FILTER (WHERE status='active' AND is_deleted = FALSE) AS active,
              COUNT(*) FILTER (WHERE status='inactive' OR is_deleted = TRUE) AS inactive,
              COUNT(*) AS total,
              COUNT(*) FILTER (WHERE created_at > NOW() - INTERVAL '30 days') AS new_30d,
              MAX(updated_at) AS most_recent_update,
              MAX(snowflake_synced_at) AS most_recent_sf_sync
              FROM specialist_360.identity
            """
        )
    return dict(row)


@router.get(
    "/by-emp/{emp_id}",
    summary="Get identity by HR emp_id",
    dependencies=[Depends(verify_internal_key)],
)
async def get_by_emp(emp_id: str) -> dict[str, Any]:
    async with pool_module.acquire() as conn:
        row = await conn.fetchrow(
            f"SELECT {IDENTITY_COLS} FROM specialist_360.identity WHERE emp_id = $1 LIMIT 1",
            emp_id,
        )
        identity = (await apply_photo_overrides(conn, [row]))[0] if row else None
    if not row:
        raise HTTPException(status_code=404, detail=f"emp_id {emp_id} not found")
    return identity


@router.get(
    "/{specialist_id}/history",
    summary="Identity change log (SCD2)",
    dependencies=[Depends(verify_internal_key)],
)
async def identity_history(
    specialist_id: int,
    limit: int = Query(200, ge=1, le=2000),
) -> dict[str, Any]:
    async with pool_module.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT history_id, specialist_id, field_changed, old_value, new_value,
                   changed_at, source
              FROM specialist_360.identity_history
             WHERE specialist_id = $1
             ORDER BY changed_at DESC
             LIMIT $2
            """,
            specialist_id,
            limit,
        )
    return {"specialist_id": specialist_id, "count": len(rows), "history": [dict(r) for r in rows]}


@router.get(
    "/{specialist_id}",
    summary="Get identity by specialist_id",
    dependencies=[Depends(verify_internal_key)],
)
async def get_identity(specialist_id: int) -> dict[str, Any]:
    async with pool_module.acquire() as conn:
        row = await conn.fetchrow(
            f"SELECT {IDENTITY_COLS} FROM specialist_360.identity WHERE specialist_id = $1",
            specialist_id,
        )
        identity = (await apply_photo_overrides(conn, [row]))[0] if row else None
    if not row:
        raise HTTPException(status_code=404, detail=f"specialist_id {specialist_id} not found")
    return identity


VALID_STATUS = {"active", "inactive", "unknown"}


@router.get(
    "",
    summary="Search/list identity rows",
    dependencies=[Depends(verify_internal_key)],
)
async def list_identity(
    name: Optional[str] = Query(None, description="case-insensitive name_canonical prefix"),
    status: Optional[str] = Query(None),
    include_deleted: bool = Query(False),
    limit: int = Query(50, ge=1, le=500),
) -> dict[str, Any]:
    if status is not None and status not in VALID_STATUS:
        raise HTTPException(status_code=400, detail=f"status must be one of {sorted(VALID_STATUS)}")
    sql_parts = [f"SELECT {IDENTITY_COLS} FROM specialist_360.identity WHERE 1=1"]
    params: list[Any] = []
    n = 1
    if not include_deleted:
        sql_parts.append("AND is_deleted = FALSE")
    if status:
        sql_parts.append(f"AND status = ${n}")
        params.append(status)
        n += 1
    if name:
        sql_parts.append(f"AND name_canonical ILIKE ${n}")
        params.append(f"{name}%")
        n += 1
    sql_parts.append(f"ORDER BY name_canonical LIMIT ${n}")
    params.append(limit)
    sql = "\n".join(sql_parts)
    async with pool_module.acquire() as conn:
        rows = await conn.fetch(sql, *params)
        identities = await apply_photo_overrides(conn, rows)
    return {"count": len(identities), "identities": identities}
