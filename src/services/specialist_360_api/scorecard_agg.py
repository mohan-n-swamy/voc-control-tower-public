"""V2-SCORECARD server-side aggregation over specialist_wbr.order_fact (lld §7).

One aggregation feeds /summary, /table and /export.csv, so the screen, its
sentence and its CSV twin cannot disagree (hld §6 second cut). Reads only.

Sources (all read-only):
  specialist_wbr.order_fact          performance legs + NPS (entity 30; 503 upstream if absent)
  penalty.event                  grooming split by issue_type (registry grooming-violations)
  request_journey.journey        ontime_pct — expression copied VERBATIM from
                                 src/services/hub_org_api/routes.py:253-256 (R30/R53)
  hub_org.hub / hub_org.city     unit register; hmo_specialist_id is the HMO→hub map (G-10)
  hub_org.hub_specialists            roster, so rostered FieldSpecialist with no draws stay as rows (R41)
  specialist_360.identity            HMO display name (G-10: identity, never the master-table HMO email path)
  people.employee / hierarchy_v  LM by position (R38/R39)
  specialist_wbr.intervention        below-the-fold list (entity 23, V2-WAVES mig 200)
  specialist_wbr.build_run           as-of stamp + test_excluded (R42)

Never: the ranked-hubs endpoints, roster denominators, or 90d precomputes.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any

from src.lib.wbr_metrics.wire import (
    covered_den_expr,
    covered_num_expr,
    resolve_hematoma,
)
from src.services.specialist_360_api.scorecard_rows import (
    DUTY_LEG_ORDER,
    duties_below,
    duty_needs_action,
    empty_agg,
    gap_legs,
    legs_for,
    merge_agg,
    rank_position,
    rows_city,
    rows_hmo,
    rows_national,
)

# Copied verbatim from src/services/hub_org_api/routes.py:253-256 (the locked
# registry definition of ontime-pct, 15-minute grace). Do not edit; do not call
# the endpoint that owns it.
ONTIME_PCT_SQL = """CASE WHEN COUNT(j.arrival_delay_minutes) > 0
                      THEN ROUND(100.0 * COUNT(*) FILTER (WHERE j.arrival_delay_minutes <= 15)::numeric
                                          / GREATEST(COUNT(j.arrival_delay_minutes), 1), 2)
                      ELSE NULL END"""

CHANNEL_AT_HOME = "At-Home"
CHANNEL_OCC = "ServiceHub"

# Resolved by POSITION in people.hierarchy_v; designation codes only label the role.
# Mirrors src/services/people_api/routes_shell.py (pinned by test) — never a string
# match on "Area Sales Manager" (DES_655 is a different chain, R38).
LM_DESIGNATIONS = {"DES_626", "DES_231"}
CITY_HEAD_DESIGNATIONS = {"DES_379", "DES_632", "DES_837"}


# --------------------------------------------------------------------------- #
# Period                                                                        #
# --------------------------------------------------------------------------- #


def period_bounds(period_type: str, period_start: date, period_end: date | None) -> tuple[date, date]:
    """Half-open [start, end). week = 7 days; month = calendar month; custom needs end."""
    if period_type == "week":
        return period_start, period_start + timedelta(days=7)
    if period_type == "month":
        first = period_start.replace(day=1)
        nxt = first.replace(year=first.year + 1, month=1) if first.month == 12 else first.replace(month=first.month + 1)
        return first, nxt
    if period_end is None:
        raise ValueError("period_end is required for period_type=custom")
    return period_start, period_end + timedelta(days=1)


def is_provisional(period_end_exclusive: date, as_of: datetime | None) -> bool:
    """R20: the latest period is provisional — period end within 7 days of as-of.
    No as-of stamp at all means nothing has settled: provisional."""
    if as_of is None:
        return True
    return period_end_exclusive > (as_of.date() - timedelta(days=7))


# --------------------------------------------------------------------------- #
# Reads                                                                         #
# --------------------------------------------------------------------------- #


async def relation_exists(conn: Any, name: str) -> bool:
    try:
        return bool(await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", name))
    except Exception:
        return False


async def latest_build_run(conn: Any) -> dict[str, Any]:
    """as_of + test_excluded from the newest succeeded build run; None fields when unwired."""
    out: dict[str, Any] = {"as_of": None, "test_excluded": {"specialist": None, "hubs": None}}
    if not await relation_exists(conn, "specialist_wbr.build_run"):
        return out
    row = await conn.fetchrow(
        """
        SELECT ended_at, reconciliation_result
          FROM specialist_wbr.build_run
         WHERE status = 'succeeded'
         ORDER BY ended_at DESC
         LIMIT 1
        """
    )
    if row is None:
        return out
    out["as_of"] = row["ended_at"]
    rec = row["reconciliation_result"]
    if isinstance(rec, str):
        import json

        try:
            rec = json.loads(rec)
        except ValueError:
            rec = None
    if isinstance(rec, dict) and isinstance(rec.get("test_excluded"), dict):
        te = rec["test_excluded"]
        out["test_excluded"] = {
            "specialist": te.get("specialist") if isinstance(te.get("specialist"), int) else None,
            "hubs": te.get("hubs") if isinstance(te.get("hubs"), int) else None,
        }
    return out


async def fetch_hubs(conn: Any, city_code: str | None = None) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """
        SELECT h.hub_id, h.hub_name, h.city_code, c.city_name, h.channel, h.hmo_specialist_id,
               i.name_canonical AS hmo_name,
               (pe.person_id IS NOT NULL) AS hmo_resolved
          FROM hub_org.hub h
          JOIN hub_org.city c ON c.city_code = h.city_code
          LEFT JOIN specialist_360.identity i ON i.specialist_id = h.hmo_specialist_id AND NOT i.is_deleted
          LEFT JOIN people.employee pe ON pe.specialist_id = h.hmo_specialist_id
         WHERE h.is_active
           AND ($1::text IS NULL OR h.city_code = $1)
         ORDER BY h.city_code, h.hub_name
        """,
        city_code,
    )
    return [dict(r) for r in rows]


async def fetch_cities(conn: Any) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT city_code, city_name FROM hub_org.city WHERE is_active ORDER BY city_name")
    return [dict(r) for r in rows]


async def fetch_fact_rows(conn: Any, start: date, end: date, city_code: str | None = None) -> list[dict[str, Any]]:
    """Per (FieldSpecialist, hub, city, HMO, channel) counts in the window. Numerators are
    (request_id, specialist_id) events (the fact's grain); the denominator is
    orders-completed where specialist_id = denominator_specialist_id (registry)."""
    rows = await conn.fetch(
        f"""
        SELECT f.specialist_id, f.hub_id, f.city, f.hmo_specialist_id, f.channel,
               MAX(f.name)   AS name,
               MAX(f.emp_id) AS emp_id,
               COUNT(DISTINCT f.request_id) FILTER (WHERE f.task_status = 3 AND f.specialist_id = f.denominator_specialist_id) AS orders,
               COUNT(*) FILTER (WHERE f.is_painful AND f.task_status = 3)  AS painful,
               COUNT(*) FILTER (WHERE f.is_mpp AND f.task_status = 3)      AS mpp,
               {covered_num_expr("f")} AS hematoma,
               {covered_den_expr("f")} AS hematoma_den,
               SUM(f.nps) FILTER (WHERE f.nps IS NOT NULL)                 AS nps_sum,
               COUNT(*) FILTER (WHERE f.nps IS NOT NULL)                   AS nps_n,
               COUNT(*) FILTER (WHERE f.is_painful AND f.task_status = 3 AND (f.is_paediatric OR f.is_geriatric)) AS painful_ped_ger
          FROM specialist_wbr.order_fact f
         WHERE f.e_date >= $1 AND f.e_date < $2
           AND ($3::text IS NULL OR f.city = $3)
         GROUP BY 1, 2, 3, 4, 5
        """,
        start,
        end,
        city_code,
    )
    return [dict(r) for r in rows]


async def fetch_grooming(conn: Any, start: date, end: date) -> dict[int, dict[str, int]]:
    if not await relation_exists(conn, "penalty.event"):
        return {}
    rows = await conn.fetch(
        """
        SELECT e.specialist_id, e.issue_type, COUNT(*) AS n
          FROM penalty.event e
         WHERE e.category = 'grooming' AND e.is_active
           AND e.penalty_date >= $1 AND e.penalty_date < $2
           AND e.specialist_id IS NOT NULL
         GROUP BY 1, 2
        """,
        start,
        end,
    )
    out: dict[int, dict[str, int]] = defaultdict(dict)
    for r in rows:
        out[int(r["specialist_id"])][str(r["issue_type"])] = int(r["n"])
    return out


async def fetch_ontime(conn: Any, start: date, end: date) -> dict[int, tuple[int, int]]:
    if not await relation_exists(conn, "request_journey.journey"):
        return {}
    rows = await conn.fetch(
        f"""
        SELECT j.specialist_id,
               COUNT(*) FILTER (WHERE j.arrival_delay_minutes <= 15) AS ontime_num,
               COUNT(j.arrival_delay_minutes)                        AS ontime_den,
               {ONTIME_PCT_SQL} AS ontime_pct
          FROM request_journey.journey j
         WHERE j.specialist_id IS NOT NULL
           AND j.created_at >= $1 AND j.created_at < $2
         GROUP BY 1
        """,
        datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc),
        datetime.combine(end, datetime.min.time(), tzinfo=timezone.utc),
    )
    return {int(r["specialist_id"]): (int(r["ontime_num"] or 0), int(r["ontime_den"] or 0)) for r in rows}


async def fetch_roster(conn: Any, hub_ids: list[int]) -> list[dict[str, Any]]:
    if not hub_ids:
        return []
    rows = await conn.fetch(
        "SELECT hub_id, specialist_id, emp_id, name, is_hmo FROM hub_org.hub_specialists WHERE hub_id = ANY($1::bigint[])",
        hub_ids,
    )
    return [dict(r) for r in rows]


async def fetch_interventions(conn: Any, specialist_ids: list[int], start: date, end: date) -> list[dict[str, Any]] | None:
    """Entity 23 rows in the window; None when the table is not on this environment."""
    if not await relation_exists(conn, "specialist_wbr.intervention"):
        return None
    if not specialist_ids:
        return []
    rows = await conn.fetch(
        """
        SELECT i.intervention_id, i.specialist_id, i.occurred_on, i.type, i.remark, i.logged_by, i.source, i.state_code
          FROM specialist_wbr.intervention i
         WHERE i.specialist_id = ANY($1::bigint[])
           AND i.occurred_on >= $2 AND i.occurred_on < $3
           AND i.superseded_by_id IS NULL
         ORDER BY i.occurred_on DESC, i.intervention_id DESC
         LIMIT 200
        """,
        specialist_ids,
        start,
        end,
    )
    return [dict(r) for r in rows]


async def fetch_painful_by_specialist(conn: Any, specialist_ids: list[int], start: date, end: date) -> dict[int, int]:
    if not specialist_ids:
        return {}
    rows = await conn.fetch(
        """
        SELECT f.specialist_id, COUNT(*) FILTER (WHERE f.is_painful AND f.task_status = 3) AS painful
          FROM specialist_wbr.order_fact f
         WHERE f.specialist_id = ANY($1::bigint[]) AND f.e_date >= $2 AND f.e_date < $3
         GROUP BY 1
        """,
        specialist_ids,
        start,
        end,
    )
    return {int(r["specialist_id"]): int(r["painful"] or 0) for r in rows}


async def resolve_lm(conn: Any, city_code: str) -> dict[str, Any] | None:
    """The manager most of the city's HMOs report to, by position in hierarchy_v."""
    row = await conn.fetchrow(
        """
        SELECT hv.manager_person_id AS person_id, hv.manager_resolved_name AS name, COUNT(*) AS n
          FROM hub_org.hub h
          JOIN people.employee e ON e.specialist_id = h.hmo_specialist_id
          JOIN people.hierarchy_v hv ON hv.person_id = e.person_id
         WHERE h.is_active AND h.city_code = $1 AND hv.manager_person_id IS NOT NULL
         GROUP BY 1, 2
         ORDER BY n DESC
         LIMIT 1
        """,
        city_code,
    )
    return dict(row) if row else None


# --------------------------------------------------------------------------- #
# Per-FieldSpecialist records for one window                                             #
# --------------------------------------------------------------------------- #


def _fold_specialist_records(
    fact_rows: list[dict[str, Any]],
    grooming: dict[int, dict[str, int]],
    ontime: dict[int, tuple[int, int]],
    hubs: list[dict[str, Any]],
    roster: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """One record per FieldSpecialist: counts summed across their fact rows, attributed to the
    (hub, city, HMO, channel) with the most orders. Rostered FieldSpecialist with no fact
    rows are added with zero counts and drew=False (R41: never omitted)."""
    hub_by_id = {int(h["hub_id"]): h for h in hubs}
    recs: dict[int, dict[str, Any]] = {}
    for r in fact_rows:
        eid = int(r["specialist_id"])
        rec = recs.get(eid)
        if rec is None:
            rec = {
                **empty_agg(),
                "specialist_id": eid,
                "name": r.get("name"),
                "emp_id": r.get("emp_id"),
                "hub_id": None,
                "city": None,
                "hmo_specialist_id": None,
                "channel": None,
                "drew": False,
                "painful_ped_ger": 0,
                "_best_orders": -1,
            }
            recs[eid] = rec
        merge_agg(rec, {**r, "specialist_id": eid})
        rec["painful_ped_ger"] += int(r.get("painful_ped_ger") or 0)
        if int(r.get("orders") or 0) > rec["_best_orders"]:
            rec["_best_orders"] = int(r.get("orders") or 0)
            rec["hub_id"] = r.get("hub_id")
            rec["city"] = r.get("city")
            rec["hmo_specialist_id"] = r.get("hmo_specialist_id")
            rec["channel"] = r.get("channel")
        rec["drew"] = rec["drew"] or int(r.get("orders") or 0) > 0
    for ro in roster:
        eid = int(ro["specialist_id"])
        hub = hub_by_id.get(int(ro["hub_id"])) if ro.get("hub_id") is not None else None
        if eid not in recs:
            recs[eid] = {
                **empty_agg(),
                "specialist_id": eid,
                "name": ro.get("name"),
                "emp_id": ro.get("emp_id"),
                "hub_id": ro.get("hub_id"),
                "city": hub["city_code"] if hub else None,
                "hmo_specialist_id": hub["hmo_specialist_id"] if hub else None,
                "channel": (CHANNEL_OCC if hub and hub["channel"] == "occ" else CHANNEL_AT_HOME) if hub else None,
                "drew": False,
                "painful_ped_ger": 0,
                "_best_orders": 0,
            }
        recs[eid]["specialist"].add(eid)
    for eid, rec in recs.items():
        rec["grooming"] = dict(rec["grooming"])
        for issue, n in grooming.get(eid, {}).items():
            rec["grooming"][issue] = rec["grooming"].get(issue, 0) + n
        num, den = ontime.get(eid, (0, 0))
        rec["ontime_num"], rec["ontime_den"] = num, den
        if rec["painful"] > 0:
            rec["painful_people"].add(eid)
        rec.pop("_best_orders", None)
    return recs


def _agg_of(records: list[dict[str, Any]]) -> dict[str, Any]:
    agg = empty_agg()
    for r in records:
        merge_agg(agg, r)
    return agg


def _specialist_row(
    rec: dict[str, Any], peer: dict[str, Any], interventions_by_specialist: dict[int, int], hub_name: str | None
) -> dict[str, Any]:
    legs = legs_for(rec, peer, no_draws=not rec.get("drew"))
    flagged = duty_needs_action(legs)
    logged = interventions_by_specialist.get(int(rec["specialist_id"]))
    standing = None
    if flagged:
        standing = "no intervention logged" if not logged else "intervention logged"
    return {
        "specialist_id": rec["specialist_id"],
        "name": rec.get("name") or f"FieldSpecialist {rec['specialist_id']}",
        "emp_id": rec.get("emp_id"),
        "hub_name": hub_name,
        "drew": bool(rec.get("drew")),
        "legs": legs,
        "flagged": flagged,
        "persistent": None,  # persistence needs a prior-window comparison per FieldSpecialist — not derived here
        "intervention_logged": None if logged is None else bool(logged),
        "standing": standing,
    }


# --------------------------------------------------------------------------- #
# Window load                                                                   #
# --------------------------------------------------------------------------- #


async def load_window(conn: Any, start: date, end: date, city_code: str | None) -> dict[str, Any]:
    hubs = await fetch_hubs(conn, city_code)
    hub_ids = [int(h["hub_id"]) for h in hubs]
    fact_rows = await fetch_fact_rows(conn, start, end, city_code)
    grooming = await fetch_grooming(conn, start, end)
    ontime = await fetch_ontime(conn, start, end)
    roster = await fetch_roster(conn, hub_ids)
    records = _fold_specialist_records(fact_rows, grooming, ontime, hubs, roster)
    interventions = await fetch_interventions(conn, list(records.keys()), start, end)
    by_specialist: dict[int, int] = defaultdict(int)
    for it in interventions or []:
        by_specialist[int(it["specialist_id"])] += 1
    return {
        "hubs": hubs,
        "records": records,
        "interventions": interventions,
        "interventions_by_specialist": dict(by_specialist),
        "start": start,
        "end": end,
    }


def _hub_name(hubs: list[dict[str, Any]], hub_id: Any) -> str | None:
    for h in hubs:
        if hub_id is not None and int(h["hub_id"]) == int(hub_id):
            return str(h["hub_name"])
    return None


def _city_name(hubs: list[dict[str, Any]], city_code: str | None) -> str | None:
    for h in hubs:
        if h["city_code"] == city_code:
            return str(h["city_name"])
    return None


# --------------------------------------------------------------------------- #
# HMO grain                                                                     #
# --------------------------------------------------------------------------- #


def build_hmo(win: dict[str, Any], hmo_specialist_id: int, hmo_hub_ids: list[int], city_code: str) -> dict[str, Any]:
    recs = win["records"]
    hubs = win["hubs"]
    own = [r for r in recs.values() if int(r["specialist_id"]) == int(hmo_specialist_id)]
    team = [
        r
        for r in recs.values()
        if int(r["specialist_id"]) != int(hmo_specialist_id)
        and (
            (r.get("hmo_specialist_id") is not None and int(r["hmo_specialist_id"]) == int(hmo_specialist_id))
            or (r.get("hub_id") is not None and int(r["hub_id"]) in set(hmo_hub_ids) and not r.get("drew"))
        )
    ]
    city_recs = [r for r in recs.values() if r.get("city") == city_code and r.get("channel") == CHANNEL_AT_HOME]
    own_agg, team_agg, city_agg = _agg_of(own), _agg_of(team), _agg_of(city_recs)
    you_legs = legs_for(own_agg, city_agg)
    team_legs = legs_for(team_agg, city_agg)
    city_legs = legs_for(city_agg, None)
    gaps = gap_legs(team_legs, city_legs)

    specialist_rows = [
        _specialist_row(r, city_agg, win["interventions_by_specialist"], _hub_name(hubs, r.get("hub_id")))
        for r in sorted(team, key=lambda r: (not r.get("drew"), -(r.get("orders") or 0), str(r.get("name"))))
    ]
    # Flagged rows first (state 2 of the design), then by draws.
    specialist_rows.sort(key=lambda e: (0 if e["flagged"] else 1))

    # Rank in city: the HMO's hubs among the city's At-Home hubs on the VPP CI lower bound.
    by_hub: dict[str, dict[str, Any]] = {}
    for h in hubs:
        if h["city_code"] != city_code or h["channel"] != "at_home":
            continue
        hub_recs = [r for r in city_recs if r.get("hub_id") is not None and int(r["hub_id"]) == int(h["hub_id"])]
        by_hub[str(h["hub_id"])] = legs_for(_agg_of(hub_recs), None)["vpp-per-1000"]
    positions = [rank_position(by_hub, str(hid)) for hid in hmo_hub_ids]
    total = len(by_hub)
    ranks = [str(p[0]) if p[0] is not None else "—" for p in positions]
    city_name = _city_name(hubs, city_code) or city_code
    if len(hmo_hub_ids) <= 1:
        rank_label = f"Your hub: {ranks[0] if ranks else '—'} of {total} hubs in {city_name}"
    else:
        rank_label = f"Your hubs: {', '.join(ranks)} of {total} hubs in {city_name}"

    rows = rows_hmo(
        {
            "city_code": city_code,
            "city_name": city_name,
            "you_legs": you_legs,
            "team_legs": team_legs,
            "city_legs": city_legs,
            "gap_legs": gaps,
            "rank_in_city": rank_label,
            "specialist": specialist_rows,
        }
    )
    return {
        "rows": rows,
        "own_agg": own_agg,
        "team_agg": team_agg,
        "city_agg": city_agg,
        "team_legs": team_legs,
        "city_legs": city_legs,
        "gap_legs": gaps,
        "specialist_rows": specialist_rows,
        "team_records": team,
        "city_name": city_name,
    }


async def hmo_sentence_slots(
    conn: Any, win: dict[str, Any], built: dict[str, Any], hmo_hub_ids: list[int], period_type: str
) -> dict[str, Any]:
    from src.services.specialist_360_api.routes.concentration import _LOW_N_DRAWS

    own, team = built["own_agg"], built["team_agg"]
    # Same shared resolver as the grid and the record — the sentence slot cannot
    # disagree with the leg rendered directly beneath it.
    hem_cell = resolve_hematoma(
        total_den=int(team["orders"]),
        covered_den=int(team.get("hematoma_den") or 0),
        covered_num=int(team.get("hematoma") or 0),
        floor=0,  # a count slot, not a rate — the floor applies to the leg, not here
    )
    team_vals_ok = team["orders"] >= _LOW_N_DRAWS
    own_below = own["orders"] < _LOW_N_DRAWS
    flagged_rows = [e for e in built["specialist_rows"] if e["flagged"]]
    below = duties_below(built["gap_legs"])
    slots: dict[str, Any] = {
        "period_type": period_type,
        "hub_count": len(hmo_hub_ids),
        "specialist_count": len(built["team_records"]),
        "hematoma_count": hem_cell.numerator,
        "painful_prick_count": team["painful"],
        "painful_prick_people": len(team["painful_people"]),
        "painful_prick_repeated": None,  # repeat = same person across windows; needs the prior window per person
        "violation_count": sum(team["grooming"].values()),
        "overdue_course_count": None,  # Learning blocked pending S1 probe
        "own_below_floor": own_below,
        "own_vpp": None if own_below else round(own["painful"] / own["orders"] * 1000, 1),
        "own_orders": own["orders"],
        "own_response_pct": round(100.0 * own["nps_n"] / own["orders"], 1) if own["orders"] else None,
        "team_vpp": round(team["painful"] / team["orders"] * 1000, 1) if team_vals_ok else None,
        "team_orders": team["orders"],
        "team_response_pct": round(100.0 * team["nps_n"] / team["orders"], 1) if team["orders"] else None,
        "city_name": built["city_name"],
        "ontime_unit": built["team_legs"]["ontime-pct"]["value"],
        "ontime_city": built["city_legs"]["ontime-pct"]["value"],
        "data_to": win["end"] - timedelta(days=1),
    }
    if not flagged_rows and not any(d in below for d in ("performance", "discipline")):
        slots["variant"] = "hmo_all_clear"
        return slots

    slots["variant"] = "hmo_not_clear"
    if flagged_rows:
        e = flagged_rows[0]
        rec = win["records"][int(e["specialist_id"])]
        length = win["end"] - win["start"]
        prior = await fetch_painful_by_specialist(conn, [int(e["specialist_id"])], win["start"] - length, win["start"])
        slots.update(
            {
                "flagged_specialist_name": e["name"],
                "flagged_hub": e.get("hub_name"),
                "flagged_pricks_this_week": rec["painful"],
                "flagged_pricks_prior_week": prior.get(int(e["specialist_id"]), 0),
                "flagged_segment": "adults"
                if rec["painful"] and rec.get("painful_ped_ger", 0) == 0
                else ("mixed ages" if rec["painful"] else None),
                "intervention_logged": e.get("intervention_logged"),
            }
        )
    slots["duty_flagged"] = (
        "discipline"
        if "discipline" in below
        else (below[0] if below else (flagged_rows[0]["flagged"][0] if flagged_rows else None))
    )
    return slots


# --------------------------------------------------------------------------- #
# City grain                                                                    #
# --------------------------------------------------------------------------- #


async def build_city(
    conn: Any, win: dict[str, Any], city_code: str, coverage: dict[str, Any], expand: str | None
) -> dict[str, Any]:
    recs = win["records"]
    hubs = [h for h in win["hubs"] if h["city_code"] == city_code]
    city_recs = [r for r in recs.values() if r.get("city") == city_code]
    city_home = [r for r in city_recs if r.get("channel") == CHANNEL_AT_HOME]
    city_occ = [r for r in city_recs if r.get("channel") == CHANNEL_OCC]
    city_agg, home_agg, occ_agg = _agg_of(city_recs), _agg_of(city_home), _agg_of(city_occ)
    lm = await resolve_lm(conn, city_code)

    hub_rows: list[dict[str, Any]] = []
    home_hubs = [h for h in hubs if h["channel"] == "at_home"]
    hub_vpp_cells: dict[str, dict[str, Any]] = {}
    for h in home_hubs:
        hub_recs = [r for r in city_home if r.get("hub_id") is not None and int(r["hub_id"]) == int(h["hub_id"])]
        legs = legs_for(_agg_of(hub_recs), home_agg)
        hub_vpp_cells[str(h["hub_id"])] = legs["vpp-per-1000"]
        children = None
        if expand == str(h["hub_id"]):
            if h.get("hmo_specialist_id") is not None:
                children = build_hmo(win, int(h["hmo_specialist_id"]), [int(h["hub_id"])], city_code)["rows"]
            else:
                children = rows_hmo(
                    {
                        "city_code": city_code,
                        "city_name": h["city_name"],
                        "you_legs": legs_for(empty_agg(), home_agg),
                        "team_legs": legs,
                        "city_legs": legs_for(home_agg, None),
                        "gap_legs": gap_legs(legs, legs_for(home_agg, None)),
                        "specialist": [
                            _specialist_row(r, home_agg, win["interventions_by_specialist"], h["hub_name"]) for r in hub_recs
                        ],
                    }
                )[1:]
        hub_rows.append(
            {
                "hub_id": h["hub_id"],
                "label": h["hub_name"],
                "hmo_name": h.get("hmo_name"),
                "hmo_resolved": h.get("hmo_resolved"),
                "hmo_specialist_id": h.get("hmo_specialist_id"),
                "legs": legs,
                "children": children,
                "flagged": duty_needs_action(legs),
                "below": duties_below(gap_legs(legs, legs_for(home_agg, None))),
            }
        )
    total = len(hub_vpp_cells)
    for hr in hub_rows:
        pos, _n = rank_position(hub_vpp_cells, str(hr["hub_id"]))
        hr["rank_in_city"] = f"{pos if pos is not None else '—'} of {total} hubs"

    occ_children = None
    if expand == "occ":
        occ_children = [
            _specialist_row(r, city_agg, win["interventions_by_specialist"], _hub_name(hubs, r.get("hub_id"))) for r in city_occ
        ]
        occ_children = [
            {
                "row_kind": "specialist",
                "label": e["name"],
                "definition_key": "specialist",
                "unit_id": str(e["specialist_id"]),
                "legs": e["legs"],
                "rank_in_city": None,
                "expandable": False,
                "children": None,
                "actions": ["log_intervention", "request_trainer_visit"],
                "meta": {"emp_id": e["emp_id"], "hub": e["hub_name"], "drew": e["drew"], "standing": e["standing"]},
            }
            for e in occ_children
        ]
    occ_legs = legs_for(occ_agg, city_agg)
    rows = rows_city(
        {
            "lm_person_id": lm["person_id"] if lm else None,
            "lm_name": lm["name"] if lm else None,
            "lm_legs": legs_for(city_agg, None),
            "hub_count": len(hubs),
            "hub_rows": hub_rows,
            "occ_legs": occ_legs,
            "occ_children": occ_children,
            "occ_hub_count": sum(1 for h in hubs if h["channel"] == "occ"),
            "no_hmo_athome_count": sum(1 for h in home_hubs if h.get("hmo_specialist_id") is None),
            "hmo_ids_unresolved": coverage.get("hmo_ids_unresolved"),
            "hmo_ids_total": coverage.get("hmo_ids_total"),
        },
        None,
    )
    # HMO teams = distinct HMOs on the city's At-Home hubs.
    hmo_ids = {int(h["hmo_specialist_id"]) for h in home_hubs if h.get("hmo_specialist_id") is not None}
    teams_flagged = {
        int(h["hmo_specialist_id"])
        for h in home_hubs
        for hr in hub_rows
        if hr["hub_id"] == h["hub_id"] and h.get("hmo_specialist_id") is not None and (hr["flagged"] or hr["below"])
    }
    return {
        "rows": rows,
        "hub_rows": hub_rows,
        "city_agg": city_agg,
        "home_agg": home_agg,
        "occ_agg": occ_agg,
        "occ_legs": occ_legs,
        "city_legs": legs_for(city_agg, None),
        "city_name": _city_name(win["hubs"], city_code) or city_code,
        "hmo_team_count": len(hmo_ids),
        "teams_flagged": len(teams_flagged),
        "occ_hub_count": sum(1 for h in hubs if h["channel"] == "occ"),
        "no_hmo_athome_count": sum(1 for h in home_hubs if h.get("hmo_specialist_id") is None),
    }


def city_sentence_slots(built: dict[str, Any], period_type: str) -> dict[str, Any]:
    named: list[dict[str, Any]] = []
    city_ontime = built["city_legs"]["ontime-pct"]["value"]
    for hr in built["hub_rows"]:
        duties = hr["flagged"] or hr["below"]
        if not duties:
            continue
        duty = "discipline" if "discipline" in duties else duties[0]
        named.append(
            {
                "hub": hr["label"],
                "hmo": hr.get("hmo_name"),
                "duty": duty,
                "weeks_below": None,  # needs a per-hub history walk; not derived in this slice
                "ontime_unit": hr["legs"]["ontime-pct"]["value"],
                "ontime_city": city_ontime,
            }
        )
    occ_below = duties_below(gap_legs(built["occ_legs"], built["city_legs"]))
    return {
        "variant": "city",
        "period_type": period_type,
        "city_name": built["city_name"],
        "hmo_team_count": built["hmo_team_count"],
        "teams_needing_action": built["teams_flagged"],
        "named_flags": named[:5],
        "occ_hub_count": built["occ_hub_count"],
        "occ_below_duties": occ_below or None,
        "no_hmo_athome_count": built["no_hmo_athome_count"],
    }


# --------------------------------------------------------------------------- #
# National grain                                                                #
# --------------------------------------------------------------------------- #


async def build_national(
    conn: Any, win: dict[str, Any], coverage: dict[str, Any], expand: str | None
) -> dict[str, Any]:
    recs = win["records"]
    cities = await fetch_cities(conn)
    codes = [c["city_code"] for c in cities]
    for r in recs.values():
        if r.get("city") and r["city"] not in codes:
            codes.append(r["city"])
            cities.append({"city_code": r["city"], "city_name": r["city"]})
    nat_agg = _agg_of(list(recs.values()))
    city_rows: list[dict[str, Any]] = []
    flagged_total = 0
    cities_flagged = 0
    share_city: tuple[str, int] | None = None
    for c in cities:
        code = c["city_code"]
        c_recs = [r for r in recs.values() if r.get("city") == code]
        if not c_recs and not any(h["city_code"] == code for h in win["hubs"]):
            continue
        legs = legs_for(_agg_of(c_recs), nat_agg)
        built_city = (
            await build_city(conn, win, code, coverage, expand if expand and expand not in codes else None)
            if (expand == code)
            else None
        )
        # teams flagged needs the city build; do it cheaply without expansion.
        if built_city is None:
            built_city = await build_city(conn, win, code, coverage, None)
        tf, tt = built_city["teams_flagged"], built_city["hmo_team_count"]
        flagged_total += tf
        if tf:
            cities_flagged += 1
            if share_city is None or tf > share_city[1]:
                share_city = (built_city["city_name"], tf)
        city_rows.append(
            {
                "name": c["city_name"],
                "city_code": code,
                "legs": legs,
                "children": built_city["rows"] if expand == code else None,
                "teams_flagged": tf,
                "teams_total": tt,
                "teams_flagged_label": f"{tf} of {tt} teams",
            }
        )
    rows = rows_national({"city_rows": city_rows}, None)
    return {
        "rows": rows,
        "city_rows": city_rows,
        "cities_total": len(city_rows),
        "cities_flagged": cities_flagged,
        "flagged_team_total": flagged_total,
        "share_city": share_city,
    }


def national_sentence_slots(built: dict[str, Any], period_type: str) -> dict[str, Any]:
    share = built.get("share_city")
    return {
        "variant": "national",
        "period_type": period_type,
        "cities_total": built["cities_total"],
        "cities_flagged": built["cities_flagged"],
        "consecutive_weeks": None,  # persistence across windows needs a history walk
        "flagged_team_total": built["flagged_team_total"],
        "city_share_city": share[0] if share else None,
        "city_share_of_flagged": share[1] if share else None,
    }


__all__ = [
    "DUTY_LEG_ORDER",
    "ONTIME_PCT_SQL",
    "build_city",
    "build_hmo",
    "build_national",
    "city_sentence_slots",
    "hmo_sentence_slots",
    "is_provisional",
    "latest_build_run",
    "load_window",
    "national_sentence_slots",
    "period_bounds",
    "relation_exists",
]
