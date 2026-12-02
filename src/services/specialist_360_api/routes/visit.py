"""V2-VISIT trainer visit-plan routes (spec 217, pack V2-VISIT C3a-C7).

Prefix /v1/visit. Reads: due (R60 view), ranking (R7 fact table, live), requests
(entity 40). Writes: decline (4040) and withdraw (4030) on trainer_request only.

Substrate this module reads (all applied in prod, mig 200-212):
  specialist_wbr.certification_due_v   (mig 203, R60)  — due-ness per FieldSpecialist x course
  training_offline.session         (mig 203)       — last in-person session per place
  specialist_wbr.trainer_request       (mig 203)       — entity 40, state codes 4010-4070
  specialist_wbr.order_fact            (mig 201, R7)   — PK (request_id, specialist_id); e_date is
                                                     the window column; is_painful = VPP
  specialist_wbr.build_run             (mig 202)       — as_of / test_excluded envelope

Never touched here: TrainingAcademy.* (read-only through the view), the old hub_org ranked
endpoint, the 90d precomputes, training_offline writes (V2-LOG owns them).
"""

from __future__ import annotations

import csv
import io
import json
import math
from datetime import date, datetime, timedelta
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from src.lib.wbr_metrics.timebase import ist_today
from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.ctx import get_ctx
from src.services.specialist_360_api.deps import get_db
from src.services.specialist_360_api.routes.concentration import _LOW_N_DRAWS, _poisson_ci_95
from src.shared.auth_gate import TIER_ORDER, AccessContext, require_tier

router = APIRouter(
    prefix="/v1/visit",
    tags=["visit"],
    dependencies=[Depends(verify_internal_key), Depends(get_ctx)],
)

# E1a — entity 40 state codes with their chip aliases (lld §1).
REQ_PROVISIONAL = 4010
REQ_PENDING = 4020
REQ_WITHDRAWN = 4030
REQ_DECLINED = 4040
REQ_CLOSED_BY_INTERVENTION = 4050
REQ_SUPERSEDED = 4060
REQ_PURGED = 4070
STATE_ALIAS: dict[int, str] = {
    REQ_PROVISIONAL: "Provisional",
    REQ_PENDING: "pending",
    REQ_WITHDRAWN: "withdrawn",
    REQ_DECLINED: "declined",
    REQ_CLOSED_BY_INTERVENTION: "closed-by-intervention",
    REQ_SUPERSEDED: "Superseded",
    REQ_PURGED: "Purged",
}

SESSION_ACTIVE = 4120  # training_offline.session Active
ORDER_COMPLETED = 3  # order_fact.task_status — Snowflake constant (E1 carve-out, mig 201)
CURRENT_BUILD_RUN_STATES = (3110, 3120, 3130, 3140)

PERIOD_FLOOR = date(2026, 1, 1)  # R5
BOTTOM_SHARE = 0.10  # R9/R12 — fixed policy, never a request parameter
NO_SESSION_DAYS = 180  # "no in-person session in 6 months"
FACT_TABLE_MISSING = "fact table not built"

SENTENCE_SLOT_IDS = (
    "places-needing-visit",
    "recerts-due",
    "never-certified",
    "hubs-no-session-6mo",
    "pending-requests",
    "nearest-place",
    "nearest-due-count",
)


class ReasonBody(BaseModel):
    reason: str


class OptionalReasonBody(BaseModel):
    reason: Optional[str] = None


# --------------------------------------------------------------------------- #
# Scope (R34) — one parameter: national | <city_code> | hmo                     #
# --------------------------------------------------------------------------- #


class Scope:
    """Resolved scope. kind national → no filter; city → city_code; hmo → hub_ids."""

    def __init__(self, kind: str, city_code: Optional[str] = None, hub_ids: Optional[list[int]] = None):
        self.kind = kind
        self.city_code = city_code
        self.hub_ids = hub_ids or []

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind}
        if self.city_code:
            out["city_code"] = self.city_code
        if self.kind == "hmo":
            out["hub_ids"] = self.hub_ids
        return out

    @property
    def params(self) -> tuple[Optional[str], Optional[list[int]]]:
        """($city, $hub_ids) bound in that order by every scoped query; national → (None, None)."""
        if self.kind == "city":
            return self.city_code, None
        if self.kind == "hmo":
            return None, self.hub_ids
        return None, None


def _label(raw: str) -> str:
    return (raw or "national").strip()


async def _caller_specialist_id(conn: Any, email: str) -> Optional[int]:
    """people.employee.company_email → specialist_id (same lookup as routes_shell.py)."""
    if not email or "@" not in email:
        return None
    try:
        return await conn.fetchval(
            "SELECT specialist_id FROM people.employee WHERE company_email = lower($1) LIMIT 1",
            email,
        )
    except Exception:  # noqa: BLE001 — table absent on a partial substrate; caller stays unresolved
        return None


