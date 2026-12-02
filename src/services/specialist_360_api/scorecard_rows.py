"""Pure row generators and cell builders for V2-SCORECARD (lld §3/§4). No I/O.

One shape, three grains (R34): rows_hmo / rows_city / rows_national emit the same
TableRow dicts with the same leg keys in the same order. Colour is a STATE
(needs_action / watch / ok / zero / low_n / no_draws / blocked / needs_live_wire),
never a rank shade. Low-n and the CI come from concentration.py — never a second
constant (C9 STOP).
"""

from __future__ import annotations

from typing import Any

from src.lib.wbr_metrics.wire import resolve_hematoma
from src.services.specialist_360_api.learning_leg import LEARNING_METRICS, blocked_learning_cells
from src.services.specialist_360_api.routes.concentration import _LOW_N_DRAWS, _TIER1_MIN_ABS, _poisson_ci_95

PERFORMANCE_LEGS = ("vpp-per-1000", "mpp-per-1000", "hematoma-per-1000", "specialist-nps", "nps-response-rate")
DISCIPLINE_LEGS = (
    "grooming-fatal",
    "grooming-non-fatal",
    "grooming-attitude",
    "grooming-integrity",
    "specialist-reschedules-per-1000",
    "dv-reschedules-per-1000",
    "ontime-pct",
)
LEARNING_LEGS = LEARNING_METRICS
# R19: VPP · MPP · Hematoma first, then NPS (+ response rate beside it); then the
# discipline block; then learning. Never rearranged by caller.
DUTY_LEG_ORDER: tuple[str, ...] = (*PERFORMANCE_LEGS, *DISCIPLINE_LEGS, *LEARNING_LEGS)

GROOMING_ISSUE_TYPES = {
    "grooming-fatal": "FATAL",
    "grooming-non-fatal": "NON_FATAL",
    "grooming-attitude": "ATTITUDE",
    "grooming-integrity": "INTEGRITY",
}
NEEDS_LIVE_WIRE_LEGS = ("specialist-reschedules-per-1000", "dv-reschedules-per-1000")
# Legs where a HIGHER value is better (gap sign flips).
HIGHER_IS_BETTER = {"specialist-nps", "nps-response-rate", "ontime-pct", "learning-completion"}

# R30b rank-by-duty: lead metric per duty. Sorting uses the 95% Poisson CI lower
# bound of count/orders per 1000, never the raw rate. Learning is blocked (S1) so
# it sorts nothing until the probe lands.
LEAD_METRIC = {
    "performance": "vpp-per-1000",
    "discipline": "grooming-fatal",
    "learning": "learning-completion",
}

# On-time arrival: more than this many points below the comparator is needs-action.
ONTIME_NEEDS_ACTION_GAP_PTS = 5.0


def empty_agg() -> dict[str, Any]:
    return {
        "orders": 0,
        "painful": 0,
        "mpp": 0,
        "hematoma": 0,
        # Wire-covered denominator, not a boolean: counts roll up by summing, so a
        # rollup can never be darkened by one partially-covered member (the old
        # BOOL_AND fold). src/lib/wbr_metrics/wire.py owns the semantics.
        "hematoma_den": 0,
        "nps_sum": 0.0,
        "nps_n": 0,
        "grooming": {"FATAL": 0, "NON_FATAL": 0, "ATTITUDE": 0, "INTEGRITY": 0},
        "ontime_num": 0,
        "ontime_den": 0,
        "specialist": set(),
        "painful_people": set(),
    }


