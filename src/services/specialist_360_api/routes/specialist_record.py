"""V2-specialist — the FieldSpecialist record (spec 217, pack/V2-specialist, components C3–C11, C14a).

One person's control-tower page. This module is the v2 sibling of routes/specialist.py:
it ADDS `/v1/specialist/{id}/record`, `/heatmap-row`, `/trend`, `/exposure`,
`/interventions`, `/training-record`, `/trainer-requests`, `/record.csv` and the
write paths below. The legacy `/v1/specialist/{id}` contract is untouched (R69).

Ownership (pack hld §2/§3, R65/R66):
  * supersession of an intervention (ITV-4, void | re_attribute)          → 2360 + 2320
  * mark not-an-intervention                                                → 2330
  * mark a difficult-vein event a legitimate clinical refusal              → 2430
  * trainer-request Acquire (4020) · withdraw (4030) · decline (4040)
  * NEVER inserts a fresh Active intervention (emit is V2-LOG's)
  * NEVER writes 4050 (closed-by-intervention is V2-LOG's)
  * NEVER writes TrainingAcademy.* or training_offline.* (read-only streams)
  * NEVER writes specialist_wbr.outcome_event (V2-EXIT's)

Gates (decisions-G9-R6-R49-LOCKED.md §G-9, master lld §6): rank gates capability.
  reads              require_tier('org_viewer')  — same floor as v1
  Acquire/withdraw   require_tier('hmo')            — withdraw also allowed to the requester (trainer+)
  decline            require_tier('trainer')        — the routed trainer, or hmo and above
  correct / 2330 / 2430  require_tier('hmo')
No require_scope here: the record is not scope-parameterised (SCREENS-BY-JOB:99). R32
"HMO only on own hubs" is a scope grant nobody writes yet (lld §6.1) — blocked_on G-10.

Every record open is access-logged with a purpose (rbac.access_log.purpose ∈
'capacity review' · 'grievance' · 'audit', mig 202) and subject_specialist_id.

Wire-state honesty: difficult vein (MEA-5) and reschedule reason (MEA-6) are NOT
wired — order_fact carries `dv_wire_state` / `dv_resch_wire_state` =
'needs_live_wire'. Those cells, slots and series are returned as absences
(rate null · needs_live_wire true), never as 0.

Hematoma (MEA-4) IS wired, and its wire state is derived — never assumed — through
`src/lib/wbr_metrics/wire.py`, the single source shared with routes/heatmap.py and
scorecard_agg.py so the grid, the record and the scorecard cannot disagree
(SCREEN-LIST V2-specialist: "the number on the grid and the number on the record cannot
differ"). This module previously used `BOOL_AND(hematoma_wire_state = 'live')` over
every row in scope, which is permanently false for any window touching "now" because
the MEA-4 worker deliberately stops stamping at MAX(voc.complaint.date) — so the
record reported needs_live_wire forever while the grid served a rate.

Floors (METRIC-REGISTRY): low-n-floor = 100 completed orders for the REM-1 verdict
and the heat-map cells; DV VPP floor = 20 DV completed orders; DV-reschedule review
floor = 5 events; trend points use the WBR sheet's per-bucket floor of 30 draws and
SAY SO in the payload (`floor`), per the registry's "state which floor a list used".
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timezone
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, field_validator

from src.lib.wbr_metrics.wire import (
    DV_VPP_FLOOR,
    covered_den_expr,
    covered_num_expr,
    dv_covered_predicate,
    dv_order_predicate,
    dv_painful_predicate,
    resolve_dv_vpp,
    resolve_hematoma,
)
from src.services.specialist_360_api.deps import get_ctx, get_db
from src.shared.auth_gate import TIER_ORDER, AccessContext, require_tier
from src.shared.logging_setup import get_logger

logger = get_logger("specialist-360-api.specialist_record")

_REQUIRE_HMO = require_tier("hmo")
_REQUIRE_TRAINER = require_tier("trainer")
_REQUIRE_READ_TIER = require_tier("org_viewer")

router = APIRouter(
    prefix="/v1/specialist/{specialist_id}",
    tags=["specialist_record"],
    dependencies=[Depends(get_ctx)],
)

SERVICE_NAME = "specialist-360-api"

# ── Locked constants ──────────────────────────────────────────────────────────
LOW_N_FLOOR = 100  # METRIC-REGISTRY:859 low-n-floor (verdict + cells)
TREND_POINT_FLOOR = 30  # WBR sheet per-bucket floor (concentration.py:38 comment)
DV_RESCHEDULE_REVIEW_FLOOR = 5
VERDICT_WINDOW = "12 weeks"  # REM-1 default window either side

# VPP band cut-offs, per 1000 (concentration.py:43-47 — tier-1 >= 4, tier-2 >= 2)
VPP_NEEDS_ACTION_PER_1K = 4.0
VPP_WATCH_PER_1K = 2.0

ACCESS_PURPOSES = ("capacity review", "grievance", "audit")  # mig 202 CHECK

# State codes (E1a) this module reads/writes
ITV_ACTIVE, ITV_NOT_INTERVENTION, ITV_SUPERSEDED = 2320, 2330, 2360
DV_ACTIVE, DV_CLINICAL_REFUSAL = 2420, 2430
TR_ACTIVE, TR_WITHDRAWN, TR_DECLINED = 4020, 4030, 4040

HEATMAP_METRICS = ("vpp", "mpp", "hematoma", "dv_vpp", "dv_reschedules")
TREND_SERIES = ("pediatric", "geriatric", "difficult_vein", "normal")


# ── helpers ──────────────────────────────────────────────────────────────────


def _rank(ctx: AccessContext) -> int:
    return TIER_ORDER.get(ctx.tier, 0)


def _ctx(request: Request) -> AccessContext:
    ctx = getattr(request.state, "access_context", None)
    if ctx is None:  # get_ctx is a router dependency; this is belt-and-braces
        raise HTTPException(status_code=500, detail="AccessContext not resolved")
    return ctx


def _per_1k(num: Optional[int], den: Optional[int], floor: int) -> Optional[float]:
    """Rate per 1000 or None below the floor. Never coerces an absence to 0."""
    if num is None or den is None or den < floor or den <= 0:
        return None
    return round(num * 1000.0 / den, 2)


def _share(num: Optional[int], den: Optional[int]) -> Optional[float]:
    if num is None or den is None or den <= 0:
        return None
    return round(num / den, 4)


def _iso(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


async def _identity_row(conn: Any, specialist_id: int) -> dict:
    """Identity from specialist_360.identity (02) + people.employee column-scoped read (mig 208).

    Hub / city / channel come from the FieldSpecialist's latest fact row (placement as of the last
    event), falling back to specialist.master. people.joiners_v is never read (208 withholds it).
    """
    row = await conn.fetchrow(
        """
        SELECT i.specialist_id, i.emp_id, i.name_canonical AS name, i.doj, i.status, i.leaver_date,
               pe.designation_code, pe.date_of_joining,
               m.hub_name AS master_hub, m.city_code AS master_city,
               f.hub_id, f.hub_name AS fact_hub, f.city AS fact_city, f.channel AS fact_channel,
               EXISTS (SELECT 1 FROM hub_org.hub h WHERE h.hmo_specialist_id = i.specialist_id) AS is_hmo
          FROM specialist_360.identity i
          LEFT JOIN people.employee pe ON pe.specialist_id = i.specialist_id
          LEFT JOIN specialist.master m ON m.specialist_id = i.specialist_id
          LEFT JOIN LATERAL (
                SELECT hub_id, hub_name, city, channel
                  FROM specialist_wbr.order_fact
                 WHERE specialist_id = i.specialist_id
                 ORDER BY e_date DESC LIMIT 1
          ) f ON TRUE
         WHERE i.specialist_id = $1
        """,
        specialist_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"specialist_id {specialist_id} not found")
    return dict(row)


def _tenure_months(doj: Optional[date], leaver: Optional[date]) -> Optional[int]:
    if doj is None:
        return None
    end = leaver or date.today()
    return max(0, (end.year - doj.year) * 12 + (end.month - doj.month))


async def _log_record_open(conn: Any, *, ctx: AccessContext, request: Request, specialist_id: int, purpose: str) -> None:
    """rbac.access_log row for a record open. Async mirror of auth_gate.log_access
    (which is psycopg-cursor shaped) plus the two mig-202 columns."""
    await conn.execute(
        """
        INSERT INTO rbac.access_log
            (email, resolved_tier, service, endpoint, method, status_code,
             pii_revealed, notes, purpose, subject_specialist_id)
        VALUES ($1, $2, $3, $4, $5, $6, FALSE, NULL, $7, $8)
        """,
        ctx.email,
        ctx.tier,
        SERVICE_NAME,
        request.url.path,
        request.method,
        200,
        purpose,
        specialist_id,
    )


async def _latest_pivot(conn: Any, specialist_id: int) -> Optional[dict]:
    """REM-1 pivot: the most recent Active (2320) intervention. 2330/2360 never pivot (R16)."""
    row = await conn.fetchrow(
        """
        SELECT i.intervention_id, i.occurred_on, i.type, i.cohort_id, i.wave_id,
               c.cohort_type, c.badge_label, w.wave_no
          FROM specialist_wbr.intervention i
          LEFT JOIN specialist_wbr.cohort c ON c.cohort_id = i.cohort_id
          LEFT JOIN specialist_wbr.cohort_wave w ON w.wave_id = i.wave_id
         WHERE i.specialist_id = $1 AND i.state_code = $2
         ORDER BY i.occurred_on DESC, i.intervention_id DESC
         LIMIT 1
        """,
        specialist_id,
        ITV_ACTIVE,
    )
    return dict(row) if row else None


async def _before_after(conn: Any, specialist_id: int, pivot_on: date) -> dict:
    """Pooled counts 12 weeks either side of the pivot (lld §3, verbatim windows)."""
    row = await conn.fetchrow(
        f"""
        SELECT
          COUNT(*) FILTER (WHERE e_date >= $2::date - interval '{VERDICT_WINDOW}' AND e_date < $2::date) AS before_n,
          COUNT(*) FILTER (WHERE e_date >= $2::date AND e_date < $2::date + interval '{VERDICT_WINDOW}') AS after_n,
          COUNT(*) FILTER (WHERE is_painful AND e_date >= $2::date - interval '{VERDICT_WINDOW}' AND e_date < $2::date) AS before_painful,
          COUNT(*) FILTER (WHERE is_painful AND e_date >= $2::date AND e_date < $2::date + interval '{VERDICT_WINDOW}') AS after_painful,
          COUNT(*) FILTER (WHERE is_hematoma AND hematoma_wire_state = 'live' AND e_date >= $2::date - interval '{VERDICT_WINDOW}' AND e_date < $2::date) AS before_hematoma,
          COUNT(*) FILTER (WHERE is_hematoma AND hematoma_wire_state = 'live' AND e_date >= $2::date AND e_date < $2::date + interval '{VERDICT_WINDOW}') AS after_hematoma,
          COUNT(*) FILTER (WHERE hematoma_wire_state = 'live' AND e_date >= $2::date - interval '{VERDICT_WINDOW}' AND e_date < $2::date) AS before_hematoma_den,
          COUNT(*) FILTER (WHERE hematoma_wire_state = 'live' AND e_date >= $2::date AND e_date < $2::date + interval '{VERDICT_WINDOW}') AS after_hematoma_den
          FROM specialist_wbr.order_fact
         WHERE specialist_id = $1 AND task_status = 3
        """,
        specialist_id,
        pivot_on,
    )
    d = dict(row) if row else {}
    before_n = int(d.get("before_n") or 0)
    after_n = int(d.get("after_n") or 0)
    enough = after_n >= LOW_N_FLOOR
    # Both halves derived through the shared resolver over WIRE-COVERED rows only —
    # an unwired row is not evidence of "no hematoma" on either side of the pivot.
    hem_before = resolve_hematoma(
        total_den=before_n,
        covered_den=int(d.get("before_hematoma_den") or 0),
        covered_num=int(d.get("before_hematoma") or 0),
        floor=LOW_N_FLOOR,
    )
    hem_after = resolve_hematoma(
        total_den=after_n,
        covered_den=int(d.get("after_hematoma_den") or 0),
        covered_num=int(d.get("after_hematoma") or 0),
        floor=LOW_N_FLOOR,
    )
    # The verdict compares two windows: it is only readable when BOTH are wired.
    hematoma_live = not (hem_before.needs_live_wire or hem_after.needs_live_wire)
    out = {
        "before_n": before_n,
        "after_n": after_n,
        "enough_data": enough,
        "painful_before": _per_1k(d.get("before_painful"), before_n, LOW_N_FLOOR),
        "painful_after": _per_1k(d.get("after_painful"), after_n, LOW_N_FLOOR) if enough else None,
        "hematoma_before": hem_before.rate_per_1000 if hematoma_live else None,
        "hematoma_after": (hem_after.rate_per_1000 if (enough and hematoma_live) else None),
        "hematoma_wire_state": "live" if hematoma_live else "needs_live_wire",
    }
    return out


# ── C3 · record (identity + R43 first sentence) ──────────────────────────────


@router.get("/record", summary="V2-specialist record: identity, badges, R43 sentence slots")
async def get_record(
    specialist_id: int,
    request: Request,
    purpose: str = Query(..., description="Why the record is opened — access-logged (mig 202)"),
    ctx: AccessContext = Depends(_REQUIRE_READ_TIER),
    conn: Any = Depends(get_db),
) -> dict:
    if purpose not in ACCESS_PURPOSES:
        raise HTTPException(
            status_code=422,
            detail=f"purpose must be one of {list(ACCESS_PURPOSES)}",
        )
    ident = await _identity_row(conn, specialist_id)

    badges_rows = await conn.fetch(
        """
        SELECT c.cohort_type, c.badge_label AS label, c.badge_color AS colour, w.wave_no
          FROM specialist_wbr.cohort_member cm
          JOIN specialist_wbr.cohort c ON c.cohort_id = cm.cohort_id
          JOIN specialist_wbr.cohort_wave w ON w.wave_id = cm.wave_id
         WHERE cm.specialist_id = $1 AND cm.state_code = 2220 AND cm.left_at IS NULL
         ORDER BY w.trained_on DESC NULLS LAST, cm.joined_at DESC
        """,
        specialist_id,
    )
    badges = [dict(r) for r in badges_rows]

    itv_count = await conn.fetchval(
        "SELECT COUNT(*) FROM specialist_wbr.intervention WHERE specialist_id = $1 AND state_code = $2",
        specialist_id,
        ITV_ACTIVE,
    )
    pivot = await _latest_pivot(conn, specialist_id)

    # Exposure slot (pediatric share vs hub) over the same 12-week after-window, else last 90 days.
    exposure = await _exposure(conn, specialist_id, ident.get("hub_id"))

    slots: dict[str, Any] = {
        "name": ident["name"],
        "hub": ident.get("fact_hub") or ident.get("master_hub"),
        "tenure_months": _tenure_months(ident.get("doj") or ident.get("date_of_joining"), ident.get("leaver_date")),
        "cohort_label": (pivot or {}).get("badge_label") or (badges[0]["label"] if badges else None),
        "wave_no": (pivot or {}).get("wave_no") or (badges[0]["wave_no"] if badges else None),
        "intervention_count": int(itv_count or 0),
        "pivot_type": (pivot or {}).get("type"),
        "pivot_on": _iso((pivot or {}).get("occurred_on")),
        "pediatric_share": exposure["pediatric"]["share"],
        "pediatric_hub_share": exposure["pediatric"]["hub_share"],
    }
    if pivot is not None:
        ba = await _before_after(conn, specialist_id, pivot["occurred_on"])
        slots.update(ba)
        template_id = "supported" if ba["enough_data"] else "not_enough_data"
    else:
        slots.update(
            {
                "before_n": None,
                "after_n": None,
                "enough_data": False,
                "painful_before": None,
                "painful_after": None,
                "hematoma_before": None,
                "hematoma_after": None,
                "hematoma_wire_state": "needs_live_wire",
            }
        )
        template_id = "not_enough_data"

    await _log_record_open(conn, ctx=ctx, request=request, specialist_id=specialist_id, purpose=purpose)

    as_of = datetime.now(timezone.utc)
    return {
        "identity": {
            "name": ident["name"],
            "emp_id": ident.get("emp_id"),
            "specialist_id": specialist_id,
            "hub": ident.get("fact_hub") or ident.get("master_hub"),
            "hub_id": ident.get("hub_id"),
            "city": ident.get("fact_city") or ident.get("master_city"),
            "channel": ident.get("fact_channel"),
            "tenure_months": slots["tenure_months"],
            "is_hmo": bool(ident.get("is_hmo")),
            "status": ident.get("status"),
        },
        "badges": [
            {"cohort_type": b["cohort_type"], "label": b["label"], "colour": b["colour"], "wave_no": b["wave_no"]}
            for b in badges
        ],
        "sentence": {"template_id": template_id, "slots": slots},
        "viewer": {"tier": ctx.tier, "rank": _rank(ctx), "email": ctx.email},
        "as_of": as_of.isoformat(),
        "is_provisional": True,  # R20: the latest period is always provisional on a live read
        # MEA-4 blocks the hematoma before/after only when there IS a pivot to
        # measure around. With no intervention there is nothing to compute, so
        # naming the feed blamed an external dependency for the absence of an
        # event that never happened: /record answered
        # `blocked_on: ["MEA-4 hematoma feed"]` for FieldSpecialist 1304
        # (intervention_count 0) on prod 2026-08-31, while the very same
        # payload carried a live heat-map row of 2.7. `pivot_on` is the slot
        # that separates "waiting on the feed" from "nothing to measure".
        "blocked_on": (
            []
            if slots.get("hematoma_wire_state") == "live" or slots.get("pivot_on") is None
            else ["MEA-4 hematoma feed"]
        ),
    }


# ── C4 · heat-map row ────────────────────────────────────────────────────────


def _vpp_band(rate: Optional[float]) -> Optional[str]:
    if rate is None:
        return None
    if rate >= VPP_NEEDS_ACTION_PER_1K:
        return "needs_action"
    if rate >= VPP_WATCH_PER_1K:
        return "watch"
    return "ok"


async def _ensure_exists(conn: Any, specialist_id: int) -> None:
    ok = await conn.fetchval("SELECT 1 FROM specialist_360.identity WHERE specialist_id = $1", specialist_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"specialist_id {specialist_id} not found")


@router.get("/heatmap-row", summary="This FieldSpecialist's five heat-map cells")
async def get_heatmap_row(
    specialist_id: int,
    channel: Optional[str] = Query(default=None),
    segment: Optional[str] = Query(default=None, description="paediatric|pediatric|geriatric|neither|normal"),
    window_days: int = Query(default=90, ge=7, le=366),
    ctx: AccessContext = Depends(_REQUIRE_READ_TIER),
    conn: Any = Depends(get_db),
) -> dict:
    await _ensure_exists(conn, specialist_id)
    seg_sql = ""
    if segment:
        s = segment.lower()
        if s in ("paediatric", "pediatric"):
            seg_sql = " AND is_paediatric"
        elif s == "geriatric":
            seg_sql = " AND is_geriatric"
        elif s in ("neither", "normal"):
            seg_sql = " AND is_paediatric IS FALSE AND is_geriatric IS FALSE"
        else:
            raise HTTPException(status_code=422, detail="segment must be paediatric|geriatric|neither")
    row = await conn.fetchrow(
        f"""
        SELECT COUNT(*) AS n,
               COUNT(*) FILTER (WHERE is_painful) AS painful,
               COUNT(*) FILTER (WHERE is_mpp) AS mpp,
               {covered_num_expr("order_fact")} AS hematoma,
               {covered_den_expr("order_fact")} AS hematoma_den,
               BOOL_OR(is_hematoma AND multi_specialist_on_request) AS hematoma_multi,
               COUNT(*) FILTER (WHERE is_hematoma AND multi_specialist_on_request) AS hematoma_multi_n,
               COUNT(*) FILTER (WHERE {dv_order_predicate("order_fact")}) AS dv_n,
               COUNT(*) FILTER (WHERE {dv_painful_predicate("order_fact")}) AS dv_painful,
               COUNT(*) FILTER (WHERE {dv_covered_predicate("order_fact")}) AS dv_covered_orders,
               COUNT(*) FILTER (WHERE is_dv_reschedule) AS dv_reschedules,
               BOOL_AND(dv_resch_wire_state = 'live') AS dv_resch_live
          FROM specialist_wbr.order_fact
         WHERE specialist_id = $1 AND task_status = 3
           AND state_code NOT IN (3060, 3070)
           AND e_date >= (now() AT TIME ZONE 'Asia/Kolkata')::date - ($2::int * interval '1 day')
           AND e_date < (now() AT TIME ZONE 'Asia/Kolkata')::date + 1
           AND ($3::text IS NULL OR channel = $3)
           {seg_sql}
        """,
        specialist_id,
        window_days,
        channel,
    )
    d = dict(row) if row else {}
    n = int(d.get("n") or 0)
    # Hematoma: derived through the shared resolver, identical to the grid's cell.
    hem_cell = resolve_hematoma(
        total_den=n,
        covered_den=int(d.get("hematoma_den") or 0),
        covered_num=int(d.get("hematoma") or 0),
        floor=LOW_N_FLOOR,
    )
    hematoma_live = not hem_cell.needs_live_wire
    dv_cell = resolve_dv_vpp(
        total_den=n,
        covered_orders=int(d.get("dv_covered_orders") or 0),
        dv_den=int(d.get("dv_n") or 0),
        dv_num=int(d.get("dv_painful") or 0),
    )
    dv_live = not dv_cell.needs_live_wire
    dv_resch_live = bool(d.get("dv_resch_live")) and n > 0

    vpp = _per_1k(d.get("painful"), n, LOW_N_FLOOR)
    mpp = _per_1k(d.get("mpp"), n, LOW_N_FLOOR)
    cells = [
        {
            "metric_id": "vpp",
            "rate": vpp,
            "n": n,
            "floor": LOW_N_FLOOR,
            "floor_state": "ok" if n >= LOW_N_FLOOR else "n_too_low",
            "band": _vpp_band(vpp),
            "needs_live_wire": False,
            "numerator": int(d.get("painful") or 0),
        },
        {
            "metric_id": "mpp",
            "rate": mpp,
            "n": n,
            "floor": LOW_N_FLOOR,
            "floor_state": "ok" if n >= LOW_N_FLOOR else "n_too_low",
            "band": None,  # no shade until registry
            "needs_live_wire": False,
            "numerator": int(d.get("mpp") or 0),
        },
        {
            "metric_id": "hematoma",
            "rate": hem_cell.rate_per_1000,
            "n": hem_cell.denominator,
            "floor": LOW_N_FLOOR,
            "floor_state": hem_cell.floor_state,
            "band": None,
            "needs_live_wire": hem_cell.needs_live_wire,
            "multi_specialist": bool(d.get("hematoma_multi")) if hematoma_live else None,
            "multi_specialist_n": int(d.get("hematoma_multi_n") or 0) if hematoma_live else None,
            "numerator": hem_cell.numerator,
        },
        {
            "metric_id": "dv_vpp",
            "rate": dv_cell.rate_per_1000,
            "n": dv_cell.denominator,
            "floor": DV_VPP_FLOOR,
            "floor_state": dv_cell.floor_state,
            "band": None,
            "needs_live_wire": not dv_live,
            "numerator": dv_cell.numerator,
        },
        {
            "metric_id": "dv_reschedules",
            "rate": None,
            "n": int(d.get("dv_reschedules") or 0) if dv_resch_live else None,
            "floor": DV_RESCHEDULE_REVIEW_FLOOR,
            "floor_state": ("ok" if int(d.get("dv_reschedules") or 0) >= DV_RESCHEDULE_REVIEW_FLOOR else "n_too_low")
            if dv_resch_live
            else "needs_live_wire",
            "band": None,
            "needs_live_wire": not dv_resch_live,
            "numerator": None,
        },
    ]
    blocked = []
    if not hematoma_live:
        blocked.append("MEA-4 hematoma feed")
    if not dv_live:
        blocked.append("MEA-5 difficult-vein feed")
    if not dv_resch_live:
        blocked.append("MEA-6 reschedule reason")
    return {"cells": cells, "window_days": window_days, "channel": channel, "segment": segment, "blocked_on": blocked}


# ── C5a · four-series trend + markers ───────────────────────────────────────


@router.get("/trend", summary="Four-series VPP trend with intervention and DV markers")
async def get_trend(
    specialist_id: int,
    window: str = Query(default="8w"),
    ctx: AccessContext = Depends(_REQUIRE_READ_TIER),
    conn: Any = Depends(get_db),
) -> dict:
    if window not in ("8w", "6m"):
        raise HTTPException(status_code=422, detail="window must be 8w or 6m")
    await _ensure_exists(conn, specialist_id)
    if window == "8w":
        trunc, span = "week", "8 weeks"
    else:
        trunc, span = "month", "6 months"
    rows = await conn.fetch(
        f"""
        SELECT date_trunc('{trunc}', e_date)::date AS period,
               COUNT(*) FILTER (WHERE is_paediatric) AS ped_n,
               COUNT(*) FILTER (WHERE is_paediatric AND is_painful) AS ped_p,
               COUNT(*) FILTER (WHERE is_geriatric) AS ger_n,
               COUNT(*) FILTER (WHERE is_geriatric AND is_painful) AS ger_p,
               COUNT(*) FILTER (WHERE is_dv_flagged) AS dv_n,
               COUNT(*) FILTER (WHERE is_dv_flagged AND is_painful) AS dv_p,
               COUNT(*) FILTER (WHERE NOT COALESCE(is_paediatric,FALSE) AND NOT COALESCE(is_geriatric,FALSE)) AS nor_n,
               COUNT(*) FILTER (WHERE NOT COALESCE(is_paediatric,FALSE) AND NOT COALESCE(is_geriatric,FALSE) AND is_painful) AS nor_p,
               BOOL_AND(dv_wire_state = 'live') AS dv_live
          FROM specialist_wbr.order_fact
         WHERE specialist_id = $1 AND task_status = 3
           AND e_date >= date_trunc('{trunc}', (now() AT TIME ZONE 'Asia/Kolkata')::date)::date - interval '{span}'
         GROUP BY 1 ORDER BY 1
        """,
        specialist_id,
    )
    dv_live = bool(rows) and all(bool(r["dv_live"]) for r in rows)
    periods = [dict(r) for r in rows]
    last = periods[-1]["period"] if periods else None

    def series(key: str, n_col: str, p_col: str, floor: int, live: bool) -> dict:
        pts = []
        for r in periods:
            n = int(r[n_col] or 0)
            pts.append(
                {
                    "period": _iso(r["period"]),
                    "n": n if live else None,
                    "rate": _per_1k(r[p_col], n, floor) if live else None,
                    "is_provisional": r["period"] == last,
                }
            )
        return {
            "key": key,
            "floor": floor,
            "needs_live_wire": not live,
            "n": sum(int(r[n_col] or 0) for r in periods) if live else None,
            "points": pts,
        }

    out_series = [
        series("pediatric", "ped_n", "ped_p", TREND_POINT_FLOOR, True),
        series("geriatric", "ger_n", "ger_p", TREND_POINT_FLOOR, True),
        series("difficult_vein", "dv_n", "dv_p", DV_VPP_FLOOR, dv_live),
        series("normal", "nor_n", "nor_p", TREND_POINT_FLOOR, True),
    ]

    mrows = await conn.fetch(
        """
        SELECT i.intervention_id, i.occurred_on, i.type, i.state_code, c.badge_label, w.wave_no
          FROM specialist_wbr.intervention i
          LEFT JOIN specialist_wbr.cohort c ON c.cohort_id = i.cohort_id
          LEFT JOIN specialist_wbr.cohort_wave w ON w.wave_id = i.wave_id
         WHERE i.specialist_id = $1 AND i.state_code IN (2320, 2330, 2360)
         ORDER BY i.occurred_on
        """,
        specialist_id,
    )
    markers = []
    for r in mrows:
        label = r["type"]
        if r["badge_label"]:
            label = f"{label} · {r['badge_label']}" + (f" wave {r['wave_no']}" if r["wave_no"] else "")
        markers.append(
            {
                "kind": "intervention",
                "id": r["intervention_id"],
                "at": _iso(r["occurred_on"]),
                "type": r["type"],
                "state_code": r["state_code"],
                "label": label,
            }
        )
    dv_rows = await conn.fetch(
        """
        SELECT event_id, occurred_at, state_code, raw_reason
          FROM specialist_wbr.difficult_vein_event
         WHERE specialist_id = $1 AND state_code IN (2420, 2430)
         ORDER BY occurred_at
        """,
        specialist_id,
    )
    for r in dv_rows:
        markers.append(
            {
                "kind": "dv",
                "id": r["event_id"],
                "at": _iso(r["occurred_at"]),
                "type": "difficult_vein",
                "state_code": r["state_code"],
                "label": "Difficult-vein order",
            }
        )
    return {
        "window": window,
        "series": out_series,
        "markers": markers,
        "blocked_on": [] if dv_live else ["MEA-5 difficult-vein feed"],
    }


# ── C6 · exposure ────────────────────────────────────────────────────────────


async def _exposure(conn: Any, specialist_id: int, hub_id: Optional[int]) -> dict:
    row = await conn.fetchrow(
        """
        SELECT COUNT(*) FILTER (WHERE specialist_id = $1) AS n,
               COUNT(*) FILTER (WHERE specialist_id = $1 AND is_paediatric) AS ped,
               COUNT(*) FILTER (WHERE specialist_id = $1 AND is_geriatric) AS ger,
               COUNT(*) FILTER (WHERE specialist_id = $1 AND is_dv_flagged) AS dv,
               BOOL_AND(dv_wire_state = 'live') FILTER (WHERE specialist_id = $1) AS dv_live,
               COUNT(*) FILTER (WHERE $2::bigint IS NOT NULL AND hub_id = $2) AS hub_n,
               COUNT(*) FILTER (WHERE $2::bigint IS NOT NULL AND hub_id = $2 AND is_paediatric) AS hub_ped,
               COUNT(*) FILTER (WHERE $2::bigint IS NOT NULL AND hub_id = $2 AND is_geriatric) AS hub_ger,
               COUNT(*) FILTER (WHERE $2::bigint IS NOT NULL AND hub_id = $2 AND is_dv_flagged) AS hub_dv
          FROM specialist_wbr.order_fact
         WHERE task_status = 3
           AND e_date >= (now() AT TIME ZONE 'Asia/Kolkata')::date - interval '90 days'
           AND (specialist_id = $1 OR ($2::bigint IS NOT NULL AND hub_id = $2))
        """,
        specialist_id,
        hub_id,
    )
    d = dict(row) if row else {}
    n, hub_n = d.get("n"), d.get("hub_n")
    dv_live = bool(d.get("dv_live")) and int(n or 0) > 0
    return {
        "window_days": 90,
        "pediatric": {
            "share": _share(d.get("ped"), n),
            "hub_share": _share(d.get("hub_ped"), hub_n),
            "numerator": int(d.get("ped") or 0),
            "denominator": int(n or 0),
        },
        "geriatric": {
            "share": _share(d.get("ger"), n),
            "hub_share": _share(d.get("hub_ger"), hub_n),
            "numerator": int(d.get("ger") or 0),
            "denominator": int(n or 0),
        },
        "dv": {
            "share": _share(d.get("dv"), n) if dv_live else None,
            "hub_share": _share(d.get("hub_dv"), hub_n) if dv_live else None,
            "numerator": int(d.get("dv") or 0) if dv_live else None,
            "denominator": int(n or 0),
            "needs_live_wire": not dv_live,
        },
        "blocked_on": [] if dv_live else ["MEA-5 difficult-vein feed"],
    }


@router.get("/exposure", summary="Segment share of completed orders, this FieldSpecialist vs hub")
async def get_exposure(
    specialist_id: int,
    ctx: AccessContext = Depends(_REQUIRE_READ_TIER),
    conn: Any = Depends(get_db),
) -> dict:
    ident = await _identity_row(conn, specialist_id)
    return await _exposure(conn, specialist_id, ident.get("hub_id"))


# ── C7 · interventions ───────────────────────────────────────────────────────


async def _interventions(conn: Any, specialist_id: int) -> list[dict]:
    rows = await conn.fetch(
        """
        SELECT i.intervention_id, i.specialist_id, i.occurred_on, i.type, i.remark, i.source,
               i.trainer_id, t.name_full AS trainer_name, ti.emp_id AS trainer_emp_id,
               i.logged_by, i.logged_at, i.supersedes_id, i.superseded_by_id, i.void_reason,
               i.state_code, i.cohort_id, i.wave_id, c.badge_label, w.wave_no,
               s.specialist_id AS superseding_specialist_id,
               p.specialist_id AS superseded_from_specialist_id,
               s.logged_at AS corrected_at
          FROM specialist_wbr.intervention i
          LEFT JOIN TrainingAcademy.trainer_registry t ON t.specialist_id = i.trainer_id
          LEFT JOIN specialist_360.identity ti ON ti.specialist_id = i.trainer_id
          LEFT JOIN specialist_wbr.cohort c ON c.cohort_id = i.cohort_id
          LEFT JOIN specialist_wbr.cohort_wave w ON w.wave_id = i.wave_id
          LEFT JOIN specialist_wbr.intervention s ON s.intervention_id = i.superseded_by_id
          LEFT JOIN specialist_wbr.intervention p ON p.intervention_id = i.supersedes_id
         WHERE i.specialist_id = $1 AND i.state_code IN (2320, 2330, 2360)
         ORDER BY i.occurred_on DESC, i.intervention_id DESC
        """,
        specialist_id,
    )
    out = []
    for r in rows:
        d = dict(r)
        ba = await _before_after(conn, specialist_id, d["occurred_on"])
        reattributed_to = (
            d["superseding_specialist_id"]
            if (d["superseding_specialist_id"] and d["superseding_specialist_id"] != specialist_id)
            else None
        )
        reattributed_from = (
            d["superseded_from_specialist_id"]
            if (d["superseded_from_specialist_id"] and d["superseded_from_specialist_id"] != specialist_id)
            else None
        )
        out.append(
            {
                "intervention_id": d["intervention_id"],
                "occurred_on": _iso(d["occurred_on"]),
                "type": d["type"],
                "remark": d["remark"],
                "source": d["source"],
                "trainer_name": d["trainer_name"],
                "trainer_emp_id": d["trainer_emp_id"],
                "cohort_label": d["badge_label"],
                "wave_no": d["wave_no"],
                "before_rate": ba["painful_before"],
                "after_rate": ba["painful_after"],
                "before_n": ba["before_n"],
                "after_n": ba["after_n"],
                "enough_data": ba["enough_data"],
                "hematoma_before": ba["hematoma_before"],
                "hematoma_after": ba["hematoma_after"],
                "state_code": d["state_code"],
                "supersedes_id": d["supersedes_id"],
                "superseded_by_id": d["superseded_by_id"],
                "void_reason": d["void_reason"],
                "corrected_on": _iso(d["corrected_at"]),
                "reattributed_to": reattributed_to,
                "reattributed_from": reattributed_from,
                "logged_by": d["logged_by"],
                "logged_at": _iso(d["logged_at"]),
            }
        )
    return out


@router.get("/interventions", summary="Interventions and outcomes, newest first")
async def list_interventions(
    specialist_id: int,
    ctx: AccessContext = Depends(_REQUIRE_READ_TIER),
    conn: Any = Depends(get_db),
) -> dict:
    await _ensure_exists(conn, specialist_id)
    return {"rows": await _interventions(conn, specialist_id), "floor": LOW_N_FLOOR}


# ── C11 · training record (R62 dual stream, read-only) ───────────────────────


async def _training_record(conn: Any, specialist_id: int) -> dict:
    states = await conn.fetch(
        """
        SELECT course_name AS course, due_state AS state, expires_on AS valid_until, stream
          FROM specialist_wbr.certification_due_v
         WHERE specialist_id = $1
         ORDER BY course_name
        """,
        specialist_id,
    )
    attempts = await conn.fetch(
        """
        -- MPLE stream: TrainingAcademy.learner_course_snapshot, latest assignment per course.
        -- DISTINCT ON ... ORDER BY assigned_at DESC — never the latest-wave flag (RF-16). Read-only (R66).
        SELECT * FROM (
          SELECT DISTINCT ON (s.employee_code, s.training_name)
                 COALESCE(s.completed_at, s.assigned_at) AS occurred_on,
                 'online'::text AS place,
                 s.training_name AS course,
                 'mple'::text AS stream,
                 NULL::text AS trainer_name, NULL::text AS trainer_emp_id,
                 s.ladder_level AS result,
                 s.avg_assessment_score AS score,
                 (CASE WHEN s.completed_at IS NOT NULL AND cc.validity_months IS NOT NULL
                       THEN ((s.completed_at AT TIME ZONE 'Asia/Kolkata') + (cc.validity_months || ' months')::interval)::date END) AS valid_until,
                 FALSE AS struck, NULL::timestamptz AS corrected_on, NULL::bigint AS attendance_id
            FROM TrainingAcademy.learner_course_snapshot s
            JOIN specialist_360.identity i ON i.emp_id = s.employee_code
            LEFT JOIN TrainingAcademy.course_config cc ON cc.course_name = s.training_name
           WHERE i.specialist_id = $1
           ORDER BY s.employee_code, s.training_name, s.assigned_at DESC
        ) mple
        UNION ALL
        SELECT sess.occurred_at AS occurred_on,
               COALESCE(h.hub_name, sess.place_kind) AS place,
               sess.course_name AS course,
               'in_person'::text AS stream,
               tr.name_full AS trainer_name, ti.emp_id AS trainer_emp_id,
               a.result, a.score,
               (CASE WHEN a.result = 'pass' AND cc.validity_months IS NOT NULL
                     THEN ((sess.occurred_at AT TIME ZONE 'Asia/Kolkata') + (cc.validity_months || ' months')::interval)::date END) AS valid_until,
               (a.superseded_by_id IS NOT NULL) AS struck,
               nxt.logged_at AS corrected_on,
               a.attendance_id
          FROM training_offline.attendance a
          JOIN training_offline.session sess ON sess.session_id = a.session_id
          LEFT JOIN hub_org.hub h ON h.hub_id = sess.place_id AND sess.place_kind = 'hub'
          LEFT JOIN TrainingAcademy.trainer_registry tr ON tr.specialist_id = sess.trainer_specialist_id
          LEFT JOIN specialist_360.identity ti ON ti.specialist_id = sess.trainer_specialist_id
          LEFT JOIN TrainingAcademy.course_config cc ON cc.course_name = sess.course_name
          -- Migration 228 records the correction time on attendance; legacy
          -- corrections have no known timestamp and remain NULL.
          LEFT JOIN training_offline.attendance nxt ON nxt.attendance_id = a.superseded_by_id
         WHERE a.specialist_id = $1 AND a.attended
        ORDER BY occurred_on DESC NULLS LAST
        """,
        specialist_id,
    )
    return {
        "course_states": [
            {"course": r["course"], "state": r["state"], "valid_until": _iso(r["valid_until"]), "stream": r["stream"]}
            for r in states
        ],
        "attempts": [
            {
                "occurred_on": _iso(
                    r["occurred_on"].astimezone(ZoneInfo("Asia/Kolkata")).date()
                    if isinstance(r["occurred_on"], datetime)
                    else r["occurred_on"]
                ),
                "place": r["place"],
                "course": r["course"],
                "stream": r["stream"],
                "trainer_name": r["trainer_name"],
                "trainer_emp_id": r["trainer_emp_id"],
                "result": r["result"],  # trainer's call / MPLE ladder level, displayed as-is (R61)
                "score": float(r["score"]) if r["score"] is not None else None,
                "valid_until": _iso(r["valid_until"]),
                "struck": bool(r["struck"]),
                "corrected_on": _iso(r["corrected_on"]),
            }
            for r in attempts
        ],
    }


@router.get("/training-record", summary="R62 training record: course states + dual-stream attempts")
async def get_training_record(
    specialist_id: int,
    ctx: AccessContext = Depends(_REQUIRE_READ_TIER),
    conn: Any = Depends(get_db),
) -> dict:
    await _ensure_exists(conn, specialist_id)
    return await _training_record(conn, specialist_id)


# ── C12 · below the fold (linked cases + raw-row counts) ─────────────────────


@router.get("/linked-cases", summary="VoC cases linked to this FieldSpecialist's completed orders")
async def get_linked_cases(
    specialist_id: int,
    ctx: AccessContext = Depends(_REQUIRE_READ_TIER),
    conn: Any = Depends(get_db),
) -> dict:
    await _ensure_exists(conn, specialist_id)
    rows = await conn.fetch(
        """
        SELECT voc_case_id, MAX(case_status) AS case_status, MAX(e_date) AS e_date, COUNT(*) AS orders
          FROM specialist_wbr.order_fact
         WHERE specialist_id = $1 AND voc_case_id IS NOT NULL
         GROUP BY voc_case_id ORDER BY MAX(e_date) DESC LIMIT 50
        """,
        specialist_id,
    )
    counts = await conn.fetchrow(
        f"""
        SELECT COUNT(*) AS completed,
               COUNT(*) FILTER (WHERE is_painful) AS painful,
               {covered_num_expr("order_fact")} AS hematomas,
               {covered_den_expr("order_fact")} AS hematoma_den,
               COUNT(*) FILTER (WHERE is_dv_reschedule) AS reschedules,
               BOOL_AND(dv_resch_wire_state = 'live') AS dv_resch_live
          FROM specialist_wbr.order_fact
         WHERE specialist_id = $1 AND task_status = 3 AND e_date >= (now() AT TIME ZONE 'Asia/Kolkata')::date - interval '90 days'
        """,
        specialist_id,
    )
    c = dict(counts) if counts else {}
    hem_cell = resolve_hematoma(
        total_den=int(c.get("completed") or 0),
        covered_den=int(c.get("hematoma_den") or 0),
        covered_num=int(c.get("hematomas") or 0),
        floor=0,  # a raw-rows count, not a rate — no floor suppression applies
    )
    hematoma_live = not hem_cell.needs_live_wire
    resch_live = bool(c.get("dv_resch_live")) and int(c.get("completed") or 0) > 0
    return {
        "cases": [
            {
                "voc_case_id": r["voc_case_id"],
                "case_status": r["case_status"],
                "e_date": _iso(r["e_date"]),
                "orders": r["orders"],
            }
            for r in rows
        ],
        "raw_rows": {
            "window_days": 90,
            "completed_orders": int(c.get("completed") or 0),
            "painful_pricks": int(c.get("painful") or 0),
            "hematomas": hem_cell.numerator,
            "hematoma_wire_state": hem_cell.wire_state,
        },
        "reschedules": (
            {"wire_state": "live", "count": int(c.get("reschedules") or 0), "reason": None, "owner": None}
            if resch_live
            else {"wire_state": "needs_live_wire", "reason": "not yet sourced", "owner": "Scheduler team"}
        ),
        "blocked_on": (["MEA-4 hematoma feed"] if not hematoma_live else [])
        + (["MEA-6 reschedule reason"] if not resch_live else []),
    }


# ── C10 · trainer requests (read list + Acquire / withdraw / decline) ────────


class TrainerRequestBody(BaseModel):
    reason: str

    @field_validator("reason")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("reason is required")
        return v.strip()


class TerminalBody(BaseModel):
    terminal_reason: str

    @field_validator("terminal_reason")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("terminal_reason is required")
        return v.strip()


def _tr_row(r: Any) -> dict:
    d = dict(r)
    for k in ("requested_on", "due_on", "created_at", "updated_at"):
        if k in d:
            d[k] = _iso(d[k])
    return d


@router.get("/trainer-requests", summary="Trainer requests raised for this FieldSpecialist")
async def list_trainer_requests(
    specialist_id: int,
    ctx: AccessContext = Depends(_REQUIRE_READ_TIER),
    conn: Any = Depends(get_db),
) -> dict:
    await _ensure_exists(conn, specialist_id)
    rows = await conn.fetch(
        """
        SELECT request_id, specialist_id, hub_id, city_code, reason, requested_by, requested_on, due_on,
               routed_to_specialist_id, closed_by_intervention_id, terminal_reason, state_code, updated_at
          FROM specialist_wbr.trainer_request
         WHERE specialist_id = $1
         ORDER BY requested_on DESC, request_id DESC
        """,
        specialist_id,
    )
    return {"rows": [_tr_row(r) for r in rows]}


@router.post("/trainer-requests", status_code=201, summary="Acquire a trainer request (4020)")
async def create_trainer_request(
    specialist_id: int,
    body: TrainerRequestBody,
    ctx: AccessContext = Depends(_REQUIRE_HMO),
    conn: Any = Depends(get_db),
) -> dict:
    ident = await _identity_row(conn, specialist_id)
    row = await conn.fetchrow(
        """
        INSERT INTO specialist_wbr.trainer_request (specialist_id, hub_id, city_code, reason, requested_by, state_code)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING request_id, specialist_id, reason, requested_by, requested_on, state_code
        """,
        specialist_id,
        ident.get("hub_id"),
        ident.get("fact_city") or ident.get("master_city"),
        body.reason,
        ctx.email,
        TR_ACTIVE,
    )
    logger.info("trainer_request_acquired specialist_id=%s by=%s", specialist_id, ctx.email)
    return _tr_row(row)


async def _terminal_move(
    conn: Any, *, specialist_id: int, request_id: int, to_state: int, terminal_reason: str, allow: Any
) -> dict:
    async with conn.transaction():
        row = await conn.fetchrow(
            "SELECT * FROM specialist_wbr.trainer_request WHERE request_id = $1 AND specialist_id = $2 FOR UPDATE",
            request_id,
            specialist_id,
        )
        if row is None:
            raise HTTPException(status_code=404, detail="trainer request not found for this FieldSpecialist")
        if row["state_code"] != TR_ACTIVE:
            raise HTTPException(status_code=409, detail=f"request is not active (state {row['state_code']})")
        if not allow(dict(row)):
            raise HTTPException(status_code=403, detail="not permitted on this request")
        out = await conn.fetchrow(
            """
            UPDATE specialist_wbr.trainer_request
               SET state_code = $3, terminal_reason = $4, updated_at = now()
             WHERE request_id = $1 AND specialist_id = $2
            RETURNING request_id, state_code, terminal_reason
            """,
            request_id,
            specialist_id,
            to_state,
            terminal_reason,
        )
    return dict(out)


@router.post("/trainer-requests/{request_id}/withdraw", summary="Withdraw (4030) — requester or HMO and above")
async def withdraw_trainer_request(
    specialist_id: int,
    request_id: int,
    body: TerminalBody,
    ctx: AccessContext = Depends(_REQUIRE_TRAINER),
    conn: Any = Depends(get_db),
) -> dict:
    def allow(row: dict) -> bool:
        return row["requested_by"].lower() == ctx.email.lower() or _rank(ctx) >= TIER_ORDER["hmo"]

    return await _terminal_move(
        conn,
        specialist_id=specialist_id,
        request_id=request_id,
        to_state=TR_WITHDRAWN,
        terminal_reason=body.terminal_reason,
        allow=allow,
    )


@router.post("/trainer-requests/{request_id}/decline", summary="Decline (4040) — routed trainer or HMO and above")
async def decline_trainer_request(
    specialist_id: int,
    request_id: int,
    body: TerminalBody,
    ctx: AccessContext = Depends(_REQUIRE_TRAINER),
    conn: Any = Depends(get_db),
) -> dict:
    async def _is_routed_trainer(row: dict) -> bool:
        if row.get("routed_to_specialist_id") is None:
            return False
        hit = await conn.fetchval(
            "SELECT 1 FROM people.employee WHERE specialist_id = $1 AND lower(company_email) = $2",
            row["routed_to_specialist_id"],
            ctx.email.lower(),
        )
        return bool(hit)

    # Resolve routing before the row lock (one round trip, no await inside allow()).
    pre = await conn.fetchrow(
        "SELECT routed_to_specialist_id FROM specialist_wbr.trainer_request WHERE request_id = $1 AND specialist_id = $2",
        request_id,
        specialist_id,
    )
    routed_ok = await _is_routed_trainer(dict(pre)) if pre else False

    def allow(_row: dict) -> bool:
        return routed_ok or _rank(ctx) >= TIER_ORDER["hmo"]

    return await _terminal_move(
        conn,
        specialist_id=specialist_id,
        request_id=request_id,
        to_state=TR_DECLINED,
        terminal_reason=body.terminal_reason,
        allow=allow,
    )


# ── C8a / C8b · ITV-4 correction (void | re_attribute) — one transaction ─────


class CorrectBody(BaseModel):
    mode: Literal["void", "re_attribute"]
    void_reason: str
    corrected_occurred_on: Optional[date] = None
    corrected_type: Optional[str] = None
    target_specialist_id: Optional[int] = None

    @field_validator("void_reason")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("void_reason is required")
        return v.strip()


@router.post("/interventions/{intervention_id}/correct", summary="ITV-4 supersede: void | re_attribute")
async def correct_intervention(
    specialist_id: int,
    intervention_id: int,
    body: CorrectBody,
    ctx: AccessContext = Depends(_REQUIRE_HMO),
    conn: Any = Depends(get_db),
) -> dict:
    if body.mode == "re_attribute":
        if body.target_specialist_id is None or body.target_specialist_id == specialist_id:
            raise HTTPException(status_code=422, detail="target_specialist_id required and must differ from self")
        await _ensure_exists(conn, body.target_specialist_id)
    async with conn.transaction():
        orig = await conn.fetchrow(
            "SELECT * FROM specialist_wbr.intervention WHERE intervention_id = $1 AND specialist_id = $2 FOR UPDATE",
            intervention_id,
            specialist_id,
        )
        if orig is None:
            raise HTTPException(status_code=404, detail="intervention not found for this FieldSpecialist")
        if orig["state_code"] != ITV_ACTIVE:
            raise HTTPException(status_code=409, detail=f"intervention is not active (state {orig['state_code']})")
        new_specialist = body.target_specialist_id if body.mode == "re_attribute" else specialist_id
        new_id = await conn.fetchval(
            """
            INSERT INTO specialist_wbr.intervention (
              specialist_id, occurred_on, type, remark, cohort_id, wave_id, trainer_id,
              attendance_id, source, logged_by, supersedes_id, void_reason, state_code
            ) VALUES ($1, COALESCE($2, $3), COALESCE($4, $5), $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
            RETURNING intervention_id
            """,
            new_specialist,
            body.corrected_occurred_on,
            orig["occurred_on"],
            body.corrected_type,
            orig["type"],
            orig["remark"],
            orig["cohort_id"],
            orig["wave_id"],
            orig["trainer_id"],
            orig["attendance_id"],
            orig["source"],
            ctx.email,
            intervention_id,
            body.void_reason,
            ITV_ACTIVE,
        )
        # ONLY state_code + superseded_by_id on the original (E5, RF-8). No factual column moves.
        await conn.execute(
            "UPDATE specialist_wbr.intervention SET state_code = $2, superseded_by_id = $3 WHERE intervention_id = $1",
            intervention_id,
            ITV_SUPERSEDED,
            new_id,
        )
    return {
        "original_id": intervention_id,
        "superseding_id": new_id,
        "original_state": ITV_SUPERSEDED,
        "target_specialist_id": body.target_specialist_id if body.mode == "re_attribute" else None,
    }


# ── C9a · mark not-an-intervention (2330) ───────────────────────────────────


class ReasonBody(BaseModel):
    reason: str

    @field_validator("reason")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("reason is required")
        return v.strip()


@router.post(
    "/interventions/{intervention_id}/mark-not-intervention", summary="Mark 2330 — row stays, leaves the verdict"
)
async def mark_not_intervention(
    specialist_id: int,
    intervention_id: int,
    body: ReasonBody,
    ctx: AccessContext = Depends(_REQUIRE_HMO),
    conn: Any = Depends(get_db),
) -> dict:
    async with conn.transaction():
        orig = await conn.fetchrow(
            "SELECT state_code FROM specialist_wbr.intervention WHERE intervention_id = $1 AND specialist_id = $2 FOR UPDATE",
            intervention_id,
            specialist_id,
        )
        if orig is None:
            raise HTTPException(status_code=404, detail="intervention not found for this FieldSpecialist")
        if orig["state_code"] != ITV_ACTIVE:
            raise HTTPException(status_code=409, detail=f"intervention is not active (state {orig['state_code']})")
        await conn.execute(
            "UPDATE specialist_wbr.intervention SET state_code = $2, void_reason = $3 WHERE intervention_id = $1",
            intervention_id,
            ITV_NOT_INTERVENTION,
            f"not_an_intervention by {ctx.email}: {body.reason}",
        )
    return {"intervention_id": intervention_id, "state_code": ITV_NOT_INTERVENTION}


# ── C9b · mark DV event a legitimate clinical refusal (2430) ─────────────────


@router.post(
    "/dv-events/{event_id}/mark-clinical-refusal", summary="Mark 2430 — stays drawn, leaves the avoidance count"
)
async def mark_clinical_refusal(
    specialist_id: int,
    event_id: int,
    body: ReasonBody,
    ctx: AccessContext = Depends(_REQUIRE_HMO),
    conn: Any = Depends(get_db),
) -> dict:
    async with conn.transaction():
        ev = await conn.fetchrow(
            "SELECT state_code FROM specialist_wbr.difficult_vein_event WHERE event_id = $1 AND specialist_id = $2 FOR UPDATE",
            event_id,
            specialist_id,
        )
        if ev is None:
            raise HTTPException(status_code=404, detail="difficult-vein event not found for this FieldSpecialist")
        if ev["state_code"] != DV_ACTIVE:
            raise HTTPException(status_code=409, detail=f"event is not active (state {ev['state_code']})")
        await conn.execute(
            """
            UPDATE specialist_wbr.difficult_vein_event
               SET state_code = $2, classified_by = $3, classified_at = now(), classify_reason = $4
             WHERE event_id = $1
            """,
            event_id,
            DV_CLINICAL_REFUSAL,
            ctx.email,
            body.reason,
        )
    return {"event_id": event_id, "state_code": DV_CLINICAL_REFUSAL}


# ── C14a · CSV floor ─────────────────────────────────────────────────────────


@router.get("/record.csv", summary="CSV of this one FieldSpecialist's record tables")
async def export_record_csv(
    specialist_id: int,
    ctx: AccessContext = Depends(_REQUIRE_READ_TIER),
    conn: Any = Depends(get_db),
) -> StreamingResponse:
    ident = await _identity_row(conn, specialist_id)
    itv = await _interventions(conn, specialist_id)
    tr = await _training_record(conn, specialist_id)
    as_of = datetime.now(timezone.utc)
    hub = ident.get("fact_hub") or ident.get("master_hub") or ""
    city = ident.get("fact_city") or ident.get("master_city") or ""

    rows: list[list[Any]] = []
    for r in itv:
        rows.append(
            [
                "intervention",
                r["occurred_on"],
                r["type"],
                r["remark"] or "",
                r["source"],
                r["trainer_name"] or "",
                r["trainer_emp_id"] or "",
                r["before_rate"],
                r["after_rate"],
                r["before_n"],
                r["after_n"],
                "yes" if r["enough_data"] else "not enough data",
                r["state_code"],
                r["corrected_on"] or "",
            ]
        )
    for a in tr["attempts"]:
        rows.append(
            [
                "training_attempt",
                a["occurred_on"],
                a["course"],
                a["place"] or "",
                a["stream"],
                a["trainer_name"] or "",
                a["trainer_emp_id"] or "",
                "",
                "",
                "",
                "",
                a["result"] or "",
                "struck" if a["struck"] else "",
                a["corrected_on"] or "",
            ]
        )

    def _gen():
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(
            [
                f"# FieldSpecialist record {specialist_id} · {ident['name']} · {hub} · {city} · as of {as_of.isoformat()} · provisional=true"
            ]
        )
        w.writerow(
            [
                "kind",
                "date",
                "course_or_type",
                "remark_or_place",
                "source_or_stream",
                "trainer_name",
                "trainer_emp_id",
                "before_rate_per_1k",
                "after_rate_per_1k",
                "before_n",
                "after_n",
                "verdict_or_result",
                "state",
                "corrected_on",
            ]
        )
        for row in rows:
            w.writerow(row)
        yield buf.getvalue()

    fname = f"specialist_record_{specialist_id}_{as_of.date().isoformat()}.csv"
    return StreamingResponse(
        _gen(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "X-Row-Count": str(len(rows)),
            "Cache-Control": "no-store",
        },
    )


__all__ = ["router"]