async def _resolve_scope(conn: Any, raw: str, ctx: AccessContext) -> Scope:
    label = _label(raw).lower()
    if label == "national":
        return Scope("national")
    if label in ("hmo", "hubs"):
        specialist_id = await _caller_specialist_id(conn, ctx.email)
        hub_ids: list[int] = []
        city: Optional[str] = None
        if specialist_id is not None:
            rows = await conn.fetch(
                "SELECT hub_id, city_code FROM hub_org.hub WHERE hmo_specialist_id = $1 AND is_active",
                specialist_id,
            )
            hub_ids = [int(r["hub_id"]) for r in rows]
            city = rows[0]["city_code"] if rows else None
        return Scope("hmo", city_code=city, hub_ids=hub_ids)
    return Scope("city", city_code=label.upper())


# --------------------------------------------------------------------------- #
# Envelope (lld §3) — as_of / provisional / test_excluded from build_run        #
# --------------------------------------------------------------------------- #


async def _build_run(conn: Any) -> tuple[Optional[datetime], dict[str, int]]:
    """Latest succeeded build run → (ended_at, test_excluded). Absent → (None, zeros).

    as_of is NEVER now(): the figure is as old as the build that produced it (R20).
    test_excluded is the live count the fact build reported (R42).
    """
    zeros = {"specialist": 0, "hubs": 0}
    try:
        row = await conn.fetchrow(
            """
            SELECT ended_at, reconciliation_result
              FROM specialist_wbr.build_run
             WHERE status = 'succeeded' AND state_code = ANY($1::int[])
             ORDER BY ended_at DESC
             LIMIT 1
            """,
            list(CURRENT_BUILD_RUN_STATES),
        )
    except Exception:  # noqa: BLE001 — build_run absent: honest null, never invented
        return None, zeros
    if row is None:
        return None, zeros
    rec = row["reconciliation_result"] or {}
    if isinstance(rec, str):
        try:
            rec = json.loads(rec)
        except ValueError:
            rec = {}
    te = rec.get("test_excluded") if isinstance(rec, dict) else None
    te = te if isinstance(te, dict) else {}
    return row["ended_at"], {"specialist": int(te.get("specialist") or 0), "hubs": int(te.get("hubs") or 0)}


async def _envelope(conn: Any, scope: Scope, period_until: Optional[date] = None) -> dict[str, Any]:
    as_of, test_excluded = await _build_run(conn)
    if period_until is not None and as_of is not None:
        provisional = (as_of.date() - period_until) < timedelta(days=7)
    else:
        provisional = as_of is None
    return {
        "as_of": as_of.isoformat() if as_of else None,
        "provisional": provisional,
        "scope": scope.as_json(),
        "test_excluded": test_excluded,
    }


def _validate_period(since: Optional[date], until: Optional[date]) -> tuple[date, date]:
    today = ist_today()
    s = since or date(today.year, today.month, 1)
    u = until or today
    if s < PERIOD_FLOOR:
        raise HTTPException(status_code=422, detail="period floor is 2026-01-01 (R5)")
    if u < s:
        raise HTTPException(status_code=422, detail="until must be on or after since")
    return s, u


async def _table_exists(conn: Any, schema: str, table: str) -> bool:
    return bool(
        await conn.fetchval(
            """
            SELECT EXISTS (
              SELECT 1 FROM information_schema.tables
               WHERE table_schema = $1 AND table_name = $2
            )
            """,
            schema,
            table,
        )
    )


async def _order_fact_ready(conn: Any) -> bool:
    return await _table_exists(conn, "specialist_wbr", "order_fact")


def _iso(d: Any) -> Any:
    return d.isoformat() if isinstance(d, (date, datetime)) else d


# --------------------------------------------------------------------------- #
# Tab 1 — Due (C3a, C3b)                                                        #
# --------------------------------------------------------------------------- #

# One FieldSpecialist x mandatory-course row over the R60 view, joined to place. Used by
# the place detail, the due CSV twin and (aggregated) the place list, so the
# three surfaces can never disagree (C7 STOP: twin means same numbers).
_DUE_ROWS_SQL = """
SELECT COALESCE(m.hub_id, 0)::bigint                                     AS place_id,
       COALESCE(h.hub_name, NULLIF(m.hub_name, ''), 'Unassigned')       AS place_name,
       CASE WHEN h.channel = 'occ' THEN 'occ' ELSE 'hub' END              AS place_kind,
       UPPER(COALESCE(h.city_code, m.city_code, ''))                     AS city_code,
       CASE WHEN h.channel = 'occ' THEN 'ServiceHub' ELSE 'At-Home' END          AS channel,
       c.specialist_id, c.emp_id, m.name_canonical AS name,
       c.course_name, c.stream, c.due_state, c.expires_on,
       CASE WHEN c.due_state = 'failed' THEN c.last_completed_at::date END AS failed_on
  FROM specialist_wbr.certification_due_v c
  JOIN specialist.master m ON m.specialist_id = c.specialist_id
  LEFT JOIN hub_org.hub h ON h.hub_id = m.hub_id
 WHERE ($1::text IS NULL OR UPPER(COALESCE(h.city_code, m.city_code, '')) = UPPER($1::text))
   AND ($2::bigint[] IS NULL OR m.hub_id = ANY($2::bigint[]))
   AND ($3::bigint IS NULL OR COALESCE(m.hub_id, 0) = $3::bigint)
 ORDER BY place_name, m.name_canonical, c.course_name
"""


