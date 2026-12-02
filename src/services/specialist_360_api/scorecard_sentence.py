"""V2-SCORECARD sentence composer — Python twin of frontend scorecardHelpers.ts (C3).

Every number is a slot (R43). A null slot renders an em dash, never 0. No LLM is
called on this path. TEMPLATES below are byte-identical to the TS `TEMPLATES`
object in frontend/src/screens/scorecard/scorecardHelpers.ts; the test
tests/services/test_specialist_360_api_scorecard.py parses that file and asserts the
two stay equal, so the CSV header (this twin) and the screen cannot disagree.

Locked shapes: specs/217-specialist-360-v2/design/prompts/V2-SCORECARD.txt:53-58 and
design/V2-SCORECARD.html states 1-4 and 6.
"""

from __future__ import annotations

from datetime import date
from typing import Any

DASH = "—"

NO_SCOPE_MESSAGE = (
    "No hubs are assigned to you in the hub register. Ask the logistics lead to set "
    "the HMO on your hubs; until then this page has no scope to show."
)

FLOOR_CLAUSE = "your own rate is not shown below the floor"

# Slot syntax: {name}. Keep in lock-step with scorecardHelpers.ts TEMPLATES.
TEMPLATES: dict[str, str] = {
    "hmo_all_clear.headline": "No action flagged by available scorecard measures this {period_noun}.",
    "hmo_all_clear.b1": "Your {hub_count} hubs and {specialist_count} FieldSpecialist: {hematoma_count} hematomas, {painful_prick_count} painful pricks across {painful_prick_people} people, {repeated_clause}.",
    "hmo_all_clear.b2": "{violation_count} violations and {overdue_course_count} courses overdue. Your team is at or better than the {city_name} average on available measures.",
    "hmo_all_clear.b2_unavailable": "{violation_count} violations. Your team is at or better than the {city_name} average on available measures.",
    "hmo_all_clear.b3": "Your own VPP {own_vpp} on {own_orders} completed orders (response {own_response_pct}%); team {team_vpp} on {team_orders} (response {team_response_pct}%).",
    "hmo_all_clear.b3_floor": "Your own VPP: {floor_clause} ({own_orders} completed orders, response {own_response_pct}%); team {team_vpp} on {team_orders} (response {team_response_pct}%).",
    "hmo_all_clear.b4": "Data to {data_to}; last {period_noun} is provisional.",
    "hmo_all_clear.b4_settled": "Data to {data_to}.",
    "hmo_not_clear.headline": "One thing to act on: {flagged_specialist_name} ({flagged_hub} hub).",
    "hmo_not_clear.b1": "{flagged_pricks_this_week} painful pricks last {period_noun} and {flagged_pricks_prior_week} the {period_noun} before, all on {flagged_segment}.",
    "hmo_not_clear.b2_none": "No intervention logged.",
    "hmo_not_clear.b2_logged": "Intervention logged.",
    "hmo_not_clear.b2_unknown": "Intervention state {dash}.",
    "hmo_not_clear.b3_discipline": "Your team is below the city average on discipline: on-time arrival {ontime_unit}% against {ontime_city}%.",
    "hmo_not_clear.b3_other": "Your team is below the city average on {duty_flagged}.",
    "hmo_not_clear.b3_clear": "Your team is at or better than the city average on available measures.",
    "hmo_not_clear.b4": "At or better than the city average: {other_duties}.",
    "city.headline": "{city_name}: {teams_needing_action} of {hmo_team_count} HMO teams need action this {period_noun}.",
    "city.flag_performance": "{hub} (HMO {hmo}) is below the city average on performance for the {weeks_below} {period_noun} running.",
    "city.flag_discipline": "{hub} (HMO {hmo}) is below on discipline: on-time arrival {ontime_unit}% against {ontime_city}%.",
    "city.flag_learning": "{hub} (HMO {hmo}) is below on learning.",
    "city.occ_clear": "The ServiceHub group ({occ_hub_count} hubs, no HMO by design) is at the city average on available measures.",
    "city.occ_below": "The ServiceHub group ({occ_hub_count} hubs, no HMO by design) is below the city average on {occ_below_duties}.",
    "city.no_hmo": "{no_hmo_athome_count} At-Home hubs have no HMO on record: ask the logistics lead.",
    "national.headline": "{cities_flagged} of {cities_total} cities have an HMO team persistently below their own city average.",
    "national.b1": "Below on performance for {consecutive_weeks} consecutive {period_noun}s.",
    "national.b2": "{city_share_city} carries {city_share_of_flagged} of the {flagged_team_total} flagged teams.",
}

