# guard:snowflake-alias ignore
# Justification: This file does NO Snowflake queries — all SQL is local
# Postgres (asyncpg against `specialist.master`, `workbench.capa_ticket`).
# Snowflake schema references appear only in TODO comments (lines 225, 286)
# documenting a v2 enhancement. Audited 2026-05-12 (task #7).

"""
Case-page consumer routes for specialist-360-api.

Endpoints consumed by the VoC workbench case page (screens §10b/10c/10d).
Split from routes/specialist.py per the >850 LOC rule.

Routes:
  GET /v1/specialist/{id}/peer-percentile — §10b: specialist.peer_percentile_30d MV (local)
  GET /v1/specialist/{id}/prior-capas     — §10c: workbench.capa_ticket (paginated)
  GET /v1/specialist/{id}/hub-context     — §10d: specialist.master hub join (local PG)

Design lock (Mohan 2026-05-12): peer-percentile compute is INTERNAL to this
service. Other services (case-page, workbench, future leaderboard) consume
via this endpoint — no Snowflake passthrough, no voc-orchestrator proxy.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.cache import get_cached, set_cached
from src.services.specialist_360_api.deps import get_db

router = APIRouter(tags=["specialist-case-page"])

_PEER_PERCENTILE_CACHE_TTL = 3600  # 1h — mat view refreshes nightly anyway

_CAPA_PAGE_SIZE_DEFAULT = 20
_CAPA_PAGE_SIZE_MAX = 100
_CAPA_STATUS_ALLOWED = frozenset({"issued", "acknowledged", "disputed", "upheld", "overturned", "closed"})


# --------------------------------------------------------------------------- #
# GET /v1/specialist/{id}/peer-percentile — case-page §10b                          #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/specialist/{specialist_id}/peer-percentile",
    summary="Peer percentile vs city cohort (case-page §10b)",
    dependencies=[Depends(verify_internal_key)],
)
async def get_specialist_peer_percentile(
    specialist_id: int,
    conn: Any = Depends(get_db),
) -> JSONResponse:
    """
    Return peer-percentile rank vs active city cohort (last 30 days).

    Data source: `specialist.peer_percentile_30d` materialized view (migration 034).
    Compute is INTERNAL — no Snowflake call, no voc-orchestrator proxy.
    MV refreshed nightly 04:35 IST. Result cached 1h.

    Window is fixed at 30 days per locked HLD §5.10 (the case-page §10b strip
    surfaces rolling_nps, late_arrivals_30d, penalty_events_30d at 30-day grain).

    404 when FieldSpecialist absent from MV (inactive/deleted OR no activity in 30d).

    Per docs/plans/specialist-360-service.md §11 + Mohan 2026-05-12.
    """
    cache_key = f"specialist:peer_percentile_30d:{specialist_id}"
    cached = await get_cached(cache_key)
    if cached is not None:
        return JSONResponse(status_code=200, content=cached)

    row = await conn.fetchrow(
        """
        SELECT
            specialist_id, city_code,
            rolling_nps, late_arrivals_30d, penalty_events_30d,
            nps_pctile, late_pctile, pen_pctile,
            cohort_size, refreshed_at
        FROM specialist.peer_percentile_30d
        WHERE specialist_id = $1
        """,
        specialist_id,
    )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"FieldSpecialist {specialist_id} not in peer_percentile_30d " "(inactive, deleted, or no activity in last 30d)."
            ),
        )

    refreshed_at = row["refreshed_at"]
    payload = {
        "specialist_id": row["specialist_id"],
        "city_code": row["city_code"],
        "cohort_size": row["cohort_size"],
        "window_days": 30,
        "metrics": {
            "rolling_nps": float(row["rolling_nps"]) if row["rolling_nps"] is not None else None,
            "late_arrivals_30d": row["late_arrivals_30d"],
            "penalty_events_30d": row["penalty_events_30d"],
        },
        "percentiles": {
            # nps: 1.0 = highest NPS in cohort (best). late + pen: 0.0 = lowest count (best).
            "nps_pctile": float(row["nps_pctile"]) if row["nps_pctile"] is not None else None,
            "late_pctile": float(row["late_pctile"]) if row["late_pctile"] is not None else None,
            "pen_pctile": float(row["pen_pctile"]) if row["pen_pctile"] is not None else None,
        },
        "refreshed_at": refreshed_at.isoformat() if refreshed_at else None,
    }
    await set_cached(cache_key, payload, ttl_seconds=_PEER_PERCENTILE_CACHE_TTL)
    return JSONResponse(status_code=200, content=payload)


# --------------------------------------------------------------------------- #
# GET /v1/specialist/{id}/prior-capas — case-page §10c                              #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/specialist/{specialist_id}/prior-capas",
    summary="Prior CAPA tickets for one FieldSpecialist (case-page §10c)",
    dependencies=[Depends(verify_internal_key)],
)
async def get_specialist_prior_capas(
    specialist_id: int,
    status: Optional[str] = Query(
        default=None,
        description="Filter by status: issued|acknowledged|disputed|upheld|overturned|closed",
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=_CAPA_PAGE_SIZE_DEFAULT, ge=1, le=_CAPA_PAGE_SIZE_MAX),
    conn: Any = Depends(get_db),
) -> JSONResponse:
    """
    Return paginated CAPA tickets for one FieldSpecialist from workbench.capa_ticket.

    Each result row includes capa_id, status, issued_at, and capa_category
    (used as the summary line in the case-page §10c tile).

    status filter is validated against the capa_ticket CHECK constraint allowlist.
    Unrecognised status values return 422.

    Per migration 021_capa_ticket.sql + case-page design §10c.
    """
    if status is not None and status not in _CAPA_STATUS_ALLOWED:
        raise HTTPException(
            status_code=422,
            detail=(f"Invalid status '{status}'. " f"Must be one of: {sorted(_CAPA_STATUS_ALLOWED)}"),
        )

    offset = (page - 1) * page_size
    params: list[Any] = [specialist_id]
    where = "WHERE specialist_id = $1"
    if status:
        params.append(status)
        where += f" AND status = ${len(params)}"

    count_row = await conn.fetchrow(
        f"SELECT COUNT(*) AS n FROM workbench.capa_ticket {where}",  # noqa: S608
        *params,
    )
    total = count_row["n"] if count_row else 0

    params.extend([page_size, offset])
    rows = await conn.fetch(
        f"""
        SELECT capa_id, specialist_id, status, issued_at,
               capa_category, capa_subcategory, is_fatal, capa_severity
        FROM workbench.capa_ticket
        {where}
        ORDER BY issued_at DESC
        LIMIT ${len(params) - 1} OFFSET ${len(params)}
        """,  # noqa: S608
        *params,
    )

    results = [
        {
            "capa_id": r["capa_id"],
            "specialist_id": r["specialist_id"],
            "status": r["status"],
            "issued_at": r["issued_at"].isoformat() if r["issued_at"] else None,
            "summary": r["capa_category"] or "",
            "capa_subcategory": r["capa_subcategory"],
            "is_fatal": r["is_fatal"],
            "capa_severity": r["capa_severity"],
        }
        for r in rows
    ]

    return JSONResponse(
        status_code=200,
        content={
            "specialist_id": specialist_id,
            "count": total,
            "page": page,
            "page_size": page_size,
            "results": results,
        },
    )


# --------------------------------------------------------------------------- #
# GET /v1/specialist/{id}/hub-context — case-page §10d                              #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/specialist/{specialist_id}/hub-context",
    summary="Hub context for one FieldSpecialist: manager, peer counts (case-page §10d)",
    dependencies=[Depends(verify_internal_key)],
)
async def get_specialist_hub_context(
    specialist_id: int,
    conn: Any = Depends(get_db),
) -> JSONResponse:
    """
    Return hub membership context for one FieldSpecialist from specialist.master.

    v1: local Postgres only — no Snowflake call.
    TODO v2: add hub_nps_avg_30d, hub_vpp_pct_30d from Snowflake GOLD.LOGISTICS
    cohort query (same approach as peer_percentile).

    Raises 404 if FieldSpecialist not found or hub_id is NULL (no hub assigned yet).
    Returns hub manager fields (hmo_emp_id / hmo_name / hmo_email) + active /
    rostered peer counts for the same hub_id.

    PII scope note (2026-05-14): `hmo_email` is internal-employee business
    contact info (hub-manager ORG email), NOT customer PII. It is exposed in
    full to VOC associates so they can contact the manager about a case.
    See `memory/feedback_hmo_email_not_pii.md` for the scope rule.

    Per 002_specialist_schema.sql + case-page design §10d.
    """
    row = await conn.fetchrow(
        """
        SELECT specialist_id, hub_id, hub_name, city_code,
               hmo_emp_id, hmo_name, hmo_email
        FROM specialist.master
        WHERE specialist_id = $1
          AND is_deleted = FALSE
        """,
        specialist_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"FieldSpecialist {specialist_id} not found.")

    hub_id = row["hub_id"]
    if hub_id is None:
        raise HTTPException(
            status_code=404,
            detail=f"FieldSpecialist {specialist_id} has no hub assigned (hub_id is NULL).",
        )

    count_row = await conn.fetchrow(
        """
        SELECT
            COUNT(*) FILTER (
                WHERE is_deleted = FALSE AND status = 'active'
            )                                                                    AS active_count,
            COUNT(*) FILTER (
                WHERE is_deleted = FALSE AND status = 'active'
                      AND is_rostered = TRUE
            )                                                                    AS rostered_count
        FROM specialist.master
        WHERE hub_id = $1
        """,
        hub_id,
    )
    active_count = count_row["active_count"] if count_row else 0
    rostered_count = count_row["rostered_count"] if count_row else 0

    return JSONResponse(
        status_code=200,
        content={
            "specialist_id": specialist_id,
            "hub_id": hub_id,
            "hub_name": row["hub_name"],
            "city_code": row["city_code"],
            "hub_manager": {
                "emp_id": row["hmo_emp_id"],
                "name": row["hmo_name"],
                "email": row["hmo_email"],
            },
            "hub_peer_count_active": active_count,
            "hub_peer_count_rostered": rostered_count,
            # TODO v2: hub_nps_avg_30d, hub_vpp_pct_30d (Snowflake GOLD.LOGISTICS)
        },
    )