async def _fetch_due_rows(conn: Any, scope: Scope, place_id: Optional[int] = None) -> list[dict[str, Any]]:
    city, hubs = scope.params
    rows = await conn.fetch(_DUE_ROWS_SQL, city, hubs, place_id)
    return [dict(r) for r in rows]


async def _fetch_last_sessions(conn: Any) -> dict[int, date]:
    rows = await conn.fetch(
        """
        SELECT place_id, MAX(occurred_at)::date AS last_on
          FROM training_offline.session
         WHERE state_code = $1 AND superseded_by_id IS NULL
         GROUP BY place_id
        """,
        SESSION_ACTIVE,
    )
    return {int(r["place_id"]): r["last_on"] for r in rows}


async def _fetch_pending_by_place(conn: Any, scope: Scope) -> dict[int, int]:
    city, hubs = scope.params
    rows = await conn.fetch(
        """
        SELECT COALESCE(hub_id, 0)::bigint AS place_id, COUNT(*)::int AS n
          FROM specialist_wbr.trainer_request
         WHERE state_code = $1
           AND ($2::text IS NULL OR UPPER(city_code) = UPPER($2::text))
           AND ($3::bigint[] IS NULL OR hub_id = ANY($3::bigint[]))
         GROUP BY 1
        """,
        REQ_PENDING,
        city,
        hubs,
    )
    return {int(r["place_id"]): int(r["n"]) for r in rows}


def _why(recerts: int, overdue_30: int, never: int) -> str:
    parts = [f"{recerts} recertifications due, {overdue_30} overdue 30+ days"]
    if never:
        parts.append(f"{never} never certified")
    return "; ".join(parts)


async def _fetch_due(conn: Any, scope: Scope) -> dict[str, Any]:
    rows = await _fetch_due_rows(conn, scope)
    last_sessions = await _fetch_last_sessions(conn)
    pending = await _fetch_pending_by_place(conn, scope)
    today = ist_today()

    places: dict[int, dict[str, Any]] = {}
    for r in rows:
        pid = int(r["place_id"])
        p = places.setdefault(
            pid,
            {
                "place_id": pid,
                "place_name": r["place_name"],
                "place_kind": r["place_kind"],
                "city_code": r["city_code"],
                "channel": r["channel"],
                "recerts_due": 0,
                "never_certified": 0,
                "_overdue_30": 0,
            },
        )
        if r["due_state"] == "due":
            p["recerts_due"] += 1
            exp = r["expires_on"]
            if exp is not None and (today - exp).days >= 30:
                p["_overdue_30"] += 1
        elif r["due_state"] == "never":
            p["never_certified"] += 1

    # Places with pending requests but no due rows still need a visit row.
    for pid, n in pending.items():
        if pid not in places and n > 0:
            places[pid] = {
                "place_id": pid,
                "place_name": "Unassigned" if pid == 0 else str(pid),
                "place_kind": "hub",
                "city_code": scope.city_code or "",
                "channel": "At-Home",
                "recerts_due": 0,
                "never_certified": 0,
                "_overdue_30": 0,
            }

    out: list[dict[str, Any]] = []
    for pid, p in places.items():
        last_on = last_sessions.get(pid)
        pr = pending.get(pid, 0)
        due_total = p["recerts_due"] + p["never_certified"] + pr
        out.append(
            {
                "place_id": pid,
                "place_name": p["place_name"],
                "place_kind": p["place_kind"],
                "city_code": p["city_code"],
                "channel": p["channel"],
                "recerts_due": p["recerts_due"],
                "never_certified": p["never_certified"],
                "last_in_person_session_on": _iso(last_on),
                "pending_requests": pr,
                "why": _why(p["recerts_due"], p["_overdue_30"], p["never_certified"]),
                "due_total": due_total,
                "_last_on": last_on,
            }
        )
    # due_total DESC, then last in-person ASC NULLS FIRST (lld §3.1)
    out.sort(key=lambda p: (-p["due_total"], p["_last_on"] is not None, p["_last_on"] or date.min))
    for p in out:
        p.pop("_last_on", None)

    visit_places = [p for p in out if p["due_total"] > 0]
    no_session_cut = today - timedelta(days=NO_SESSION_DAYS)
    hubs_no_session = sum(
        1
        for p in out
        if p["place_kind"] == "hub"
        and (last_sessions.get(p["place_id"]) is None or last_sessions[p["place_id"]] < no_session_cut)
    )
    pending_total = sum(pending.values())
    if out:
        slots: dict[str, Any] = {
            "places-needing-visit": len(visit_places),
            "recerts-due": sum(p["recerts_due"] for p in out),
            "never-certified": sum(p["never_certified"] for p in out),
            "hubs-no-session-6mo": hubs_no_session,
            "pending-requests": pending_total,
            "nearest-place": visit_places[0]["place_name"] if visit_places else None,
            "nearest-due-count": visit_places[0]["due_total"] if visit_places else None,
        }
    else:
        # Empty scope: due counts are unknowable (null, never 0); pending still ships.
        slots = {k: None for k in SENTENCE_SLOT_IDS}
        slots["pending-requests"] = pending_total
    return {"sentence_slots": slots, "places": out, **(await _envelope(conn, scope))}


