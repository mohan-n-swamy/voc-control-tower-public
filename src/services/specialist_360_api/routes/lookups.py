"""
Lookups route for specialist-360-api.

Light-weight dropdown population for E1 leaderboard filters (Mohan ask
2026-05-17): city + hub cascading select. Data source is specialist.master so
the dropdowns naturally reflect *which FieldSpecialist actually exist*; pulling
from hub_org.hub would surface dormant hubs with no roster.

Endpoints:
  GET /v1/lookups/cities         — distinct city_code values
  GET /v1/lookups/hubs?city=BLR  — distinct (hub_id, hub_name) for that city

Both honor the same default gates as the leaderboard:
  status='active' AND is_deleted=FALSE (canonical "active FieldSpecialist" per
  memory/feedback_active_specialist_definition.md).

Auth: X-Internal-Key header (matches sibling routes).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.deps import get_db

router = APIRouter(tags=["lookups"])


@router.get(
    "/v1/lookups/cities",
    summary="Distinct city codes from active FieldSpecialist",
    dependencies=[Depends(verify_internal_key)],
)
async def list_cities(conn: Any = Depends(get_db)) -> dict[str, Any]:
    """Return sorted list of distinct city_code values present in active master."""
    rows = await conn.fetch(
        """
        SELECT DISTINCT city_code
          FROM specialist.master
         WHERE is_deleted = FALSE
           AND status = 'active'
           AND city_code IS NOT NULL
           AND city_code <> ''
         ORDER BY city_code
        """
    )
    cities = [r["city_code"] for r in rows]
    return {"count": len(cities), "cities": cities}


@router.get(
    "/v1/lookups/hubs",
    summary="Distinct hubs (id + name) — optionally filtered by city",
    dependencies=[Depends(verify_internal_key)],
)
async def list_hubs(
    city: str | None = Query(default=None, description="city_code filter (case-insensitive)"),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    """Return distinct (hub_id, hub_name) tuples for the given city.

    Excludes test/sandbox_hub hubs (same exclusion as leaderboard) so the dropdown
    is clean.
    """
    if city:
        rows = await conn.fetch(
            """
            SELECT DISTINCT hub_id, hub_name
              FROM specialist.master
             WHERE is_deleted = FALSE
               AND status = 'active'
               AND UPPER(city_code) = UPPER($1)
               AND hub_id IS NOT NULL
               AND ( hub_name IS NULL
                     OR (hub_name NOT ILIKE '%test%'
                         AND hub_name NOT ILIKE '%sandbox_hub%') )
             ORDER BY hub_name
            """,
            city,
        )
    else:
        rows = await conn.fetch(
            """
            SELECT DISTINCT hub_id, hub_name
              FROM specialist.master
             WHERE is_deleted = FALSE
               AND status = 'active'
               AND hub_id IS NOT NULL
               AND ( hub_name IS NULL
                     OR (hub_name NOT ILIKE '%test%'
                         AND hub_name NOT ILIKE '%sandbox_hub%') )
             ORDER BY hub_name
            """
        )
    hubs = [{"hub_id": r["hub_id"], "hub_name": r["hub_name"]} for r in rows]
    return {"count": len(hubs), "hubs": hubs}