_DUTIES = ("performance", "discipline", "learning")


def fmt_int(value: Any) -> str:
    if value is None:
        return DASH
    return f"{int(value):,}"


def fmt_rate(value: Any) -> str:
    if value is None:
        return DASH
    return f"{float(value):.1f}"


def fmt_date(value: Any) -> str:
    if value is None:
        return DASH
    d = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    return f"{d:%a} {d.day} {d:%b}"


def _fill(key: str, **slots: Any) -> str:
    out = TEMPLATES[key]
    for name, val in slots.items():
        out = out.replace("{" + name + "}", val)
    return out.replace("{dash}", DASH)


def _period_noun(slots: dict[str, Any]) -> str:
    return {"week": "week", "month": "month"}.get(str(slots.get("period_type") or ""), "period")


def _ordinal(n: Any) -> str:
    if n is None:
        return DASH
    n = int(n)
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _join_duties(duties: list[str]) -> str:
    caps = [d[:1].upper() + d[1:] for d in duties]
    if not caps:
        return DASH
    if len(caps) == 1:
        return caps[0]
    return ", ".join(caps[:-1]) + " and " + caps[-1].lower()


def _compose_scorecard_lines(slots: dict[str, Any]) -> dict[str, Any]:
    """Return {"headline": str, "bullets": [str]} for one SentenceSlots payload."""
    available_duties = _DUTIES if slots.get("learning_state") == "live" else _DUTIES[:2]
    variant = slots.get("variant")
    noun = _period_noun(slots)
    if variant == "unresolved":
        return {"headline": NO_SCOPE_MESSAGE, "bullets": []}

    if variant == "hmo_all_clear":
        repeated = slots.get("painful_prick_repeated")
        repeated_clause = (
            f"repeats {DASH}"
            if repeated is None
            else ("none repeated" if int(repeated) == 0 else f"{fmt_int(repeated)} repeated")
        )
        own_orders = slots.get("own_orders")
        below_floor = slots.get("own_below_floor") is True
        b3_key = "hmo_all_clear.b3_floor" if below_floor else "hmo_all_clear.b3"
        b4_key = "hmo_all_clear.b4" if slots.get("is_provisional", True) else "hmo_all_clear.b4_settled"
        return {
            "headline": _fill("hmo_all_clear.headline", period_noun=noun),
            "bullets": [
                _fill(
                    "hmo_all_clear.b1",
                    hub_count=fmt_int(slots.get("hub_count")),
                    specialist_count=fmt_int(slots.get("specialist_count")),
                    hematoma_count=fmt_int(slots.get("hematoma_count")),
                    painful_prick_count=fmt_int(slots.get("painful_prick_count")),
                    painful_prick_people=fmt_int(slots.get("painful_prick_people")),
                    repeated_clause=repeated_clause,
                ),
                _fill(
                    "hmo_all_clear.b2" if slots.get("learning_state") == "live" else "hmo_all_clear.b2_unavailable",
                    violation_count=fmt_int(slots.get("violation_count")),
                    overdue_course_count=fmt_int(slots.get("overdue_course_count")),
                    city_name=slots.get("city_name") or DASH,
                ),
                _fill(
                    b3_key,
                    floor_clause=FLOOR_CLAUSE,
                    own_vpp=fmt_rate(slots.get("own_vpp")),
                    own_orders=fmt_int(own_orders),
                    own_response_pct=fmt_rate(slots.get("own_response_pct")),
                    team_vpp=fmt_rate(slots.get("team_vpp")),
                    team_orders=fmt_int(slots.get("team_orders")),
                    team_response_pct=fmt_rate(slots.get("team_response_pct")),
                ),
                _fill(b4_key, data_to=fmt_date(slots.get("data_to")), period_noun=noun),
            ],
        }

    if variant == "hmo_not_clear":
        logged = slots.get("intervention_logged")
        b2_key = (
            "hmo_not_clear.b2_unknown"
            if logged is None
            else ("hmo_not_clear.b2_logged" if logged else "hmo_not_clear.b2_none")
        )
        duty = slots.get("duty_flagged")
        if duty == "discipline":
            b3 = _fill(
                "hmo_not_clear.b3_discipline",
                ontime_unit=fmt_rate(slots.get("ontime_unit")),
                ontime_city=fmt_rate(slots.get("ontime_city")),
            )
        elif duty in _DUTIES:
            b3 = _fill("hmo_not_clear.b3_other", duty_flagged=str(duty))
        else:
            b3 = _fill("hmo_not_clear.b3_clear")
        others = [d for d in available_duties if d != duty]
        return {
            "headline": _fill(
                "hmo_not_clear.headline",
                flagged_specialist_name=slots.get("flagged_specialist_name") or DASH,
                flagged_hub=slots.get("flagged_hub") or DASH,
            ),
            "bullets": [
                _fill(
                    "hmo_not_clear.b1",
                    flagged_pricks_this_week=fmt_int(slots.get("flagged_pricks_this_week")),
                    flagged_pricks_prior_week=fmt_int(slots.get("flagged_pricks_prior_week")),
                    flagged_segment=slots.get("flagged_segment") or DASH,
                    period_noun=noun,
                ),
                _fill(b2_key),
                b3,
                _fill("hmo_not_clear.b4", other_duties=_join_duties(others)),
            ],
        }

    if variant == "city":
        bullets: list[str] = []
        for flag in slots.get("named_flags") or []:
            f_duty = flag.get("duty")
            hub = flag.get("hub") or DASH
            hmo = flag.get("hmo") or DASH
            if f_duty == "discipline":
                bullets.append(
                    _fill(
                        "city.flag_discipline",
                        hub=hub,
                        hmo=hmo,
                        ontime_unit=fmt_rate(flag.get("ontime_unit")),
                        ontime_city=fmt_rate(flag.get("ontime_city")),
                    )
                )
            elif f_duty == "learning":
                bullets.append(_fill("city.flag_learning", hub=hub, hmo=hmo))
            else:
                bullets.append(
                    _fill(
                        "city.flag_performance",
                        hub=hub,
                        hmo=hmo,
                        weeks_below=_ordinal(flag.get("weeks_below")),
                        period_noun=noun,
                    )
                )
        occ_below = slots.get("occ_below_duties")
        if occ_below:
            bullets.append(
                _fill(
                    "city.occ_below",
                    occ_hub_count=fmt_int(slots.get("occ_hub_count")),
                    occ_below_duties=_join_duties(list(occ_below)).lower(),
                )
            )
        else:
            bullets.append(_fill("city.occ_clear", occ_hub_count=fmt_int(slots.get("occ_hub_count"))))
        bullets.append(_fill("city.no_hmo", no_hmo_athome_count=fmt_int(slots.get("no_hmo_athome_count"))))
        return {
            "headline": _fill(
                "city.headline",
                city_name=slots.get("city_name") or DASH,
                teams_needing_action=fmt_int(slots.get("teams_needing_action")),
                hmo_team_count=fmt_int(slots.get("hmo_team_count")),
                period_noun=noun,
            ),
            "bullets": bullets,
        }

    if variant == "national":
        return {
            "headline": _fill(
                "national.headline",
                cities_flagged=fmt_int(slots.get("cities_flagged")),
                cities_total=fmt_int(slots.get("cities_total")),
            ),
            "bullets": [
                _fill("national.b1", consecutive_weeks=fmt_int(slots.get("consecutive_weeks")), period_noun=noun),
                _fill(
                    "national.b2",
                    city_share_city=slots.get("city_share_city") or DASH,
                    city_share_of_flagged=fmt_int(slots.get("city_share_of_flagged")),
                    flagged_team_total=fmt_int(slots.get("flagged_team_total")),
                ),
            ],
        }

    raise ValueError(f"unknown sentence variant {variant!r}")


def compose_scorecard_lines(slots: dict[str, Any]) -> dict[str, Any]:
    lines = _compose_scorecard_lines(slots)
    if slots.get("variant") != "unresolved" and slots.get("learning_state") != "live":
        lines["bullets"].append("Learning is unavailable; training compliance has not been assessed.")
    return lines


def compose_scorecard_sentence(slots: dict[str, Any]) -> str:
    lines = compose_scorecard_lines(slots)
    return " ".join([lines["headline"], *lines["bullets"]]).strip()
