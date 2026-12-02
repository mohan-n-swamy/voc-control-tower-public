"""M9 — specialist_360 composition layer routes.

Composes per-FieldSpecialist 360 view from M1-M8 atomics: identity + hub_org +
nps.response + penalty.event + request_journey.journey + roster.daily.

All /v2/* routes gated by verify_internal_key (mirrors /v1).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from src.services.specialist_360_api import pool as pool_module
from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.photo_store import apply_photo_overrides

router = APIRouter(prefix="/v2/specialist", tags=["composition_v2"])


# asyncpg maps Python timedelta ↔ Postgres interval natively.
WINDOWS: dict[str, timedelta] = {
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
    "lifetime": timedelta(days=365 * 100),  # effectively unbounded
}


async def _identity_row(conn, specialist_id: int) -> Optional[dict]:
    # F-005 2026-05-19: FieldSpecialist mobile_number + hmo_email REVERSED back to
    # mask-by-default for ALL tiers (including rbac_admin). Pre-fix doctrine
    # was "FieldSpecialist PII = internal, expose freely" (feedback_hmo_email_not_pii.md
    # 2026-05-17) — design audit flagged this as a leak: even admins reading
    # the E2 sidebar saw full phone + personal email with no audit trail.
    # Now: default response ships ONLY masked surrogates; full values via
    # POST /v1/specialist/{id}/reveal-pii (audit.pii_access logged on each call).
    # hmo_email derivation (COALESCE m.hmo_email → user_registry.email per
    # 2026-05-17 B39) lives inside the reveal-pii handler now, not here.
    row = await conn.fetchrow(
        """
        SELECT i.specialist_id, i.emp_id, i.name_canonical, i.name_variants,
               RIGHT(i.mobile_number, 4) AS mobile_last4,
               i.photo_url,
               EXTRACT(YEAR FROM i.dob)::int AS dob_year,
               i.doj, i.leaver_date,
               i.is_part_time, i.persona_raw, i.status, i.is_deleted,
               i.snowflake_synced_at,
               m.hmo_name,
               CASE WHEN i.doj IS NULL THEN NULL
                    ELSE (COALESCE(i.leaver_date, CURRENT_DATE) - i.doj)::int
               END AS tenure_days
          FROM specialist_360.identity i
          LEFT JOIN specialist.master m ON m.specialist_id = i.specialist_id
         WHERE i.specialist_id = $1
        """,
        specialist_id,
    )
    return (await apply_photo_overrides(conn, [row]))[0] if row else None


async def _hub_row(conn, specialist_id: int) -> dict:
    # specialist.master.hub_id is the current assignment (will move to hub_org.membership in future).
    row = await conn.fetchrow(
        """
        SELECT h.hub_id, h.hub_name, h.city_code, h.channel,
               h.hmo_specialist_id,
               (h.hmo_specialist_id = $1) AS is_hmo
          FROM specialist.master m
          JOIN hub_org.hub h ON h.hub_id = m.hub_id
         WHERE m.specialist_id = $1
         LIMIT 1
        """,
        specialist_id,
    )
    if row:
        return dict(row)
    # FieldSpecialist may be HMO of a hub but NOT assigned to that hub on specialist.master
    row = await conn.fetchrow(
        """
        SELECT hub_id, hub_name, city_code, channel, hmo_specialist_id, TRUE AS is_hmo
          FROM hub_org.hub WHERE hmo_specialist_id = $1 AND is_active = TRUE
         LIMIT 1
        """,
        specialist_id,
    )
    return dict(row) if row else {}


async def _roster_current(conn, specialist_id: int) -> dict:
    row = await conn.fetchrow(
        """
        SELECT calendar_date AS last_rostered_date,
               (CURRENT_DATE - calendar_date) AS days_since,
               is_off,
               shift_tags
          FROM roster.current WHERE specialist_id = $1
        """,
        specialist_id,
    )
    return dict(row) if row else {"last_rostered_date": None, "days_since": None, "is_off": None, "shift_tags": None}


async def _prior_employments(conn, specialist_id: int) -> list[dict]:
    """Sibling specialist.master rows under the same person_id (rejoin history).

    Source: specialist.person_link (mig 107, 2026-05-17). Deterministic
    triple-key (mobile_number, LOWER(name_canonical), UPPER(city_code))
    collapses N specialist_ids of the same human into one person_id. Mohan's
    rule — no fuzzy matching.

    Returns [] for singletons (no rejoin history). For multi-specialist
    persons, returns all sibling rows EXCLUDING the current specialist_id,
    ordered by DOJ desc.
    """
    rows = await conn.fetch(
        """
        SELECT m.specialist_id,
               m.emp_id,
               m.name_canonical,
               m.doj,
               m.leaver_date,
               m.hub_id,
               m.hub_name,
               m.city_code,
               m.sub_function,
               m.employment_type,
               m.status
          FROM specialist.person_link pl_self
          JOIN specialist.person_link pl_sib
            ON pl_sib.person_id = pl_self.person_id
           AND pl_sib.specialist_id != pl_self.specialist_id
          JOIN specialist.master m ON m.specialist_id = pl_sib.specialist_id
         WHERE pl_self.specialist_id = $1
         ORDER BY m.doj DESC NULLS LAST, m.specialist_id DESC
        """,
        specialist_id,
    )
    return [dict(r) for r in rows]


async def _nps_stats(conn, specialist_id: int, window_td: timedelta) -> dict:
    # Per-metric gates (canonical WBR): NPS metrics window on completed_at +
    # nps IS NOT NULL; painful/mpp/grooming window on source_created_at with no
    # nps gate (autosaved prick answers are real pain data).
    row = await conn.fetchrow(
        """
        SELECT
          COUNT(*) FILTER (
            WHERE nps IS NOT NULL AND completed_at >= NOW() - $2::interval
          ) AS nps_count,
          ROUND(AVG(nps) FILTER (
            WHERE nps IS NOT NULL AND completed_at >= NOW() - $2::interval
          )::numeric, 2) AS nps_avg,
          COUNT(*) FILTER (
            WHERE is_bad_nps AND nps IS NOT NULL
              AND completed_at >= NOW() - $2::interval
          ) AS bad_nps_count,
          COUNT(*) FILTER (
            WHERE is_painful AND source_created_at >= NOW() - $2::interval
          ) AS painful_count,
          COUNT(*) FILTER (
            WHERE is_grooming_fail AND source_created_at >= NOW() - $2::interval
          ) AS grooming_fail_count,
          COUNT(*) FILTER (
            WHERE is_multi_prick AND source_created_at >= NOW() - $2::interval
          ) AS multi_prick_count,
          COUNT(*) FILTER (
            WHERE is_extreme_multi_prick
              AND source_created_at >= NOW() - $2::interval
          ) AS extreme_multi_prick_count,
          -- vpp_per_1k proxy: numerator AND denominator share the SAME
          -- population (all responses in the source_created_at window) —
          -- mixing a source_created_at numerator with a completed_at+nps
          -- denominator lets autosaved painful rows push the ratio past
          -- 1000 (adversarial-verify F1, 2026-07-21). Canonical VPP
          -- (painful / draws) lives in specialist.vpp_painful_per_1000_*.
          CASE WHEN COUNT(*) FILTER (
                     WHERE source_created_at >= NOW() - $2::interval
                   ) > 0
               THEN ROUND(
                 1000.0 * COUNT(*) FILTER (
                   WHERE is_painful AND source_created_at >= NOW() - $2::interval
                 ) / COUNT(*) FILTER (
                   WHERE source_created_at >= NOW() - $2::interval
                 ), 1)
               ELSE NULL END AS vpp_per_1k
          FROM nps.response_live
         WHERE specialist_id IN (
                 SELECT specialist_id FROM specialist.person_link
                  WHERE person_id = (SELECT person_id FROM specialist.person_link WHERE specialist_id = $1)
               )
        """,
        specialist_id,
        window_td,
    )
    return {
        "nps_count": row["nps_count"],
        "nps_avg": float(row["nps_avg"]) if row["nps_avg"] is not None else None,
        "bad_nps_count": row["bad_nps_count"],
        "painful_count": row["painful_count"],
        "grooming_fail_count": row["grooming_fail_count"],
        "multi_prick_count": row["multi_prick_count"],
        "extreme_multi_prick_count": row["extreme_multi_prick_count"],
        "vpp_per_1k": float(row["vpp_per_1k"]) if row["vpp_per_1k"] is not None else None,
    }


async def _journey_stats(conn, specialist_id: int, window_td: timedelta) -> dict:
    # draws_completed sources from specialist.scorecard (per-event mirror,
    # multi-specialist per request_id preserved) — RECONCILES with SF source-of-
    # truth distinct-request count. journey-based COUNT collapses to one-per-
    # request (PK=request_id, lossy by design — task #3/#8). arrival_delay +
    # ontime_pct still computed from journey since those are per-arrival
    # measurements that need journey.arrival_delay_minutes anyway.
    # 2026-05-17 (Mohan: "finish specialist completely") — wire RECONCILE step.
    row = await conn.fetchrow(
        """
        WITH per_specialist_siblings AS (
          SELECT specialist_id FROM specialist.person_link
           WHERE person_id = (SELECT person_id FROM specialist.person_link WHERE specialist_id = $1)
        )
        SELECT
          j.journey_count,
          (SELECT COUNT(DISTINCT s.request_id)
             FROM specialist.scorecard s
            WHERE s.specialist_id IN (SELECT specialist_id FROM per_specialist_siblings)
              AND s.task_status = 3
              AND s.deleted_at_sf IS NULL
              AND s.created_at_sf >= NOW() - $2::interval
          ) AS draws_completed,
          j.arrival_delay_p50,
          j.ontime_pct
        FROM (
          SELECT
            COUNT(*) AS journey_count,
            PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY arrival_delay_minutes) AS arrival_delay_p50,
            -- On-time = arrival within a 15-min grace window of the slot (not
            -- arrival_delay<=0, which is too strict — that gave 82% vs the
            -- operational 96%+). 15-min grace = 96.4% network (locked w/ Mohan
            -- 2026-06-23 from base-data distribution: <=10→94.7, <=15→96.4, <=30→98.1).
            CASE WHEN COUNT(arrival_delay_minutes) > 0
                 THEN ROUND(100.0 * COUNT(*) FILTER (WHERE arrival_delay_minutes <= 15)::numeric
                                    / GREATEST(COUNT(arrival_delay_minutes), 1), 2)
                 ELSE NULL END AS ontime_pct
            FROM request_journey.journey
           WHERE specialist_id IN (SELECT specialist_id FROM per_specialist_siblings)
             AND status = 'completed'
             AND slot_at >= NOW() - $2::interval
        ) j
        """,
        specialist_id,
        window_td,
    )
    return {
        "journey_count": row["journey_count"],
        "draws_completed": row["draws_completed"],
        "arrival_delay_p50": float(row["arrival_delay_p50"]) if row["arrival_delay_p50"] is not None else None,
        "ontime_pct": float(row["ontime_pct"]) if row["ontime_pct"] is not None else None,
    }


async def _reschedule_stats(conn, specialist_id: int, window_td: timedelta) -> dict:
    """Count distinct requests with system vs customer reschedule events in window."""
    row = await conn.fetchrow(
        """
        SELECT
          COUNT(DISTINCT e.request_id) FILTER (WHERE e.event_type='slot_rescheduled_system')   AS system_request_count,
          COUNT(DISTINCT e.request_id) FILTER (WHERE e.event_type='slot_rescheduled_customer') AS customer_request_count
          FROM request_journey.event e
          JOIN request_journey.journey j ON j.request_id = e.request_id
         WHERE j.specialist_id IN (
                 SELECT specialist_id FROM specialist.person_link
                  WHERE person_id = (SELECT person_id FROM specialist.person_link WHERE specialist_id = $1)
               )
           AND e.event_at >= NOW() - $2::interval
           AND e.event_type IN ('slot_rescheduled_system','slot_rescheduled_customer')
        """,
        specialist_id,
        window_td,
    )
    return {
        "system_request_count": row["system_request_count"],
        "customer_request_count": row["customer_request_count"],
    }


async def _penalty_stats(conn, specialist_id: int, window_td: timedelta) -> dict:
    row = await conn.fetchrow(
        """
        SELECT
          COUNT(*) FILTER (WHERE is_active=TRUE) AS active_count,
          COUNT(*) FILTER (WHERE is_active=FALSE) AS voided_count,
          COALESCE(SUM(penalty_rs) FILTER (WHERE is_active=TRUE), 0) AS active_rs,
          COALESCE(SUM(points)     FILTER (WHERE is_active=TRUE), 0) AS active_points
          FROM penalty.event
         WHERE specialist_id IN (
                 SELECT specialist_id FROM specialist.person_link
                  WHERE person_id = (SELECT person_id FROM specialist.person_link WHERE specialist_id = $1)
               )
           AND penalty_date >= CURRENT_DATE - $2::interval
        """,
        specialist_id,
        window_td,
    )
    return dict(row)


# Canonical VPP comes from the WBR-aligned mat-view tables (worst-3 painful via
# SCORECARD ÷ transaction_logs→TASKS draws — the SAME numbers as the WBR sheet).
# See memory/feedback_specialist360_vpp_must_match_wbr.md. The legacy
# nps.response/journey-derived vpp_per_1k_orders is kept for back-compat but is
# NOT the headline; `vpp_painful_per_1000` (below) is.
_VPP_MATVIEW_BY_WINDOW = {
    "30d": ("specialist.vpp_painful_per_1000_30d", "vpp_painful_per_1000_30d", "painful_count_30d", "orders_completed_30d"),
    "60d": ("specialist.vpp_painful_per_1000_60d", "vpp_painful_per_1000_60d", "painful_count_60d", "orders_completed_60d"),
    "90d": ("specialist.vpp_painful_per_1000_90d", "vpp_painful_per_1000_90d", "painful_count_90d", "orders_completed_90d"),
    "lifetime": (
        "specialist.vpp_painful_per_1000_lifetime",
        "vpp_painful_per_1000_lifetime",
        "painful_count_lifetime",
        "orders_completed_lifetime",
    ),
}


async def _canonical_vpp(conn, specialist_id: int, window: str) -> dict:
    """WBR-aligned VPP for the window, from the mat-view. {rate,count,draws} (all None if no row)."""
    spec = _VPP_MATVIEW_BY_WINDOW.get(window)
    if spec is None:
        return {"rate": None, "painful": None, "draws": None}
    table, rate_col, pf_col, ord_col = spec
    row = await conn.fetchrow(
        f"SELECT {rate_col} AS rate, {pf_col} AS painful, {ord_col} AS draws " f"FROM {table} WHERE specialist_id = $1",  # noqa: S608 (cols from fixed map, not user input)
        specialist_id,
    )
    if row is None:
        return {"rate": None, "painful": None, "draws": None}
    return {
        "rate": float(row["rate"]) if row["rate"] is not None else None,
        "painful": int(row["painful"]) if row["painful"] is not None else None,
        "draws": int(row["draws"]) if row["draws"] is not None else None,
    }


async def _stats_for_window(conn, specialist_id: int, window: str) -> dict:
    td = WINDOWS[window]
    nps = await _nps_stats(conn, specialist_id, td)
    journey = await _journey_stats(conn, specialist_id, td)
    penalty = await _penalty_stats(conn, specialist_id, td)
    resched = await _reschedule_stats(conn, specialist_id, td)
    canonical_vpp = await _canonical_vpp(conn, specialist_id, window)
    # Legacy VPP per 1000 ORDERS (nps.response painful ÷ journey draws). Kept for
    # back-compat only — the headline is canonical_vpp (mat-view, WBR-aligned).
    painful = nps.get("painful_count") or 0
    multi_prick = nps.get("multi_prick_count") or 0
    extreme_mp = nps.get("extreme_multi_prick_count") or 0
    draws = journey.get("draws_completed") or 0
    nps_count = nps.get("nps_count") or 0
    vpp_per_1k_orders = round(1000.0 * painful / draws, 1) if draws > 0 else None
    multi_prick_per_1k_orders = round(1000.0 * multi_prick / draws, 1) if draws > 0 else None
    extreme_multi_prick_per_1k_orders = round(1000.0 * extreme_mp / draws, 1) if draws > 0 else None
    # Per-survey rate fallback (when journey data thin)
    multi_prick_per_1k_surveys = round(1000.0 * multi_prick / nps_count, 1) if nps_count > 0 else None
    sys_pct = round(100.0 * resched["system_request_count"] / draws, 2) if draws > 0 else None
    cust_pct = round(100.0 * resched["customer_request_count"] / draws, 2) if draws > 0 else None
    return {
        "window": window,
        "nps": nps,
        "journey": journey,
        "penalty": penalty,
        "reschedule": {**resched, "system_pct": sys_pct, "customer_pct": cust_pct},
        # CANONICAL VPP (WBR-aligned, mat-view) — the headline number the UI shows.
        "vpp_painful_per_1000": canonical_vpp["rate"],
        "vpp_painful_count": canonical_vpp["painful"],
        "vpp_draws": canonical_vpp["draws"],
        # Legacy nps/journey-derived VPP — back-compat only, not the headline.
        "vpp_per_1k_orders": vpp_per_1k_orders,
        "multi_prick_per_1k_orders": multi_prick_per_1k_orders,
        "extreme_multi_prick_per_1k_orders": extreme_multi_prick_per_1k_orders,
        "multi_prick_per_1k_surveys": multi_prick_per_1k_surveys,
    }


async def _quotes(conn, specialist_id: int, days: int = 180) -> dict:
    window_td = timedelta(days=days)
    worst = await conn.fetch(
        """
        SELECT feedback_uuid, nps, needle_prick_experience, appearance,
               feedback_comments, completed_at, request_id
          FROM nps.response_live
         WHERE specialist_id IN (
                 SELECT specialist_id FROM specialist.person_link
                  WHERE person_id = (SELECT person_id FROM specialist.person_link WHERE specialist_id = $1)
               )
           AND has_comment = TRUE
           AND nps IS NOT NULL AND nps <= 3
           AND completed_at >= NOW() - $2::interval
         ORDER BY nps ASC, completed_at DESC LIMIT 3
        """,
        specialist_id,
        window_td,
    )
    best = await conn.fetch(
        """
        SELECT feedback_uuid, nps, needle_prick_experience, appearance,
               feedback_comments, completed_at, request_id
          FROM nps.response_live
         WHERE specialist_id IN (
                 SELECT specialist_id FROM specialist.person_link
                  WHERE person_id = (SELECT person_id FROM specialist.person_link WHERE specialist_id = $1)
               )
           AND has_comment = TRUE
           AND nps IS NOT NULL AND nps >= 4
           AND completed_at >= NOW() - $2::interval
         ORDER BY nps DESC, completed_at DESC LIMIT 3
        """,
        specialist_id,
        window_td,
    )
    return {
        "best_3": [dict(r) for r in best],
        "worst_3": [dict(r) for r in worst],
    }


def _derive_role_type(persona_raw: Optional[str], is_hmo: bool, channel: Optional[str]) -> str:
    if is_hmo:
        return "HMO"
    if persona_raw == "RUNNER":
        return "RUNNER"
    if persona_raw == "CONNECTOR":
        return "CONNECTOR"
    if channel == "occ":
        return "OCC_SPECIALIST"
    if channel == "at_home":
        return "AT_HOME_SPECIALIST"
    return "UNCLASSIFIED"


# ============================================================================
# Endpoints
# ============================================================================


@router.get(
    "/{specialist_id}/role_type",
    summary="Derived role type (HMO / RUNNER / CONNECTOR / AT_HOME_SPECIALIST / OCC_SPECIALIST / UNCLASSIFIED)",
    dependencies=[Depends(verify_internal_key)],
)
async def role_type(specialist_id: int) -> dict:
    async with pool_module.acquire() as conn:
        identity = await _identity_row(conn, specialist_id)
        if not identity:
            raise HTTPException(status_code=404, detail=f"specialist_id {specialist_id} not in specialist_360.identity")
        hub = await _hub_row(conn, specialist_id)
    return {
        "specialist_id": specialist_id,
        "role_type": _derive_role_type(identity.get("persona_raw"), bool(hub.get("is_hmo")), hub.get("channel")),
        "persona_raw": identity.get("persona_raw"),
        "hub_channel": hub.get("channel"),
        "is_hmo": bool(hub.get("is_hmo")),
    }


@router.get(
    "/{specialist_id}/stats",
    summary="Windowed NPS/VPP/draws/on-time/penalty stats",
    dependencies=[Depends(verify_internal_key)],
)
async def stats(
    specialist_id: int,
    window: str = Query("90d", description="30d | 90d | lifetime"),
) -> dict:
    if window not in WINDOWS:
        raise HTTPException(status_code=400, detail=f"window must be one of {sorted(WINDOWS)}")
    async with pool_module.acquire() as conn:
        return await _stats_for_window(conn, specialist_id, window)


@router.get(
    "/{specialist_id}/profile",
    summary="Full 360 composite profile",
    dependencies=[Depends(verify_internal_key)],
)
async def profile(specialist_id: int) -> dict:
    async with pool_module.acquire() as conn:
        identity = await _identity_row(conn, specialist_id)
        if not identity:
            raise HTTPException(status_code=404, detail=f"specialist_id {specialist_id} not in specialist_360.identity")
        hub = await _hub_row(conn, specialist_id)
        roster = await _roster_current(conn, specialist_id)
        stats_30 = await _stats_for_window(conn, specialist_id, "30d")
        stats_90 = await _stats_for_window(conn, specialist_id, "90d")
        stats_lt = await _stats_for_window(conn, specialist_id, "lifetime")
        quotes = await _quotes(conn, specialist_id, days=180)
        prior_employments = await _prior_employments(conn, specialist_id)
    role_type = _derive_role_type(identity.get("persona_raw"), bool(hub.get("is_hmo")), hub.get("channel"))
    return {
        "identity": identity,
        "role_type": role_type,
        "hub": hub,
        "roster": roster,
        "stats": {"30d": stats_30, "90d": stats_90, "lifetime": stats_lt},
        "quotes": quotes,
        "prior_employments": prior_employments,
    }


@router.get(
    "/leaderboard",
    summary="Multi-FieldSpecialist comparison",
    dependencies=[Depends(verify_internal_key)],
)
async def leaderboard(
    period: str = Query("90d"),
    order: str = Query(
        "nps_avg_asc", description="nps_avg_asc | nps_avg_desc | painful_count_desc | bad_nps_count_desc"
    ),
    min_count: int = Query(5, ge=1, le=100, description="min NPS responses to qualify"),
    limit: int = Query(20, ge=1, le=50),
) -> dict:
    if period not in WINDOWS:
        raise HTTPException(status_code=400, detail=f"period must be one of {sorted(WINDOWS)}")
    order_by = {
        "nps_avg_asc": "nps_avg ASC NULLS LAST",
        "nps_avg_desc": "nps_avg DESC NULLS LAST",
        "painful_count_desc": "painful_count DESC",
        "bad_nps_count_desc": "bad_nps_count DESC",
    }.get(order)
    if not order_by:
        raise HTTPException(status_code=400, detail="invalid order")
    window_td = WINDOWS[period]
    async with pool_module.acquire() as conn:
        rows = await conn.fetch(
            f"""
            SELECT
              r.specialist_id, MAX(i.name_canonical) AS name_canonical,
              MAX(i.emp_id) AS emp_id, MAX(i.persona_raw) AS persona_raw,
              COUNT(*) FILTER (
                WHERE r.nps IS NOT NULL
                  AND r.completed_at >= NOW() - $1::interval
              ) AS nps_count,
              ROUND(AVG(r.nps) FILTER (
                WHERE r.nps IS NOT NULL
                  AND r.completed_at >= NOW() - $1::interval
              )::numeric, 2) AS nps_avg,
              COUNT(*) FILTER (
                WHERE r.is_bad_nps AND r.nps IS NOT NULL
                  AND r.completed_at >= NOW() - $1::interval
              ) AS bad_nps_count,
              COUNT(*) FILTER (
                WHERE r.is_painful
                  AND r.source_created_at >= NOW() - $1::interval
              ) AS painful_count
            FROM nps.response_live r
            JOIN specialist_360.identity i ON i.specialist_id = r.specialist_id
            WHERE i.status='active' AND i.is_deleted=FALSE
              AND (
                (r.completed_at >= NOW() - $1::interval AND r.nps IS NOT NULL)
                OR r.source_created_at >= NOW() - $1::interval
              )
            GROUP BY r.specialist_id
            HAVING COUNT(*) FILTER (
                     WHERE r.nps IS NOT NULL
                       AND r.completed_at >= NOW() - $1::interval
                   ) >= $2
            ORDER BY {order_by}
            LIMIT $3
            """,
            window_td,
            min_count,
            limit,
        )
    return {
        "period": period,
        "order": order,
        "min_count": min_count,
        "count": len(rows),
        "leaderboard": [dict(r) for r in rows],
    }