@router.get("/due")
async def visit_due(
    scope: str = Query("national"),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    sc = await _resolve_scope(conn, scope, ctx)
    try:
        return await _fetch_due(conn, sc)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — substrate missing: 503, never fabricated due-ness
        raise HTTPException(status_code=503, detail=f"visit due substrate unavailable: {exc}") from exc


@router.get("/due/places/{place_id}")
async def visit_due_place(
    place_id: int,
    scope: str = Query("national"),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    sc = await _resolve_scope(conn, scope, ctx)
    try:
        rows = await _fetch_due_rows(conn, sc, place_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"visit due detail substrate unavailable: {exc}") from exc
    if not rows:
        raise HTTPException(status_code=404, detail="place not found in scope")
    first = rows[0]
    place = {k: first[k] for k in ("place_id", "place_name", "place_kind", "city_code", "channel")}
    specialist: dict[int, dict[str, Any]] = {}
    for r in rows:
        item = specialist.setdefault(
            int(r["specialist_id"]),
            {"specialist_id": r["specialist_id"], "emp_id": r["emp_id"], "name": r["name"], "courses": []},
        )
        item["courses"].append(
            {
                "course_name": r["course_name"],
                "stream": r["stream"],
                "due_state": r["due_state"],
                "expires_on": _iso(r["expires_on"]),
                "failed_on": _iso(r["failed_on"]),
                "num_rows": 1,
                "den_rows": 1,
            }
        )
    return {"place": place, "specialist": list(specialist.values()), **(await _envelope(conn, sc))}


# --------------------------------------------------------------------------- #
# Tab 2 — Ranking (C4a, C4b) — live over specialist_wbr.order_fact                  #
# --------------------------------------------------------------------------- #

# Denominator = distinct completed orders (registry: per 1000 completed orders);
# numerators = distinct requests with the flag. is_hematoma is NULL until MEA-4.
_HUB_AGG_SQL = """
SELECT f.hub_id AS place_id,
       COALESCE(h.hub_name, MAX(f.hub_name), 'Unknown')                          AS place_name,
       CASE WHEN h.channel = 'occ' OR MAX(f.channel) = 'ServiceHub' THEN 'occ' ELSE 'hub' END AS place_kind,
       UPPER(COALESCE(h.city_code, MAX(f.city), ''))                              AS city_code,
       COALESCE(MAX(f.channel), '')                                               AS channel,
       MAX(f.hmo_name)                                                            AS hmo_name,
       COUNT(DISTINCT f.request_id)::int                                          AS draws,
       COUNT(DISTINCT f.request_id) FILTER (WHERE f.is_painful)::int              AS vpp_n,
       COUNT(DISTINCT f.request_id) FILTER (WHERE f.is_mpp)::int                  AS mpp_n,
       COUNT(DISTINCT f.request_id) FILTER (WHERE f.is_hematoma)::int             AS hematoma_n,
       COUNT(DISTINCT f.request_id) FILTER (WHERE f.is_hematoma IS NOT NULL)::int AS hematoma_wired,
       COUNT(DISTINCT f.request_id) FILTER (WHERE f.nps IS NOT NULL)::int         AS responses
  FROM specialist_wbr.order_fact f
  LEFT JOIN hub_org.hub h ON h.hub_id = f.hub_id
 WHERE f.e_date >= $1 AND f.e_date <= $2
   AND f.task_status = $3
   AND f.hub_id IS NOT NULL
   AND ($4::text IS NULL OR UPPER(COALESCE(h.city_code, f.city, '')) = UPPER($4::text))
 GROUP BY f.hub_id, h.hub_name, h.channel, h.city_code
"""


def _rate(n: Optional[int], d: int) -> Optional[float]:
    return round(n / d * 1000, 2) if d and n is not None else None


def _score_hub(r: Any) -> dict[str, Any]:
    draws = int(r["draws"] or 0)
    vpp_n, mpp_n = int(r["vpp_n"] or 0), int(r["mpp_n"] or 0)
    hema_wired = int(r["hematoma_wired"] or 0) > 0
    hema_n = int(r["hematoma_n"] or 0) if hema_wired else None
    responses = int(r["responses"] or 0)
    resp_rate = round(responses / draws, 3) if draws else None
    vlo, _ = _poisson_ci_95(vpp_n, draws)
    mlo, _ = _poisson_ci_95(mpp_n, draws)
    hlo = _poisson_ci_95(hema_n, draws)[0] if hema_n is not None else None
    return {
        "place_id": r["place_id"],
        "place_name": r["place_name"],
        "place_kind": r["place_kind"],
        "city_code": r["city_code"],
        "channel": r["channel"],
        "hmo_name": r["hmo_name"],
        "draws": draws,
        # R19 order: VPP · MPP · Hematoma
        "vpp_per_1000": _rate(vpp_n, draws),
        "mpp_per_1000": _rate(mpp_n, draws),
        "hematoma_per_1000": _rate(hema_n, draws),
        "vpp_n": vpp_n,
        "mpp_n": mpp_n,
        "hematoma_n": hema_n,
        "vpp_response_rate": resp_rate,
        "mpp_response_rate": resp_rate,
        "hematoma_response_rate": resp_rate if hema_n is not None else None,
        "vpp_ci_lo": vlo,
        "mpp_ci_lo": mlo,
        "hematoma_ci_lo": hlo,
        "persistence": None,  # needs prior-period runs; null until the persistence build lands
        "contributors": [],  # hub-specialist-contribution ships on the members endpoint
        "rows_num": vpp_n,
        "rows_den": draws,
        "in_city_bottom_10": False,
        "city_rank": None,
        "city_eligible": None,
    }


def _rank_key(p: dict[str, Any]) -> float:
    return p["vpp_ci_lo"] if p["vpp_ci_lo"] is not None else -1.0


def _rank(scored: list[dict[str, Any]], rank_mode: str) -> list[dict[str, Any]]:
    """Rank key = VPP 95% CI lower bound (never the raw rate). bottom = worst first."""
    ordered = sorted(scored, key=_rank_key, reverse=(rank_mode == "bottom"))
    for i, p in enumerate(ordered):
        p["rank"] = i + 1
    return ordered


def _hmo_none_sentence(scope: Scope, mine: list[dict[str, Any]], period_label: str) -> Optional[str]:
    if not mine:
        return None
    lowest = max(mine, key=lambda p: p["city_rank"] or 0)
    city = scope.city_code or "your city"
    return (
        f"None of your {len(mine)} hubs is in {city}'s bottom 10% for {period_label}; "
        f"your lowest, {lowest['place_name']}, ranks {lowest['city_rank']} of {lowest['city_eligible']}."
    )


async def _fetch_ranking(conn: Any, scope: Scope, rank_mode: str, grain: str, s: date, u: date) -> dict[str, Any]:
    if not await _order_fact_ready(conn):
        raise HTTPException(status_code=503, detail=FACT_TABLE_MISSING)
    # HMO scope ranks within the HMO's CITY (never a 10% cut inside a handful of hubs).
    city = scope.city_code if scope.kind in ("city", "hmo") else None
    rows = await conn.fetch(_HUB_AGG_SQL, s, u, ORDER_COMPLETED, city)
    scored, low_n = [], []
    for r in rows:
        if int(r["draws"] or 0) < _LOW_N_DRAWS:
            low_n.append({"place_id": r["place_id"], "place_name": r["place_name"], "draws": int(r["draws"] or 0)})
            continue
        scored.append(_score_hub(r))
    ordered = _rank(scored, rank_mode)
    eligible = len(ordered)
    take = math.ceil(eligible * BOTTOM_SHARE) if eligible else 0
    period_label = f"{s.isoformat()} to {u.isoformat()}"
    hmo_none: Optional[str] = None
    if scope.kind == "hmo":
        bottom_ids = {p["place_id"] for p in ordered[:take]} if rank_mode == "bottom" else set()
        mine = []
        for p in ordered:
            if p["place_id"] in scope.hub_ids:
                p["city_rank"] = p["rank"]
                p["city_eligible"] = eligible
                p["in_city_bottom_10"] = p["place_id"] in bottom_ids
                mine.append(p)
        places = mine
        if rank_mode == "bottom" and not any(p["in_city_bottom_10"] for p in mine):
            hmo_none = _hmo_none_sentence(scope, mine, period_label)
        low_n = [x for x in low_n if x["place_id"] in scope.hub_ids]
    else:
        places = ordered[:take]
    return {
        "policy_line": "Bottom 10% is computed within the active scope.",
        "policy_label": "bottom 10% (fixed policy)",
        "period": {"grain": grain, "since": s.isoformat(), "until": u.isoformat()},
        "hmo_none_sentence": hmo_none,
        "places": places,
        "low_n_excluded": low_n,
        **(await _envelope(conn, scope, period_until=u)),
    }


@router.get("/ranking")
async def visit_ranking(
    scope: str = Query("national"),
    rank_mode: Literal["bottom", "top"] = Query("bottom"),
    grain: Literal["iso_week", "calendar_month", "custom"] = Query("calendar_month"),
    since: Optional[date] = None,
    until: Optional[date] = None,
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    s, u = _validate_period(since, until)
    sc = await _resolve_scope(conn, scope, ctx)
    return await _fetch_ranking(conn, sc, rank_mode, grain, s, u)


_MEMBER_AGG_SQL = """
SELECT f.specialist_id, MAX(f.emp_id) AS emp_id, COALESCE(MAX(f.name), '') AS name,
       COUNT(DISTINCT f.request_id) FILTER (WHERE f.denominator_specialist_id = f.specialist_id)::int AS draws,
       COUNT(DISTINCT f.request_id) FILTER (WHERE f.is_painful)::int  AS vpp_n,
       COUNT(DISTINCT f.request_id) FILTER (WHERE f.is_mpp)::int      AS mpp_n,
       COUNT(DISTINCT f.request_id) FILTER (WHERE f.is_hematoma)::int AS hematoma_n,
       COUNT(DISTINCT f.request_id) FILTER (WHERE f.is_hematoma IS NOT NULL)::int AS hematoma_wired
  FROM specialist_wbr.order_fact f
 WHERE f.hub_id = $1 AND f.e_date >= $2 AND f.e_date <= $3 AND f.task_status = $4
 GROUP BY f.specialist_id
 ORDER BY vpp_n DESC, draws DESC
"""

_LAST_SESSION_BY_SPECIALIST_SQL = """
SELECT DISTINCT ON (a.specialist_id) a.specialist_id, s.occurred_at::date AS on_date, s.course_name
  FROM training_offline.attendance a
  JOIN training_offline.session s ON s.session_id = a.session_id
 WHERE a.specialist_id = ANY($1::bigint[]) AND a.attended AND a.superseded_by_id IS NULL
   AND s.state_code = $2 AND s.superseded_by_id IS NULL
 ORDER BY a.specialist_id, s.occurred_at DESC
"""


@router.get("/ranking/{hub_id}/members")
async def visit_ranking_members(
    hub_id: int,
    since: date,
    until: date,
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    s, u = _validate_period(since, until)
    if not await _order_fact_ready(conn):
        raise HTTPException(status_code=503, detail=FACT_TABLE_MISSING)
    hub_row = await conn.fetchrow(
        """
        SELECT h.hub_id, h.hub_name, h.city_code, h.channel, h.hmo_specialist_id,
               m.name_canonical AS hmo_name
          FROM hub_org.hub h
          LEFT JOIN specialist.master m ON m.specialist_id = h.hmo_specialist_id
         WHERE h.hub_id = $1
        """,
        hub_id,
    )
    if hub_row is None:
        raise HTTPException(status_code=404, detail="hub not found")
    hub = {
        "hub_id": hub_row["hub_id"],
        "hub_name": hub_row["hub_name"],
        "city_code": hub_row["city_code"],
        "channel": "ServiceHub" if hub_row["channel"] == "occ" else "At-Home",
        "hmo_name": hub_row["hmo_name"],
        "hmo_specialist_id": hub_row["hmo_specialist_id"],
    }
    rows = await conn.fetch(_MEMBER_AGG_SQL, hub_id, s, u, ORDER_COMPLETED)
    ids = [int(r["specialist_id"]) for r in rows]
    last: dict[int, Any] = {}
    if ids:
        try:
            for r in await conn.fetch(_LAST_SESSION_BY_SPECIALIST_SQL, ids, SESSION_ACTIVE):
                last[int(r["specialist_id"])] = r
        except Exception:  # noqa: BLE001 — training_offline absent → "none logged"
            last = {}
    total_vpp = sum(int(r["vpp_n"] or 0) for r in rows)
    members = []
    for r in rows:
        draws = int(r["draws"] or 0)
        vpp_n, mpp_n = int(r["vpp_n"] or 0), int(r["mpp_n"] or 0)
        hema_n = int(r["hematoma_n"] or 0) if int(r["hematoma_wired"] or 0) > 0 else None
        li = last.get(int(r["specialist_id"]))
        members.append(
            {
                "specialist_id": r["specialist_id"],
                "emp_id": r["emp_id"],
                "name": r["name"],
                "draws": draws,
                "vpp_per_1000": _rate(vpp_n, draws),
                "mpp_per_1000": _rate(mpp_n, draws),
                "hematoma_per_1000": _rate(hema_n, draws),
                "dv_vpp_per_1000": None,
                "dv_reschedules_per_1000": None,
                "dv_status": "NEEDS_LIVE_WIRE",
                "last_intervention_on": _iso(li["on_date"]) if li else None,
                "last_intervention_course": li["course_name"] if li else None,
                "rows_num": vpp_n,
                "rows_den": draws,
                "share_pct": round(vpp_n / total_vpp * 100, 1) if total_vpp else None,
                "contribution_count": vpp_n,
            }
        )
    sc = Scope("city", city_code=hub_row["city_code"])
    return {"hub": hub, "members": members, **(await _envelope(conn, sc, period_until=u))}


# --------------------------------------------------------------------------- #
# Tab 3 — Requests (C6) — read + decline/withdraw                               #
# --------------------------------------------------------------------------- #


async def _fetch_requests(conn: Any, scope: Scope, state: str, ctx: AccessContext) -> dict[str, Any]:
    state_filter = None if state == "all" else int(state)
    city, hubs = scope.params
    rows = await conn.fetch(
        """
        SELECT r.request_id, r.requested_on, r.specialist_id, m.name_canonical AS specialist_name,
               r.hub_id, h.hub_name, r.city_code, r.reason, r.requested_by, r.due_on,
               r.routed_to_specialist_id, t.name_canonical AS routed_to_name,
               r.state_code, r.terminal_reason, r.closed_by_intervention_id
          FROM specialist_wbr.trainer_request r
          LEFT JOIN specialist.master m ON m.specialist_id = r.specialist_id
          LEFT JOIN specialist.master t ON t.specialist_id = r.routed_to_specialist_id
          LEFT JOIN hub_org.hub h ON h.hub_id = r.hub_id
         WHERE ($1::int IS NULL OR r.state_code = $1)
           AND ($2::text IS NULL OR UPPER(r.city_code) = UPPER($2::text))
           AND ($3::bigint[] IS NULL OR r.hub_id = ANY($3::bigint[]))
         ORDER BY r.requested_on DESC
        """,
        state_filter,
        city,
        hubs,
    )
    caller_rank = TIER_ORDER.get(ctx.tier, 0)
    trainer_present = caller_rank >= TIER_ORDER["trainer"]
    caller_specialist_id = await _caller_specialist_id(conn, ctx.email) if trainer_present else None
    out = []
    for r in rows:
        d = dict(r)
        d["requested_on"] = _iso(d["requested_on"])
        d["due_on"] = _iso(d["due_on"])
        code = int(r["state_code"])
        d["state_code"] = code
        d["state_alias"] = STATE_ALIAS.get(code, str(code))
        d["can_decline"] = bool(
            code == REQ_PENDING
            and trainer_present
            and caller_specialist_id is not None
            and r["routed_to_specialist_id"] == caller_specialist_id
        )
        d["can_withdraw"] = bool(code == REQ_PENDING and (r["requested_by"] or "").lower() == ctx.email.lower())
        out.append(d)
    return {
        "requests": out,
        "write_gate": {"trainer_tier_present": trainer_present},
        **(await _envelope(conn, scope)),
    }


@router.get("/requests")
async def visit_requests(
    scope: str = Query("national"),
    state: Literal["4020", "all"] = Query("4020"),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    sc = await _resolve_scope(conn, scope, ctx)
    try:
        return await _fetch_requests(conn, sc, state, ctx)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"visit requests substrate unavailable: {exc}") from exc


_TERMINAL_UPDATE_SQL = """
UPDATE specialist_wbr.trainer_request
   SET state_code = $2, terminal_reason = $3, updated_at = now()
 WHERE request_id = $1 AND state_code = $4
RETURNING updated_at
"""


@router.post("/requests/{request_id}/decline", dependencies=[Depends(require_tier("trainer"))])
async def decline_request(
    request_id: int,
    body: ReasonBody,
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    reason = (body.reason or "").strip()
    if not reason:
        raise HTTPException(status_code=422, detail="reason is required (R58)")
    row = await conn.fetchrow(
        "SELECT request_id, routed_to_specialist_id, state_code FROM specialist_wbr.trainer_request WHERE request_id = $1",
        request_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="request not found")
    caller_specialist_id = await _caller_specialist_id(conn, ctx.email)
    if caller_specialist_id is None or row["routed_to_specialist_id"] != caller_specialist_id:
        raise HTTPException(status_code=403, detail="only the routed trainer may decline this request (R58)")
    if int(row["state_code"]) != REQ_PENDING:
        raise HTTPException(status_code=409, detail="request is not pending")
    updated = await conn.fetchval(_TERMINAL_UPDATE_SQL, request_id, REQ_DECLINED, reason, REQ_PENDING)
    if updated is None:
        raise HTTPException(status_code=409, detail="request is not pending")
    return {
        "request_id": request_id,
        "state_code": REQ_DECLINED,
        "terminal_reason": reason,
        "updated_at": _iso(updated),
    }


@router.post("/requests/{request_id}/withdraw")
async def withdraw_request(
    request_id: int,
    body: OptionalReasonBody,
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    row = await conn.fetchrow(
        "SELECT request_id, requested_by, state_code FROM specialist_wbr.trainer_request WHERE request_id = $1",
        request_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="request not found")
    is_requester = (row["requested_by"] or "").lower() == ctx.email.lower()
    break_glass = TIER_ORDER.get(ctx.tier, 0) >= TIER_ORDER["rbac_admin"]
    if not (is_requester or break_glass):
        raise HTTPException(status_code=403, detail="only the requester (or break-glass) may withdraw")
    if int(row["state_code"]) != REQ_PENDING:
        raise HTTPException(status_code=409, detail="request is not pending")
    reason = (body.reason or "").strip() or "subject_exited"
    updated = await conn.fetchval(_TERMINAL_UPDATE_SQL, request_id, REQ_WITHDRAWN, reason, REQ_PENDING)
    if updated is None:
        raise HTTPException(status_code=409, detail="request is not pending")
    return {
        "request_id": request_id,
        "state_code": REQ_WITHDRAWN,
        "terminal_reason": reason,
        "updated_at": _iso(updated),
    }


# --------------------------------------------------------------------------- #
# CSV twins (C7) — same query functions as the JSON tabs, never a recompute     #
# --------------------------------------------------------------------------- #

_DUE_CSV_COLUMNS = [
    "place",
    "city",
    "channel",
    "specialist_id",
    "emp_id",
    "name",
    "course_name",
    "stream",
    "due_state",
    "expires_on",
    "failed_on",
    "as_of",
    "scope",
    "test_excluded_specialists",
    "test_excluded_hubs",
]
_RANKING_CSV_COLUMNS = [
    "rank",
    "place_id",
    "place_name",
    "place_kind",
    "city_code",
    "channel",
    "hmo_name",
    "draws",
    "vpp_per_1000",
    "mpp_per_1000",
    "hematoma_per_1000",
    "vpp_n",
    "mpp_n",
    "hematoma_n",
    "vpp_response_rate",
    "mpp_response_rate",
    "hematoma_response_rate",
    "vpp_ci_lo",
    "mpp_ci_lo",
    "hematoma_ci_lo",
    "persistence",
    "rows_num",
    "rows_den",
    "in_city_bottom_10",
    "city_rank",
    "city_eligible",
    "as_of",
    "scope",
]
_REQUESTS_CSV_COLUMNS = [
    "request_id",
    "requested_on",
    "specialist_id",
    "specialist_name",
    "hub_id",
    "hub_name",
    "city_code",
    "reason",
    "requested_by",
    "due_on",
    "routed_to_specialist_id",
    "routed_to_name",
    "state_code",
    "state_alias",
    "terminal_reason",
    "closed_by_intervention_id",
    "as_of",
    "scope",
]


def _csv_response(columns: list[str], rows: list[dict[str, Any]], filename: str) -> StreamingResponse:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    text = buf.getvalue()
    buf.close()
    return StreamingResponse(
        iter([text]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Row-Count": str(len(rows)),
            "Cache-Control": "no-store",
        },
    )


@router.get("/export.csv")
async def visit_export_csv(
    tab: Literal["due", "ranking", "requests"] = Query(...),
    scope: str = Query("national"),
    state: Literal["4020", "all"] = Query("4020"),
    rank_mode: Literal["bottom", "top"] = Query("bottom"),
    grain: Literal["iso_week", "calendar_month", "custom"] = Query("calendar_month"),
    since: Optional[date] = None,
    until: Optional[date] = None,
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> StreamingResponse:
    sc = await _resolve_scope(conn, scope, ctx)
    scope_label = _label(scope)
    if tab == "due":
        try:
            rows = await _fetch_due_rows(conn, sc)
            env = await _envelope(conn, sc)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"visit due substrate unavailable: {exc}") from exc
        out = [
            {
                "place": r["place_name"],
                "city": r["city_code"],
                "channel": r["channel"],
                "specialist_id": r["specialist_id"],
                "emp_id": r["emp_id"],
                "name": r["name"],
                "course_name": r["course_name"],
                "stream": r["stream"],
                "due_state": r["due_state"],
                "expires_on": _iso(r["expires_on"]),
                "failed_on": _iso(r["failed_on"]),
                "as_of": env["as_of"],
                "scope": scope_label,
                "test_excluded_specialists": env["test_excluded"]["specialist"],
                "test_excluded_hubs": env["test_excluded"]["hubs"],
            }
            for r in rows
        ]
        columns = _DUE_CSV_COLUMNS
    elif tab == "requests":
        try:
            payload = await _fetch_requests(conn, sc, state, ctx)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"visit requests substrate unavailable: {exc}") from exc
        env = payload
        out = [{**r, "as_of": payload["as_of"], "scope": scope_label} for r in payload["requests"]]
        columns = _REQUESTS_CSV_COLUMNS
    else:
        s, u = _validate_period(since, until)
        payload = await _fetch_ranking(conn, sc, rank_mode, grain, s, u)  # 503 gate applies as on the tab
        env = payload
        out = [{**p, "as_of": payload["as_of"], "scope": scope_label} for p in payload["places"]]
        columns = _RANKING_CSV_COLUMNS
    as_of_tag = (env.get("as_of") or "no-build")[:19].replace(":", "")
    return _csv_response(columns, out, f"visit-{tab}-{scope_label}-{as_of_tag}.csv")
