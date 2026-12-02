"""V2-SHELL context and data-as-of routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from src.services.people_api.deps import AccessContext, get_ctx, pg_conn
from src.shared.auth_gate import require_tier

router = APIRouter(
    prefix="/v1/people/shell",
    tags=["shell"],
    dependencies=[Depends(get_ctx), Depends(require_tier("org_viewer"))],
)

LM_DESIGNATIONS = {"DES_626", "DES_231"}
CITY_HEAD_DESIGNATIONS = {"DES_379", "DES_632", "DES_837"}
TRAINING_DESIGNATIONS = {"DES_626", "DES_231", "DES_379", "DES_632", "DES_837"}

CURRENT_BUILD_RUN_STATES = (3110, 3120, 3130, 3140)
DEGRADED_BUILD_RUN_STATES = {3130, 3140}


def _scope_options(city: str | None, hub_count: int) -> list[dict[str, Any]]:
    return [
        {"value": "national", "label": "Scope: National", "state": 3220, "disabled_reason": None},
        {
            "value": "city",
            "label": f"Scope: {city} (your city)" if city else "Scope: your city",
            "state": 3220,
            "disabled_reason": None if city else "No personal city is linked; National remains available",
        },
        {
            "value": "hubs",
            "label": f"Scope: your {hub_count} hubs" if hub_count else "Scope: your hubs",
            "state": 3220,
            "hub_count": hub_count,
            "disabled_reason": None if hub_count else "No personal hubs are linked; National remains available",
        },
    ]


def _role_label(designation: str | None, chain: set[str]) -> str | None:
    if designation in CITY_HEAD_DESIGNATIONS or chain & CITY_HEAD_DESIGNATIONS:
        return "City head"
    if designation in LM_DESIGNATIONS or chain & LM_DESIGNATIONS:
        return "Logistic Manager"
    if designation in TRAINING_DESIGNATIONS:
        return "Training lead"
    return None


def _unlinked_context(
    email: str, name: str | None = None, specialist_id: int | None = None, tier: str | None = None
) -> dict[str, Any]:
    return {
        "identity": {"email": email, "name": name, "role_label": None, "specialist_id": specialist_id, "tier": tier},
        "scope": {"options": _scope_options(None, 0), "resolution": "national", "default": "national", "city": None},
        "landing": {"route": "#specialist", "scope": "national"},
        "no_scope_message": None,
    }


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.get("/context", summary="V2 shell context")
def get_shell_context(ctx: AccessContext = Depends(get_ctx)) -> dict[str, Any]:
    email = ctx.email
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT person_id, first_name, last_name, designation_code, specialist_id
                  FROM people.employee
                 WHERE company_email = lower(%s)
                 LIMIT 1
                """,
                (email,),
            )
            row = cur.fetchone()
            if row is None:
                return _unlinked_context(email, tier=ctx.tier)
            person_id, first, last, designation, specialist_id = row
            name = " ".join(p for p in (first, last) if p) or None

            hub_count = 0
            hub_city = None
            if specialist_id is not None:
                cur.execute(
                    """
                    SELECT h.hub_id, h.hub_name, c.city_code
                      FROM hub_org.hub h
                      JOIN hub_org.city c ON c.city_code = h.city_code
                     WHERE h.hmo_specialist_id = %s AND h.is_active
                    """,
                    (specialist_id,),
                )
                hubs = cur.fetchall()
                hub_count = len(hubs)
                if hubs:
                    hub_city = hubs[0][2]

            cur.execute(
                """
                SELECT DISTINCT e_mgr.designation_code
                  FROM people.hierarchy_v h1
                  JOIN people.employee e_mgr ON e_mgr.person_id = h1.manager_person_id
                  LEFT JOIN people.hierarchy_v h2 ON h2.person_id = h1.manager_person_id
                  LEFT JOIN people.employee e_gm ON e_gm.person_id = h2.manager_person_id
                  JOIN people.employee e_hmo ON e_hmo.person_id = h1.person_id
                  JOIN hub_org.hub h ON h.hmo_specialist_id = e_hmo.specialist_id
                 WHERE e_mgr.person_id = %s OR e_gm.person_id = %s
                """,
                (person_id, person_id),
            )
            chain = {r[0] for r in cur.fetchall()}

    role_label = _role_label(designation, chain)
    # Nationwide reads are available to every signed-in user. Personal scope
    # metadata supplies optional filters, never a read-access boundary.

    return {
        # GOV-3 needs the caller's TIER, not just the display role_label: the v2
        # rail gates the governance group on rank. Additive field.
        "identity": {"email": email, "name": name, "role_label": role_label, "specialist_id": specialist_id, "tier": ctx.tier},
        "scope": {
            "options": _scope_options(hub_city, hub_count),
            "resolution": "national",
            "default": "national",
            "city": hub_city,
        },
        "landing": {"route": "#specialist", "scope": "national"},
        "no_scope_message": None,
    }


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.get("/as-of", summary="V2 shell data-as-of stamp")
def get_shell_as_of(ctx: AccessContext = Depends(get_ctx)) -> dict[str, Any]:
    _ = ctx
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT run_id, state_code, ended_at
                      FROM specialist_wbr.build_run
                     WHERE status = 'succeeded'
                       AND state_code = ANY(%s)
                     ORDER BY ended_at DESC
                     LIMIT 1
                    """,
                    (list(CURRENT_BUILD_RUN_STATES),),
                )
                row = cur.fetchone()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=503,
            detail={"message": "build run not wired", "blocked_on": ["specialist_wbr.build_run"], "error": str(exc)[:160]},
        ) from exc
    if row is None:
        raise HTTPException(
            status_code=503, detail={"message": "build run not wired", "blocked_on": ["specialist_wbr.build_run"]}
        )
    run_id, state_code, ended_at = row
    return {
        "as_of": ended_at.isoformat() if ended_at else None,
        "build_run_state": state_code,
        "run_id": str(run_id),
        "degraded": state_code in DEGRADED_BUILD_RUN_STATES,
    }