def merge_agg(into: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """Fold one per-FieldSpecialist fact row into a unit aggregate. Sums stay on counts so a
    rollup never averages averages (registry specialist-nps)."""
    into["orders"] += int(row.get("orders") or 0)
    into["painful"] += int(row.get("painful") or 0)
    into["mpp"] += int(row.get("mpp") or 0)
    into["hematoma"] += int(row.get("hematoma") or 0)
    into["hematoma_den"] += int(row.get("hematoma_den") or 0)
    into["nps_sum"] += float(row.get("nps_sum") or 0.0)
    into["nps_n"] += int(row.get("nps_n") or 0)
    for k, v in (row.get("grooming") or {}).items():
        into["grooming"][k] = into["grooming"].get(k, 0) + int(v or 0)
    into["ontime_num"] += int(row.get("ontime_num") or 0)
    into["ontime_den"] += int(row.get("ontime_den") or 0)
    if row.get("specialist_id") is not None:
        into["specialist"].add(row["specialist_id"])
    if int(row.get("painful") or 0) > 0 and row.get("specialist_id") is not None:
        into["painful_people"].add(row["specialist_id"])
    return into


def _cell(metric_id: str, **kw: Any) -> dict[str, Any]:
    base = {
        "metric_id": metric_id,
        "value": None,
        "n_num": None,
        "n_den": None,
        "state": "zero",
        "peer_avg": None,
        "gap": None,
        "stream": None,
    }
    base.update(kw)
    return base


def _rate_value(agg: dict[str, Any], num_key: str) -> tuple[float | None, int, int]:
    orders = int(agg["orders"])
    num = int(agg[num_key])
    if orders <= 0:
        return None, num, orders
    return round(num / orders * 1000, 1), num, orders


def unit_values(agg: dict[str, Any]) -> dict[str, float | None]:
    """Raw leg values for one unit (None = unknowable). Used for peer_avg and gap."""
    out: dict[str, float | None] = {}
    for mid, key in (("vpp-per-1000", "painful"), ("mpp-per-1000", "mpp"), ("hematoma-per-1000", "hematoma")):
        v, _n, orders = _rate_value(agg, key)
        out[mid] = None if orders < _LOW_N_DRAWS else v
    out["hematoma-per-1000"] = resolve_hematoma(
        total_den=int(agg["orders"]),
        covered_den=int(agg.get("hematoma_den") or 0),
        covered_num=int(agg["hematoma"]),
        floor=_LOW_N_DRAWS,
    ).rate_per_1000
    out["specialist-nps"] = round(agg["nps_sum"] / agg["nps_n"], 2) if agg["nps_n"] else None
    out["nps-response-rate"] = round(100.0 * agg["nps_n"] / agg["orders"], 1) if agg["orders"] else None
    for mid, issue in GROOMING_ISSUE_TYPES.items():
        out[mid] = float(agg["grooming"].get(issue, 0))
    for mid in NEEDS_LIVE_WIRE_LEGS:
        out[mid] = None
    out["ontime-pct"] = round(100.0 * agg["ontime_num"] / max(agg["ontime_den"], 1), 2) if agg["ontime_den"] else None
    for mid in LEARNING_LEGS:
        out[mid] = None
    return out


def _gap(value: float | None, peer: float | None) -> float | None:
    if value is None or peer is None:
        return None
    return round(value - peer, 2)


def _gap_state(mid: str, gap: float | None, value: float | None) -> str:
    if gap is None:
        return "zero"
    worse = gap < 0 if mid in HIGHER_IS_BETTER else gap > 0
    if not worse:
        return "ok"
    if mid == "grooming-fatal" and value and value > 0:
        return "needs_action"
    if mid == "vpp-per-1000" and value is not None and value >= _TIER1_MIN_ABS:
        return "needs_action"
    if mid == "ontime-pct" and gap <= -ONTIME_NEEDS_ACTION_GAP_PTS:
        return "needs_action"
    return "watch"


def legs_for(agg: dict[str, Any], peer: dict[str, Any] | None, *, no_draws: bool = False) -> dict[str, dict[str, Any]]:
    """Build the full leg dict (DUTY_LEG_ORDER) for one unit against its comparator."""
    peer_vals = unit_values(peer) if peer is not None else {}
    vals = unit_values(agg)
    legs: dict[str, dict[str, Any]] = {}
    orders = int(agg["orders"])

    for mid, key in (("vpp-per-1000", "painful"), ("mpp-per-1000", "mpp"), ("hematoma-per-1000", "hematoma")):
        v, num, den = _rate_value(agg, key)
        peer_v = peer_vals.get(mid)
        if mid == "hematoma-per-1000":
            # Derived, and shared with the grid and the record. A dark cell carries
            # NO counts — the old code leaked n_num beside "needs_live_wire".
            hem = resolve_hematoma(
                total_den=int(agg["orders"]),
                covered_den=int(agg.get("hematoma_den") or 0),
                covered_num=num,
                floor=_LOW_N_DRAWS,
            )
            if hem.needs_live_wire:
                legs[mid] = _cell(mid, n_num=None, n_den=None, state="needs_live_wire")
                continue
            v, num, den = hem.rate_per_1000, hem.numerator, hem.denominator
        if no_draws or den <= 0:
            legs[mid] = _cell(mid, n_num=num, n_den=den, state="no_draws" if no_draws else "low_n")
            continue
        if den < _LOW_N_DRAWS:
            legs[mid] = _cell(mid, n_num=num, n_den=den, state="low_n")
            continue
        gap = _gap(v, peer_v)
        state = "zero" if num == 0 else _gap_state(mid, gap if gap is not None else 0.0, v)
        if mid == "vpp-per-1000" and v is not None and v >= _TIER1_MIN_ABS:
            state = "needs_action"
        legs[mid] = _cell(mid, value=v, n_num=num, n_den=den, state=state, peer_avg=peer_v, gap=gap)

    nps_v = vals["specialist-nps"]
    resp_v = vals["nps-response-rate"]
    if no_draws:
        legs["specialist-nps"] = _cell("specialist-nps", state="no_draws")
        legs["nps-response-rate"] = _cell("nps-response-rate", state="no_draws")
    else:
        g = _gap(nps_v, peer_vals.get("specialist-nps"))
        legs["specialist-nps"] = _cell(
            "specialist-nps",
            value=nps_v,
            n_num=int(agg["nps_n"]),
            n_den=orders,
            state="zero" if nps_v is None else _gap_state("specialist-nps", g, nps_v),
            peer_avg=peer_vals.get("specialist-nps"),
            gap=g,
        )
        legs["nps-response-rate"] = _cell(
            "nps-response-rate",
            value=resp_v,
            n_num=int(agg["nps_n"]),
            n_den=orders,
            state="zero" if resp_v is None else "ok",
            peer_avg=peer_vals.get("nps-response-rate"),
            gap=_gap(resp_v, peer_vals.get("nps-response-rate")),
        )

    for mid, issue in GROOMING_ISSUE_TYPES.items():
        count = int(agg["grooming"].get(issue, 0))
        peer_v = peer_vals.get(mid)
        if count == 0:
            state = "no_draws" if no_draws else "zero"
        elif mid == "grooming-fatal":
            state = "needs_action"
        else:
            state = "watch"
        legs[mid] = _cell(
            mid,
            value=float(count),
            n_num=count,
            n_den=orders,
            state=state,
            peer_avg=peer_v,
            gap=_gap(float(count), peer_v),
        )

    for mid in NEEDS_LIVE_WIRE_LEGS:
        legs[mid] = _cell(mid, state="needs_live_wire")

    ontime_v = vals["ontime-pct"]
    g = _gap(ontime_v, peer_vals.get("ontime-pct"))
    legs["ontime-pct"] = _cell(
        "ontime-pct",
        value=ontime_v,
        n_num=int(agg["ontime_num"]),
        n_den=int(agg["ontime_den"]),
        state=("no_draws" if no_draws else "zero") if ontime_v is None else _gap_state("ontime-pct", g, ontime_v),
        peer_avg=peer_vals.get("ontime-pct"),
        gap=g,
    )

    legs.update(blocked_learning_cells())
    return {mid: legs[mid] for mid in DUTY_LEG_ORDER}


def gap_legs(unit_legs: dict[str, dict[str, Any]], peer_legs: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The Gap row: unit minus comparator per leg, coloured by state."""
    out: dict[str, dict[str, Any]] = {}
    for mid in DUTY_LEG_ORDER:
        u = unit_legs.get(mid) or _cell(mid)
        p = peer_legs.get(mid) or _cell(mid)
        if u["state"] in ("needs_live_wire", "blocked"):
            out[mid] = _cell(mid, state=u["state"])
            continue
        if u["state"] in ("low_n", "no_draws") or u["value"] is None or p["value"] is None:
            out[mid] = _cell(mid, state="low_n" if u["state"] == "low_n" else "zero")
            continue
        gap = round(float(u["value"]) - float(p["value"]), 2)
        out[mid] = _cell(mid, value=gap, gap=gap, peer_avg=p["value"], state=_gap_state(mid, gap, u["value"]))
    return out


def duty_needs_action(legs: dict[str, dict[str, Any]]) -> list[str]:
    """Which duties carry a needs_action state — drives the sentence variant."""
    flagged: list[str] = []
    for duty, mids in (("performance", PERFORMANCE_LEGS), ("discipline", DISCIPLINE_LEGS), ("learning", LEARNING_LEGS)):
        if any((legs.get(m) or {}).get("state") == "needs_action" for m in mids):
            flagged.append(duty)
    return flagged


def duties_below(gap: dict[str, dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for duty, mids in (("performance", PERFORMANCE_LEGS), ("discipline", DISCIPLINE_LEGS), ("learning", LEARNING_LEGS)):
        if any((gap.get(m) or {}).get("state") in ("watch", "needs_action") for m in mids):
            out.append(duty)
    return out


def _row(
    row_kind: str,
    label: str,
    definition_key: str,
    unit_id: str | None,
    legs: dict[str, Any],
    *,
    actions: list[str] | None = None,
    children: list[dict[str, Any]] | None = None,
    expandable: bool = False,
    rank_in_city: str | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "row_kind": row_kind,
        "label": label,
        "definition_key": definition_key,
        "unit_id": unit_id,
        "legs": legs,
        "rank_in_city": rank_in_city,
        "expandable": expandable,
        "children": children,
        "actions": actions or [],
        "meta": meta or {},
    }


def rows_hmo(agg: dict[str, Any]) -> list[dict[str, Any]]:
    """You (own draws) · Your team (EXCLUDING HMO draws, R31) · city average · Gap ·
    one row per FieldSpecialist in the team (rostered no-draw FieldSpecialist included, greyed)."""
    city = agg.get("city_name") or agg.get("city_code") or "City"
    return [
        _row(
            "you",
            "You",
            "hmo_own_draws",
            "you",
            agg["you_legs"],
            meta={"footnote": "your own draws"},
            rank_in_city=agg.get("rank_in_city"),
        ),
        _row(
            "team",
            "Your team",
            "team_excludes_hmo",
            "team",
            agg["team_legs"],
            meta={"footnote": "excludes your own draws"},
        ),
        _row(
            "city_avg",
            f"{city} average",
            "city_avg",
            agg.get("city_code"),
            agg["city_legs"],
            meta={"footnote": "comparator"},
        ),
        _row("gap", "Gap", "team_minus_city", None, agg["gap_legs"], meta={"footnote": "team minus city"}),
        *[
            _row(
                "specialist",
                str(e["name"]),
                "specialist",
                str(e["specialist_id"]),
                e["legs"],
                actions=["log_intervention", "request_trainer_visit"],
                meta={
                    "emp_id": e.get("emp_id"),
                    "hub": e.get("hub_name"),
                    "drew": bool(e.get("drew", True)),
                    "persistent": e.get("persistent"),
                    "intervention_logged": e.get("intervention_logged"),
                    "standing": e.get("standing"),
                },
            )
            for e in agg.get("specialist") or []
        ],
    ]


def rows_city(agg: dict[str, Any], rank_by: str | None) -> list[dict[str, Any]]:
    """LM grouping row · At-Home hub rows (ranked by duty) · ServiceHub group · no-HMO row.
    No 'You' row on city grain. LM comes from people.hierarchy_v by position —
    never a designation string, never a Scheduler id (R38/R39)."""
    hubs = sort_by_duty(agg.get("hub_rows") or [], rank_by)
    hub_count = agg.get("hub_count")
    rows = [
        _row(
            "lm_group",
            "Area / Logistic Manager",
            "lm_hierarchy_map",
            str(agg["lm_person_id"]) if agg.get("lm_person_id") is not None else None,
            agg["lm_legs"],
            meta={
                "footnote": f"grouping row, {hub_count if hub_count is not None else '—'} hubs",
                "lm_name": agg.get("lm_name"),
                "hierarchy_resolved": agg.get("lm_person_id") is not None,
            },
        )
    ]
    rows.extend(
        _row(
            "hub",
            str(h["label"]),
            "hub",
            str(h["hub_id"]),
            h["legs"],
            children=h.get("children"),
            expandable=True,
            rank_in_city=h.get("rank_in_city"),
            meta={
                "hmo_name": h.get("hmo_name"),
                "hmo_resolved": h.get("hmo_resolved"),
                "persistent": h.get("persistent"),
            },
        )
        for h in hubs
    )
    occ_hubs = agg.get("occ_hub_count")
    rows.append(
        _row(
            "occ_group",
            "ServiceHub — no HMO",
            "occ_no_hmo",
            "occ",
            agg["occ_legs"],
            children=agg.get("occ_children"),
            expandable=True,
            meta={"footnote": f"{occ_hubs if occ_hubs is not None else '—'} hubs, reports to Logistic Manager"},
        )
    )
    no_hmo = agg.get("no_hmo_athome_count")
    if no_hmo:
        rows.append(
            _row(
                "no_hmo_empty",
                f"{no_hmo} At-Home hubs have no HMO on record — owner: logistics lead",
                "no_hmo_athome",
                None,
                {},
                meta={"hmo_ids_unresolved": agg.get("hmo_ids_unresolved"), "hmo_ids_total": agg.get("hmo_ids_total")},
            )
        )
    return rows


def rows_national(agg: dict[str, Any], rank_by: str | None) -> list[dict[str, Any]]:
    """One city row each, expandable → LM → HMO hubs + ServiceHub group (rows_city one level down)."""
    return [
        _row(
            "city",
            str(c["name"]),
            "city",
            str(c["city_code"]),
            c["legs"],
            children=c.get("children"),
            expandable=True,
            rank_in_city=c.get("teams_flagged_label"),
            meta={"teams_flagged": c.get("teams_flagged"), "teams_total": c.get("teams_total")},
        )
        for c in sort_by_duty(agg.get("city_rows") or [], rank_by)
    ]


def ci_lower_bound(cell: dict[str, Any] | None) -> float | None:
    """95% Poisson CI lower bound (per 1000) of a count/denominator cell; None below floor."""
    if not cell:
        return None
    num, den = cell.get("n_num"), cell.get("n_den")
    if num is None or den is None or int(den) < _LOW_N_DRAWS:
        return None
    lower, _upper = _poisson_ci_95(int(num), int(den))
    return lower


def sort_by_duty(rows: list[dict[str, Any]], rank_by: str | None) -> list[dict[str, Any]]:
    """R30b: worst-first by the CI lower bound of the duty's lead rate. Below-floor
    units sort last as 'n too low' and are never ranked by their raw rate."""
    if not rank_by:
        return list(rows)
    lead = LEAD_METRIC.get(rank_by)
    if not lead:
        return list(rows)

    def key(row: dict[str, Any]) -> tuple[int, float]:
        lb = ci_lower_bound((row.get("legs") or {}).get(lead))
        return (1, 0.0) if lb is None else (0, -lb)

    return sorted(rows, key=key)


def rank_position(cells: dict[str, dict[str, Any]], target: str) -> tuple[int | None, int]:
    """Standing of `target` among units on VPP CI lower bound (ascending = better).
    Units below the floor are counted in the total but unranked."""
    ranked = [(uid, lb) for uid, lb in ((uid, ci_lower_bound(c)) for uid, c in cells.items()) if lb is not None]
    ranked.sort(key=lambda t: t[1])
    for i, (uid, _lb) in enumerate(ranked, start=1):
        if uid == target:
            return i, len(cells)
    return None, len(cells)
