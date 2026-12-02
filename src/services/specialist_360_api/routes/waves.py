"""V2-WAVES — cohorts and waves (spec 217, pack/V2-WAVES).

Routes (all under /v1, prefix of this service):

  reads
    GET  /v1/waves                              C2a  wave list
    GET  /v1/waves/coverage                     C4a  contract coverage, two streams
    GET  /v1/waves/coverage/rows                C4b  numerator / denominator raw rows
    GET  /v1/waves/courses                      create-sheet lookup (TrainingAcademy.course_config)
    GET  /v1/waves/export.csv                   C9   members | coverage CSV (StreamingResponse)
    GET  /v1/waves/{wave_id}                    C2b  detail: sentence slots + member table
    GET  /v1/waves/{wave_id}/archive            C11  the intervention batch the close wrote
  writes (training_team and above — C13)
    POST /v1/waves                              C5   create cohort + wave (+ candidates)
    POST /v1/waves/{wave_id}/members/{m}/confirm     C6
    POST /v1/waves/{wave_id}/members/{m}/not-select  C6
    POST /v1/waves/{wave_id}/roster/resolve     C7   parse + resolve, writes nothing
    POST /v1/waves/{wave_id}/roster/append      C7
    POST /v1/waves/{wave_id}/close              C8a  online close; in_person delegates to V2-LOG

Rules encoded here, not in prose:
  * MPLE completion reads specialist_wbr.latest_course_wave only (RF-16) — the
    view is the single place the DISTINCT ON … assigned_at DESC rule lives.
  * MPLE and offline are two fields everywhere; nothing sums them (R52/R66).
  * No write touches TrainingAcademy.* or training_offline.* and this module never
    INSERTs an intervention (W1/R65): the in_person close delegates to
    V2-LOG's session-save endpoint (POST /v1/log/sessions). Close VERIFIES that batch
    landed (wave_id stamped on each intervention); it never writes it. 409 + unrecorded ids
    when it has not.
  * Absent substrate is reported (503 / blocked_on), never faked.
  * Every state is an integer from specialist_wbr.state_code (E1/E1a).
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Any, AsyncGenerator, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from src.lib.wbr_metrics.timebase import ist_today
from src.lib.wbr_metrics.wire import covered_row_predicate, hematoma_defect_predicate
from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.ctx import get_ctx
from src.services.specialist_360_api.deps import get_db
from src.services.specialist_360_api.routes.waves_access import (
    can_write,
    ctx_email,
    require_wave_writer,
)
from src.shared.auth_gate import AccessContext

router = APIRouter(
    tags=["waves"],
    dependencies=[Depends(verify_internal_key), Depends(get_ctx)],
)

# --------------------------------------------------------------------------- #
# Registry slots (MOVE TO REGISTRY once src/lib/wbr_metrics/registry.py exists)
# --------------------------------------------------------------------------- #

R5_FLOOR = date(2026, 1, 1)
LOW_N_FLOOR = 100  # METRIC-REGISTRY low-n-floor; a rate never renders below it

COMPARATOR_NOTE = (
    "Not-selected candidates are recorded and form the natural comparator; " "nobody is held back for measurement."
)
DENOMINATOR_DEFINITION = "drew ≥1 completed order (task_status=3) in the window"
FACT_ABSENT_DETAIL = "fact table not built — specialist_wbr.order_fact absent; run the MEA-1 build"
V2_LOG_SESSION_DEP = "V2-LOG session-save endpoint"
BACKFILL_RULE = "backfill:S13"
BACKFILL_NOTE = "backfilled from the WBR sheet on 28 Aug"
R6_LATE_JOINER_REASON = (
    "joined after the baseline window opened — in the wave, excluded from the "
    "before/after measurement (numerator and denominator)"
)

# MOVE TO REGISTRY — entity 38 cohort vocabulary (R-15: stored code `paediatric`, label may read Pediatric).
COHORT_TYPES: dict[str, dict[str, str]] = {
    "hematoma": {"label": "Hematoma", "badge_color": "red", "metric_id": "hematoma-per-1000"},
    "painful_prick_vpp": {"label": "Painful prick (VPP)", "badge_color": "orange", "metric_id": "vpp-per-1000"},
    "paediatric": {"label": "Pediatric", "badge_color": "orange", "metric_id": "vpp-per-1000-paediatric"},
    "difficult_vein": {"label": "Difficult vein", "badge_color": "magenta", "metric_id": "dv-pushes"},
    "geriatric": {"label": "Geriatric", "badge_color": "blue", "metric_id": "vpp-per-1000-geriatric"},
    "post_induction_refresher": {
        "label": "Post-induction refresher",
        "badge_color": "neutral",
        "metric_id": "vpp-per-1000",
    },
}
CohortType = Literal[
    "hematoma", "painful_prick_vpp", "paediatric", "difficult_vein", "geriatric", "post_induction_refresher"
]

# MOVE TO REGISTRY — the fact predicate each cohort's baseline rate counts (per 1000 completed draws).
METRIC_PREDICATE: dict[str, str] = {
    # Ban-the-shape, not a behaviour change: only the MEA-4 wire ever sets
    # is_hematoma (fact_build's ON CONFLICT deliberately excludes the column), so
    # `is_hematoma IS TRUE` already implies a covered row and the counts are
    # identical. Stating it through src/lib/wbr_metrics/wire.py keeps this table
    # from drifting away from the other six surfaces.
    #
    # NOTE: the DENOMINATOR (`draws_n` in _member_sql) is still every completed
    # draw, not the covered ones. That is a real gap, but draws_n is shared by all
    # six cohort types, so narrowing it for hematoma alone changes cohort SELECTION
    # — a behaviour change, not a defect fix. Named in the PR as a follow-up.
    "hematoma": hematoma_defect_predicate("f"),
    "painful_prick_vpp": "f.is_painful",
    "paediatric": "(f.is_painful AND f.age_segment = 'paediatric')",
    "difficult_vein": "f.is_dv_flagged IS TRUE",
    "geriatric": "(f.is_painful AND f.age_segment = 'geriatric')",
    "post_induction_refresher": "f.is_painful",
}

# Substrate gates (2026-09-01 audit): a metric whose substrate is ABSENT in the
# member's window must render as an absence, never as 0.0. With the MEA-4 wire
# dark, hematoma events are structurally 0; is_dv_flagged is NULL for every row
# until MEA-5/6 lands. Counting those as rate 0.0 fakes a perfect record — the
# exact absence-as-zero class the pack bans (C3). A cohort type absent from
# this table needs no gate: its substrate (the scorecard feed) is always
# present alongside the draw.
SUBSTRATE_KNOWN_PREDICATE: dict[str, str] = {
    "hematoma": covered_row_predicate("f"),
    "difficult_vein": "f.is_dv_flagged IS NOT NULL",
}

# MOVE TO REGISTRY — At-Home vs ServiceHub is a dimension of the fact row (collection_type / channel),
# not a second metric. Values on the live table are UNVERIFIED from this build box.
COLLECTION_MODE_SQL = (
    "CASE WHEN lower(coalesce(f.collection_type, '')) LIKE 'occ%' "
    "OR lower(coalesce(f.channel, '')) LIKE 'occ%' THEN 'occ' ELSE 'at_home' END"
)

# Coverage lines — contract items 16–22 + the R44 pair (difficult vein AND geriatric, two lines).
COVERAGE_LINES: list[dict[str, Any]] = [
    {
        "line_code": "post_induction_refresher",
        "display_name": "Post-induction refresher",
        "cadence": "Monthly",
        "modes": ["at_home", "occ"],
        "streams": ["mple", "offline"],
    },
    {
        "line_code": "paediatric",
        "display_name": "Pediatric",
        "cadence": "Weekly",
        "modes": ["at_home", "occ"],
        "streams": ["mple", "offline"],
    },
    {
        "line_code": "at_home_in_person",
        "display_name": "At-Home in-person",
        "cadence": "Weekly",
        "modes": ["at_home"],
        "streams": ["offline"],
    },
    {"line_code": "occ_mple", "display_name": "ServiceHub MPLE", "cadence": "Weekly", "modes": ["occ"], "streams": ["mple"]},
    {
        "line_code": "difficult_vein",
        "display_name": "Difficult vein",
        "cadence": "Weekly",
        "modes": ["at_home", "occ"],
        "streams": ["mple", "offline"],
        "cohort_type": True,
    },
    {
        "line_code": "geriatric",
        "display_name": "Geriatric",
        "cadence": "Weekly",
        "modes": ["at_home", "occ"],
        "streams": ["mple", "offline"],
        "cohort_type": True,
    },
]

WAVE_STATE_LABEL: dict[int, str] = {
    2110: "Draft",
    2120: "Open",
    2130: "Inactive",
    2140: "Suspended",
    2150: "Closed",
    2160: "Superseded",
    2170: "Purged",
    2180: "Trained",
}
CERTIFIED_LADDER = ("completed", "expert_certified")

NOT_SELECTED_REASON_LABEL = {
    "below_n_floor": "below the n floor",
    "exited": "exited",
    "already_in_cohort": "already in a cohort",
    "other": "other",
}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _iso(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def _rec(row: Any) -> dict[str, Any]:
    return {k: _iso(v) for k, v in dict(row).items()}


async def _table_exists(conn: Any, qualified: str) -> bool:
    try:
        return await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", qualified)
    except Exception:
        return False


async def _column_exists(conn: Any, schema: str, table: str, column: str) -> bool:
    try:
        return bool(
            await conn.fetchval(
                "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                "WHERE table_schema=$1 AND table_name=$2 AND column_name=$3)",
                schema,
                table,
                column,
            )
        )
    except Exception:
        return False


async def _envelope(conn: Any, ctx: AccessContext, period_end: Optional[date] = None) -> dict[str, Any]:
    """Shared envelope (DATA-CONTRACT §1.2): as_of · provisional · test_excluded ·
    wire_state · degraded from the latest succeeded build_run. The contract
    requires every rate 200 to carry ALL five keys; this envelope shipped with
    only two (2026-09-01 audit). ``provisional`` needs the caller's period_end
    (within 7 days of as_of); callers with no period concept leave it None."""
    out: dict[str, Any] = {
        "as_of": None,
        "provisional": None,
        "test_excluded": {"specialist": None, "hubs": None},
        "wire_state": None,
        "degraded": None,
        "can_write": can_write(ctx),
        "blocked_on": [],
    }
    if not await _table_exists(conn, "specialist_wbr.build_run"):
        out["blocked_on"].append("specialist_wbr.build_run")
        return out
    row = await conn.fetchrow(
        "SELECT ended_at, reconciliation_result FROM specialist_wbr.build_run "
        "WHERE status = 'succeeded' ORDER BY ended_at DESC NULLS LAST LIMIT 1"
    )
    if row is None:
        out["blocked_on"].append("specialist_wbr.build_run (no succeeded run)")
        return out
    out["as_of"] = _iso(row["ended_at"])
    if period_end is not None and row["ended_at"] is not None:
        out["provisional"] = (row["ended_at"].date() - period_end).days < 7
    rr = row["reconciliation_result"]
    if isinstance(rr, str):
        try:
            rr = json.loads(rr)
        except ValueError:
            rr = None
    if isinstance(rr, dict):
        if isinstance(rr.get("test_excluded"), dict):
            te = rr["test_excluded"]
            out["test_excluded"] = {"specialist": te.get("specialist"), "hubs": te.get("hubs")}
        if isinstance(rr.get("wire_state"), dict):
            out["wire_state"] = rr["wire_state"]
    try:
        # Same degraded rule as the heatmap read (#246): a failure NEWER than
        # the newest success. Absent table -> None (absence, never False-as-fact).
        out["degraded"] = await conn.fetchval(
            """
            SELECT BOOL_OR(
              (state_code = 3040 OR status = 'failed')
              AND ended_at > COALESCE(
                (SELECT MAX(ended_at) FROM specialist_wbr.build_run
                  WHERE state_code = 3120 OR status = 'succeeded'),
                '-infinity'::timestamptz)
            ) FROM specialist_wbr.build_run
            """
        )
    except Exception:
        out["degraded"] = None
    return out


def _scope_filter(scope: str) -> tuple[str, list[Any]]:
    """`scope` is national or a city code (lld §3). Returns (sql fragment on cw, params)."""
    s = (scope or "national").strip()
    if s.lower() in ("national", "city", "hubs"):
        # `city`/`hubs` arrive from the shell's scope switch without a value; the row
        # selector has no specific value, so it keeps the nationwide read default.
        return "", []
    return "AND upper(cw.scope) = upper($1)", [s]


def _period_window(period: str | None) -> tuple[date, date, str]:
    """Parse the period parameter. Forms: 30d · 2026-W34 · 2026-08 · YYYY-MM-DD..YYYY-MM-DD."""
    today = ist_today()
    p = (period or "30d").strip()
    m = re.fullmatch(r"(\d+)d", p)
    if m:
        n = int(m.group(1))
        return today - timedelta(days=n - 1), today, "rolling"
    m = re.fullmatch(r"(\d{4})-W(\d{2})", p)
    if m:
        start = date.fromisocalendar(int(m.group(1)), int(m.group(2)), 1)
        return start, start + timedelta(days=6), "iso_week"
    m = re.fullmatch(r"(\d{4})-(\d{2})", p)
    if m:
        start = date(int(m.group(1)), int(m.group(2)), 1)
        nxt = date(start.year + (start.month // 12), start.month % 12 + 1, 1)
        return start, nxt - timedelta(days=1), "calendar_month"
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})", p)
    if m:
        a, b = date.fromisoformat(m.group(1)), date.fromisoformat(m.group(2))
        if a > b:
            raise HTTPException(422, "period: since is after until")
        return a, b, "custom"
    raise HTTPException(422, f"period: unknown form {p!r}; use 30d, 2026-W34, 2026-08 or YYYY-MM-DD..YYYY-MM-DD")


def _pct(num: int | None, den: int | None) -> float | None:
    if num is None or den is None or den == 0:
        return None
    return round(100.0 * num / den, 1)


def _rate_per_1000(events: int | None, draws: int | None) -> float | None:
    if events is None or draws is None or draws < LOW_N_FLOOR:
        return None
    return round(1000.0 * events / draws, 2)


def _wave_public(row: Any) -> dict[str, Any]:
    d = _rec(row)
    code = int(d.get("state_code") or 0)
    d["state_label"] = WAVE_STATE_LABEL.get(code, str(code))
    d["backfilled"] = d.get("selection_rule") == BACKFILL_RULE
    ct = COHORT_TYPES.get(d.get("cohort_type") or "", {})
    d.setdefault("badge_label", ct.get("label", d.get("cohort_type")))
    d.setdefault("badge_color", ct.get("badge_color", "neutral"))
    for k in ("baseline_window", "outcome_window"):
        if k in d and d[k] is not None and not isinstance(d[k], str):
            d[k] = str(d[k])
    return d


# --------------------------------------------------------------------------- #
# SQL — waves and members
# --------------------------------------------------------------------------- #

WAVE_SELECT = """
SELECT cw.wave_id, cw.cohort_id, c.cohort_name, c.cohort_type, c.badge_color, c.badge_label,
       cw.wave_no, cw.scope, cw.state_code, cw.delivery_mode, cw.course_name,
       cw.selection_window_start, cw.selection_window_end, cw.selection_rule,
       cw.trained_on, cw.trained_on_planned, cw.member_count,
       cw.baseline_window::text AS baseline_window, cw.outcome_window::text AS outcome_window,
       cw.created_at, cw.created_by, cw.closed_at, cw.closed_by,
       cw.supersedes_wave_id, cw.superseded_by_wave_id
  FROM specialist_wbr.cohort_wave cw
  JOIN specialist_wbr.cohort c ON c.cohort_id = cw.cohort_id
"""


def _member_sql(has_fact: bool, has_offline: bool, cohort_type: str) -> str:
    pred = METRIC_PREDICATE.get(cohort_type, "FALSE")
    known_pred = SUBSTRATE_KNOWN_PREDICATE.get(cohort_type)
    known = f"COUNT(*) FILTER (WHERE {known_pred})" if known_pred else "COUNT(*)"
    if has_fact:
        fact_cols = f"""
       (SELECT COUNT(*) FROM specialist_wbr.order_fact f
         WHERE f.specialist_id = cm.specialist_id AND f.task_status = 3
           AND f.e_date BETWEEN cw.selection_window_start AND cw.selection_window_end) AS draws_n,
       (SELECT COUNT(*) FILTER (WHERE {pred}) FROM specialist_wbr.order_fact f
         WHERE f.specialist_id = cm.specialist_id AND f.task_status = 3
           AND f.e_date BETWEEN cw.selection_window_start AND cw.selection_window_end) AS baseline_events,
       (SELECT {known} FROM specialist_wbr.order_fact f
         WHERE f.specialist_id = cm.specialist_id AND f.task_status = 3
           AND f.e_date BETWEEN cw.selection_window_start AND cw.selection_window_end) AS substrate_known_n,"""
    else:
        fact_cols = (
            "\n       NULL::bigint AS draws_n, NULL::bigint AS baseline_events, NULL::bigint AS substrate_known_n,"
        )
    if has_offline:
        offline_cols = """
       att.attended_on, att.attended AS offline_attended, att.score, att.max_score, att.result AS offline_result,"""
        offline_join = """
  LEFT JOIN LATERAL (
       -- max_score is a property of the COURSE (TrainingAcademy.course_config, mig 206),
       -- not of one attendance row; training_offline.attendance has no such
       -- column and `a.max_score` 500ed this query (found 2026-08-31).
       SELECT (s.occurred_at AT TIME ZONE 'Asia/Kolkata')::date AS attended_on,
              a.attended, a.score, ccx.max_score, a.result
         FROM training_offline.attendance a
         JOIN training_offline.session s ON s.session_id = a.session_id
         LEFT JOIN TrainingAcademy.course_config ccx ON ccx.course_name = s.course_name
        WHERE a.specialist_id = cm.specialist_id AND s.wave_id = cw.wave_id
          AND s.course_name = cw.course_name
          AND s.state_code IN (4120, 4150) AND s.superseded_by_id IS NULL
          AND a.state_code IN (4220, 4230, 4250) AND a.superseded_by_id IS NULL
        ORDER BY s.occurred_at DESC, a.attendance_id DESC LIMIT 1) att ON TRUE"""
    else:
        offline_cols = "\n       NULL::date AS attended_on, NULL::boolean AS offline_attended, NULL::int AS score, NULL::int AS max_score, NULL::text AS offline_result,"
        offline_join = ""
    return f"""
SELECT cm.member_id, cm.wave_id, cm.cohort_id, cm.specialist_id, cm.joined_at, cm.left_at,
       cm.nomination_source, cm.not_selected_reason_code, cm.not_selected_reason_text,
       cm.state_code, cm.added_by, cm.confirmed_by, cm.confirmed_at,
       m.name_canonical AS name, m.emp_id, m.hub_id, m.hub_name, m.city_code AS city, m.doj,
       cw.selection_rule, cw.trained_on, cw.trained_on_planned, cw.baseline_window, cw.course_name,
       {fact_cols}
       lcw.completed_at AS mple_completed_at, lcw.ladder_level, lcw.due_date,
       {offline_cols}
       EXISTS (SELECT 1 FROM specialist_wbr.cohort_member p
                WHERE p.cohort_id = cm.cohort_id AND p.specialist_id = cm.specialist_id
                  AND p.wave_id <> cm.wave_id AND p.joined_at < cm.joined_at) AS previously_in_cohort
  FROM specialist_wbr.cohort_member cm
  JOIN specialist_wbr.cohort_wave cw ON cw.wave_id = cm.wave_id
  LEFT JOIN specialist.master m ON m.specialist_id = cm.specialist_id
  LEFT JOIN specialist_wbr.latest_course_wave lcw
         ON lcw.employee_code = m.emp_id AND lcw.training_name = cw.course_name
  {offline_join}
 WHERE cm.wave_id = $1
 ORDER BY cm.member_id
"""


def _member_public(r: Any, has_fact: bool, has_offline: bool) -> dict[str, Any]:
    d = dict(r)
    draws = d.get("draws_n")
    events = d.get("baseline_events")
    known = d.get("substrate_known_n")
    if known is not None and known == 0:
        # Substrate absent for this window (dark wire / DV feed unlanded):
        # the honest answer is an absence, never events=0 -> rate 0.0.
        events = None
    state = int(d["state_code"])
    course = d.get("course_name")
    mple = None
    if course:
        if d.get("ladder_level") in CERTIFIED_LADDER and d.get("mple_completed_at"):
            mple = {"status": "completed", "completed_on": _iso(d["mple_completed_at"])[:10]}
        else:
            mple = {"status": "outstanding", "completed_on": None}
    offline = None
    if has_offline and d.get("attended_on"):
        offline = {
            "attended": d.get("offline_attended"),
            "attended_on": _iso(d["attended_on"]),
            "score": d.get("score"),
            "max_score": d.get("max_score"),
            "result": d.get("offline_result"),
        }
    if d.get("nomination_source") == "uploaded":
        reason = "uploaded roster"
    elif has_fact and draws == 0:
        reason = "rostered, idle in the window"
    else:
        reason = d.get("selection_rule")
    # R-6: late joiner = no full baseline before the pivot date.
    pivot = d.get("trained_on") or d.get("trained_on_planned")
    late = False
    if pivot and state in (2220, 2250):
        bw = d.get("baseline_window")
        if isinstance(bw, timedelta):
            window_open = pivot - bw
        else:
            window_open = pivot - timedelta(weeks=12)
        joined = d.get("joined_at")
        joined_d = joined.date() if isinstance(joined, datetime) else joined
        doj = d.get("doj")
        latest_start = max([x for x in (joined_d, doj) if x is not None] or [window_open])
        late = latest_start > window_open
    return {
        "member_id": d["member_id"],
        "specialist_id": d["specialist_id"],
        "emp_id": d.get("emp_id"),
        "name": d.get("name"),
        "hub_id": d.get("hub_id"),
        "hub": d.get("hub_name"),
        "city": d.get("city"),
        "draws_n": draws,
        "baseline_rate": _rate_per_1000(events, draws),
        "baseline_events": events,
        "n_too_low": (draws is not None and draws < LOW_N_FLOOR),
        "reason": reason,
        "previously_in_cohort": bool(d.get("previously_in_cohort")),
        "mple_completion": mple,
        "mple_due_date": _iso(d.get("due_date")),
        "offline_attendance": offline,
        "state_code": state,
        "nomination_source": d.get("nomination_source"),
        "joined_at": _iso(d.get("joined_at")),
        "left_at": _iso(d.get("left_at")),
        "confirmed_by": d.get("confirmed_by"),
        "confirmed_at": _iso(d.get("confirmed_at")),
        "not_selected_reason_code": d.get("not_selected_reason_code"),
        "not_selected_reason_text": d.get("not_selected_reason_text"),
        "late_joiner": late,
    }


def _sentence_slots(wave: dict[str, Any], members: list[dict[str, Any]], has_offline: bool = True) -> dict[str, Any]:
    confirmed = [m for m in members if m["state_code"] in (2220, 2250)]
    not_sel = [m for m in members if m["state_code"] in (2230, 2240)]
    has_course = bool(wave.get("course_name"))
    completed = [m for m in confirmed if m["mple_completion"] and m["mple_completion"]["status"] == "completed"]
    outstanding = [m for m in confirmed if m["mple_completion"] and m["mple_completion"]["status"] == "outstanding"]
    deadline_days = None
    dues = [date.fromisoformat(m["mple_due_date"][:10]) for m in outstanding if m.get("mple_due_date")]
    if dues:
        deadline_days = (min(dues) - ist_today()).days
    offline = [m["offline_attendance"] for m in confirmed if m.get("offline_attendance")]
    has_offline = has_offline and has_course
    label = COHORT_TYPES.get(wave.get("cohort_type") or "", {}).get("label", wave.get("cohort_type"))
    return {
        "wave_name": f"{label} wave {wave['wave_no']}",
        "candidates_n": len(members),
        "confirmed_n": len(confirmed),
        "not_selected_n": len(not_sel),
        "not_selected_below_floor_n": sum(1 for m in not_sel if m["not_selected_reason_code"] == "below_n_floor"),
        "not_selected_exited_n": sum(1 for m in not_sel if m["not_selected_reason_code"] == "exited"),
        "training_date": wave.get("trained_on"),
        "planned_training_date": wave.get("trained_on_planned"),
        "delivery_mode": wave["delivery_mode"],
        "mple_completed_n": len(completed) if has_course else None,
        "mple_total_n": len(confirmed) if has_course else None,
        "outstanding_n": len(outstanding) if has_course else None,
        "deadline_days": deadline_days,
        "offline_recorded_n": len(offline) if has_offline else None,
        "offline_unrecorded_n": len(confirmed) - len(offline) if has_offline else None,
        "offline_attended_n": sum(a["attended"] is True for a in offline) if has_offline else None,
        "offline_absent_n": sum(a["attended"] is False for a in offline) if has_offline else None,
        "offline_passed_n": sum(a["attended"] is True and a["result"] == "pass" for a in offline)
        if has_offline
        else None,
        "offline_failed_n": sum(a["attended"] is True and a["result"] == "fail" for a in offline)
        if has_offline
        else None,
        "offline_done_n": sum(a["attended"] is True and a["result"] == "done" for a in offline)
        if has_offline
        else None,
        "wave_state": WAVE_STATE_LABEL.get(int(wave["state_code"]), None),
    }


async def _load_wave(conn: Any, wave_id: int) -> dict[str, Any]:
    row = await conn.fetchrow(WAVE_SELECT + " WHERE cw.wave_id = $1", wave_id)
    if row is None:
        raise HTTPException(404, f"wave {wave_id} not found")
    return _wave_public(row)


async def _load_members(conn: Any, wave: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    blocked: list[str] = []
    has_fact = await _table_exists(conn, "specialist_wbr.order_fact")
    has_offline = await _table_exists(conn, "training_offline.attendance")
    if not has_fact:
        blocked.append("specialist_wbr.order_fact")
    if not has_offline:
        blocked.append("training_offline.attendance (V2-LOG)")
    if not wave.get("course_name"):
        blocked.append("Choose a course for this wave to track training")
    rows = await conn.fetch(_member_sql(has_fact, has_offline, wave.get("cohort_type") or ""), wave["wave_id"])
    members = [_member_public(r, has_fact, has_offline) for r in rows]
    return members, blocked


# --------------------------------------------------------------------------- #
# Reads
# --------------------------------------------------------------------------- #


@router.get("/v1/waves", summary="Wave list (C2a)")
async def list_waves(
    scope: str = Query(default="national"),
    cohort_type: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None, description="Draft|Open|Trained|Closed"),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    env = await _envelope(conn, ctx)
    frag, params = _scope_filter(scope)
    where = ["TRUE"]
    if frag:
        where.append(frag[4:])
    if cohort_type:
        if cohort_type not in COHORT_TYPES:
            raise HTTPException(422, f"cohort_type: unknown {cohort_type!r}")
        params.append(cohort_type)
        where.append(f"c.cohort_type = ${len(params)}")
    if state:
        codes = [k for k, v in WAVE_STATE_LABEL.items() if v.lower() == state.lower()]
        if not codes:
            raise HTTPException(422, f"state: unknown {state!r}; use Draft|Open|Trained|Closed")
        params.append(codes[0])
        where.append(f"cw.state_code = ${len(params)}")
    rows = await conn.fetch(
        WAVE_SELECT + " WHERE " + " AND ".join(where) + " ORDER BY cw.created_at DESC, cw.wave_id DESC", *params
    )
    has_offline = await _table_exists(conn, "training_offline.attendance")
    waves = []
    for r in rows:
        w = _wave_public(r)
        stats = await conn.fetchrow(
            """
            SELECT COUNT(*) FILTER (WHERE cm.state_code IN (2220, 2250)) AS confirmed_n,
                   COUNT(*) FILTER (WHERE cm.state_code IN (2220, 2250)
                                      AND lcw.ladder_level IN ('completed','expert_certified')) AS mple_done
              FROM specialist_wbr.cohort_member cm
              LEFT JOIN specialist.master m ON m.specialist_id = cm.specialist_id
              LEFT JOIN specialist_wbr.latest_course_wave lcw
                     ON lcw.employee_code = m.emp_id AND lcw.training_name = $2
             WHERE cm.wave_id = $1
            """,
            w["wave_id"],
            w.get("course_name"),
        )
        confirmed_n = int(stats["confirmed_n"]) if stats else 0
        w["completion_mple_pct"] = (
            _pct(int(stats["mple_done"]), confirmed_n) if (stats and w.get("course_name")) else None
        )
        offline_pct = None
        if has_offline and w.get("course_name"):
            done = await conn.fetchval(
                """
                SELECT COUNT(DISTINCT cm.specialist_id)
                  FROM specialist_wbr.cohort_member cm
                  JOIN LATERAL (
                      SELECT a.attended, a.result
                        FROM training_offline.attendance a
                        JOIN training_offline.session s ON s.session_id = a.session_id
                       WHERE a.specialist_id = cm.specialist_id AND s.wave_id = cm.wave_id
                         AND s.course_name = $2
                         AND s.state_code IN (4120, 4150) AND s.superseded_by_id IS NULL
                         AND a.state_code IN (4220, 4230, 4250) AND a.superseded_by_id IS NULL
                       ORDER BY s.occurred_at DESC, a.attendance_id DESC LIMIT 1
                  ) att ON att.attended = TRUE AND att.result IN ('pass', 'done')
                 WHERE cm.wave_id = $1 AND cm.state_code IN (2220, 2250)
                """,
                w["wave_id"],
                w["course_name"],
            )
            offline_pct = _pct(int(done or 0), confirmed_n)
        w["completion_offline_pct"] = offline_pct
        waves.append(w)
    return {
        "waves": waves,
        "hmo_scope_hub_ids": None,
        "hmo_empty_message": None,
        **env,
    }


@router.get("/v1/waves/courses", summary="Courses a wave can train (TrainingAcademy.course_config, read-only)")
async def list_courses(conn: Any = Depends(get_db)) -> dict[str, Any]:
    if not await _table_exists(conn, "TrainingAcademy.course_config"):
        raise HTTPException(503, detail="TrainingAcademy.course_config absent")
    has_mode = await _column_exists(conn, "trainingacademy", "course_config", "delivery_mode")
    mode_col = "delivery_mode" if has_mode else "NULL::text AS delivery_mode"
    rows = await conn.fetch(f"SELECT course_name, {mode_col} FROM TrainingAcademy.course_config ORDER BY course_name")
    return {
        "courses": [{"course_name": r["course_name"], "delivery_mode": r["delivery_mode"]} for r in rows],
        "delivery_mode_source": "TrainingAcademy.course_config.delivery_mode" if has_mode else None,
        "blocked_on": [] if has_mode else ["TrainingAcademy.course_config.delivery_mode (migration 206, V2-LOG)"],
    }


# ---- coverage (C4a / C4b) --------------------------------------------------


async def _coverage_population(conn: Any, scope: str, since: date, until: date) -> dict[str, Any]:
    """Materialise the per-FieldSpecialist facts once; every aggregate and every drill reads this."""
    if not await _table_exists(conn, "specialist_wbr.order_fact"):
        raise HTTPException(503, detail=FACT_ABSENT_DETAIL)
    frag, params = "", [since, until]
    s = (scope or "national").strip()
    if s.lower() not in ("national", "city", "hubs"):
        params.append(s)
        frag = f"AND upper(f.city) = upper(${len(params)})"
    den_rows = await conn.fetch(
        f"""
        SELECT f.specialist_id, {COLLECTION_MODE_SQL} AS mode, COUNT(*) AS draws,
               MAX(m.emp_id) AS emp_id, MAX(m.name_canonical) AS name, MAX(m.hub_name) AS hub_name, MAX(m.city_code) AS city
          FROM specialist_wbr.order_fact f
          LEFT JOIN specialist.master m ON m.specialist_id = f.specialist_id
         WHERE f.task_status = 3 AND f.e_date BETWEEN $1 AND $2 {frag}
         GROUP BY f.specialist_id, {COLLECTION_MODE_SQL}
        """,
        *params,
    )
    active = await conn.fetch(
        "SELECT specialist_id, emp_id, name_canonical AS name, hub_name, city_code AS city FROM specialist.master "
        "WHERE status = 'active' AND is_deleted = FALSE" + (" AND upper(city_code) = upper($1)" if frag else ""),
        *([s] if frag else []),
    )
    certs = await conn.fetch(
        "SELECT employee_code, training_name, completed_at FROM specialist_wbr.latest_course_wave "
        "WHERE ladder_level IN ('completed','expert_certified')"
    )
    has_offline = await _table_exists(conn, "training_offline.attendance")
    offline_rows: list[Any] = []
    attendance_in_window = 0
    if has_offline:
        offline_rows = await conn.fetch(
            "SELECT a.specialist_id, s.course_name, (s.occurred_at AT TIME ZONE 'Asia/Kolkata')::date AS attended_on "
            "FROM training_offline.attendance a "
            "JOIN training_offline.session s ON s.session_id = a.session_id "
            "WHERE a.attended = TRUE AND a.result = 'pass' "
            "AND a.state_code IN (4220, 4250) AND a.superseded_by_id IS NULL "
            "AND s.state_code IN (4120, 4150) AND s.superseded_by_id IS NULL"
        )
        attendance_in_window = int(
            await conn.fetchval(
                "SELECT COUNT(*) FROM training_offline.attendance a JOIN training_offline.session s "
                "ON s.session_id = a.session_id WHERE a.attended = TRUE "
                "AND (s.occurred_at AT TIME ZONE 'Asia/Kolkata')::date BETWEEN $1 AND $2 "
                "AND a.state_code IN (4220, 4250) AND a.superseded_by_id IS NULL "
                "AND s.state_code IN (4120, 4150) AND s.superseded_by_id IS NULL",
                since,
                until,
            )
            or 0
        )
    # course per line: the most recent wave of that cohort type names it; None ⇒ MPLE stream unknowable
    course_rows = await conn.fetch(
        "SELECT DISTINCT ON (c.cohort_type) c.cohort_type, cw.course_name FROM specialist_wbr.cohort_wave cw "
        "JOIN specialist_wbr.cohort c ON c.cohort_id = cw.cohort_id WHERE cw.course_name IS NOT NULL "
        "ORDER BY c.cohort_type, cw.created_at DESC"
    )
    line_course = {r["cohort_type"]: r["course_name"] for r in course_rows}
    return {
        "den": [dict(r) for r in den_rows],
        "active": [dict(r) for r in active],
        "certs": [dict(r) for r in certs],
        "offline": [dict(r) for r in offline_rows],
        "has_offline": has_offline,
        "attendance_in_window": attendance_in_window,
        "line_course": line_course,
    }


def _coverage_lines(pop: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    blocked: list[str] = []
    if not pop["has_offline"]:
        blocked.append("training_offline.attendance (V2-LOG)")
    drew_ids = {d["specialist_id"] for d in pop["den"]}
    rostered_idle = sum(1 for a in pop["active"] if a["specialist_id"] not in drew_ids)
    cert_by_course: dict[str, set[str]] = {}
    for c in pop["certs"]:
        cert_by_course.setdefault(c["training_name"], set()).add(c["employee_code"])
    off_by_course: dict[str, set[int]] = {}
    for o in pop["offline"]:
        off_by_course.setdefault(o["course_name"], set()).add(o["specialist_id"])
    lines: list[dict[str, Any]] = []
    for spec in COVERAGE_LINES:
        course = pop["line_course"].get(spec["line_code"])
        if course is None and "mple" in spec["streams"]:
            blocked.append(f"course for coverage line {spec['line_code']} (no wave names one yet)")
        for mode in spec["modes"]:
            den = [d for d in pop["den"] if d["mode"] == mode]
            den_n = len(den)
            mple_num = mple_den = off_num = off_den = None
            one_stream = None
            if "mple" in spec["streams"] and course is not None:
                mple_den = den_n
                mple_num = sum(1 for d in den if d.get("emp_id") in cert_by_course.get(course, set()))
            if (
                "offline" in spec["streams"]
                and pop["has_offline"]
                and (course is not None or spec["line_code"] == "at_home_in_person")
            ):
                off_den = den_n
                passes = (
                    off_by_course.get(course, set()) if course is not None else {o["specialist_id"] for o in pop["offline"]}
                )
                off_num = sum(1 for d in den if d["specialist_id"] in passes)
            if mple_num is not None and off_num is not None:
                c_m = {d["specialist_id"] for d in den if d.get("emp_id") in cert_by_course.get(course, set())}
                c_o = {d["specialist_id"] for d in den if d["specialist_id"] in off_by_course.get(course, set())}
                one_stream = len(c_m ^ c_o)
            lines.append(
                {
                    "line_code": spec["line_code"],
                    "display_name": spec["display_name"],
                    "cadence": spec["cadence"],
                    "is_cohort_type": bool(spec.get("cohort_type")),
                    "collection_mode": mode,
                    "course_name": course,
                    "certified_mple_pct": _pct(mple_num, mple_den),
                    "certified_mple_num": mple_num,
                    "certified_mple_den": mple_den,
                    "certified_offline_pct": _pct(off_num, off_den),
                    "certified_offline_num": off_num,
                    "certified_offline_den": off_den,
                    "at_home_in_person_count": pop["attendance_in_window"]
                    if (spec["line_code"] == "at_home_in_person" and pop["has_offline"])
                    else None,
                    "rostered_idle_n": rostered_idle,
                    "in_one_stream_only_n": one_stream,
                    "mple_applicable": "mple" in spec["streams"],
                    "offline_applicable": "offline" in spec["streams"],
                }
            )
    return lines, blocked


@router.get("/v1/waves/coverage", summary="Coverage against the training contract (C4a)")
async def coverage(
    scope: str = Query(default="national"),
    period: str = Query(default="30d"),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    since, until, grain = _period_window(period)
    if since < R5_FLOOR:
        raise HTTPException(422, f"period since {since} is before the R5 floor {R5_FLOOR}")
    env = await _envelope(conn, ctx, period_end=until)
    pop = await _coverage_population(conn, scope, since, until)
    lines, blocked = _coverage_lines(pop)
    env["blocked_on"] = env["blocked_on"] + blocked
    return {
        "lines": lines,
        "denominator_definition": DENOMINATOR_DEFINITION,
        "period": {"grain": grain, "since": since.isoformat(), "until": until.isoformat()},
        "scope": {
            "kind": "national" if (scope or "national").lower() in ("national", "city", "hubs") else "city",
            "city_code": None if (scope or "national").lower() in ("national", "city", "hubs") else scope,
        },
        **env,
    }


@router.get("/v1/waves/coverage/rows", summary="Coverage drill-through rows (C4b, R3)")
async def coverage_rows(
    line: str = Query(...),
    collection_mode: Literal["at_home", "occ"] = Query(...),
    stream: Literal["mple", "offline"] = Query(...),
    side: Literal["numerator", "denominator"] = Query(...),
    scope: str = Query(default="national"),
    period: str = Query(default="30d"),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    spec = next((s for s in COVERAGE_LINES if s["line_code"] == line), None)
    if spec is None:
        raise HTTPException(422, f"line: unknown {line!r}")
    since, until, _ = _period_window(period)
    if since < R5_FLOOR:
        # R5: no metric is defined before 2026-01-01 — same 422 the summary
        # endpoint raises; the drill and CSV accepted pre-floor periods (audit).
        raise HTTPException(422, f"period since {since} is before the R5 floor {R5_FLOOR}")
    pop = await _coverage_population(conn, scope, since, until)
    course = pop["line_course"].get(line)
    den = [d for d in pop["den"] if d["mode"] == collection_mode]
    if side == "denominator":
        rows = den
    elif stream == "mple":
        certified = {c["employee_code"] for c in pop["certs"] if c["training_name"] == course}
        rows = [d for d in den if d.get("emp_id") in certified] if course is not None else []
    elif not pop["has_offline"]:
        rows = []
    else:
        passes = {o["specialist_id"] for o in pop["offline"] if course is None or o["course_name"] == course}
        rows = [d for d in den if d["specialist_id"] in passes]
    out = [{k: _iso(v) for k, v in r.items()} for r in rows]
    return {
        "rows": out,
        "side": side,
        "stream": stream,
        "line": line,
        "collection_mode": collection_mode,
        "n": len(out),
        "definition": DENOMINATOR_DEFINITION
        if side == "denominator"
        else f"certified ({stream}) among the denominator",
    }


# ---- export (C9) -----------------------------------------------------------


def _csv_stream(
    header: list[str], rows: list[list[Any]], preamble: list[str] | None = None
) -> AsyncGenerator[str, None]:
    async def gen() -> AsyncGenerator[str, None]:
        buf = io.StringIO()
        w = csv.writer(buf)
        for line in preamble or []:
            buf.write(f"# {line}\n")
        w.writerow(header)
        yield buf.getvalue()
        for r in rows:
            buf = io.StringIO()
            csv.writer(buf).writerow(["" if v is None else v for v in r])
            yield buf.getvalue()

    return gen()


@router.get("/v1/waves/export.csv", summary="Members or coverage CSV (C9, RF-14 server-side stream)")
async def export_csv(
    what: Literal["members", "coverage"] = Query(...),
    wave_id: Optional[int] = Query(default=None),
    scope: str = Query(default="national"),
    period: str = Query(default="30d"),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> StreamingResponse:
    env = await _envelope(conn, ctx)
    if what == "members":
        if wave_id is None:
            raise HTTPException(422, "wave_id required for what=members")
        wave = await _load_wave(conn, wave_id)
        members, _ = await _load_members(conn, wave)
        header = [
            "member_id",
            "specialist_id",
            "emp_id",
            "name",
            "hub",
            "city",
            "draws_n",
            "baseline_rate",
            "reason",
            "previously_in_cohort",
            "mple_completion_status",
            "mple_completed_on",
            "offline_attended",
            "offline_attended_on",
            "offline_score",
            "offline_max_score",
            "offline_result",
            "state_code",
            "confirmed_by",
            "confirmed_at",
            "not_selected_reason_code",
            "not_selected_reason_text",
            "late_joiner_r6",
        ]
        rows = [
            [
                m["member_id"],
                m["specialist_id"],
                m["emp_id"],
                m["name"],
                m["hub"],
                m["city"],
                m["draws_n"],
                m["baseline_rate"] if m["baseline_rate"] is not None else ("n too low" if m["n_too_low"] else None),
                m["reason"],
                m["previously_in_cohort"],
                (m["mple_completion"] or {}).get("status"),
                (m["mple_completion"] or {}).get("completed_on"),
                (m["offline_attendance"] or {}).get("attended"),
                (m["offline_attendance"] or {}).get("attended_on"),
                (m["offline_attendance"] or {}).get("score"),
                (m["offline_attendance"] or {}).get("max_score"),
                (m["offline_attendance"] or {}).get("result"),
                m["state_code"],
                m["confirmed_by"],
                m["confirmed_at"],
                m["not_selected_reason_code"],
                m["not_selected_reason_text"],
                m["late_joiner"],
            ]
            for m in members
        ]
        preamble = [
            f"wave {wave['wave_id']} · {wave['cohort_name']} wave {wave['wave_no']} · scope {wave['scope']}",
            f"as_of {env['as_of']}",
            COMPARATOR_NOTE,
            "MPLE completion and offline attendance are two streams and are never summed",
        ]
        filename = f"waves-members-{wave_id}.csv"
    else:
        since, until, grain = _period_window(period)
        if since < R5_FLOOR:
            raise HTTPException(422, f"period since {since} is before the R5 floor {R5_FLOOR}")
        pop = await _coverage_population(conn, scope, since, until)
        lines, _ = _coverage_lines(pop)
        header = [
            "line_code",
            "display_name",
            "cadence",
            "collection_mode",
            "course_name",
            "certified_mple_pct",
            "certified_mple_num",
            "certified_mple_den",
            "certified_offline_pct",
            "certified_offline_num",
            "certified_offline_den",
            "at_home_in_person_count",
            "rostered_idle_n",
            "in_one_stream_only_n",
        ]
        rows = [[ln[k] for k in header] for ln in lines]
        preamble = [
            f"scope {scope} · period {grain} {since}..{until}",
            f"as_of {env['as_of']}",
            f"denominator: {DENOMINATOR_DEFINITION}",
            f"test entities excluded once at the fact table: FieldSpecialist {env['test_excluded']['specialist']} hubs {env['test_excluded']['hubs']}",
            "certified (MPLE) and certified (offline) are two column groups and are never summed",
        ]
        filename = f"waves-coverage-{scope}-{period}.csv"
    return StreamingResponse(
        _csv_stream(header, rows, preamble),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "X-Row-Count": str(len(rows))},
    )


# ---- detail + archive ------------------------------------------------------


@router.get("/v1/waves/{wave_id}", summary="Wave detail: sentence slots + member table (C2b)")
async def get_wave(
    wave_id: int,
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    wave = await _load_wave(conn, wave_id)
    env = await _envelope(conn, ctx, period_end=date.fromisoformat(wave["selection_window_end"]))
    members, blocked = await _load_members(conn, wave)
    late = [m for m in members if m["late_joiner"]]
    env["blocked_on"] = env["blocked_on"] + blocked
    has_offline = "training_offline.attendance (V2-LOG)" not in blocked
    course_editable = has_offline and int(wave["state_code"]) in (2110, 2120)
    if course_editable:
        course_editable = not await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM training_offline.session WHERE wave_id = $1)", wave_id
        )
    return {
        "wave": wave,
        "sentence_slots": _sentence_slots(wave, members, has_offline),
        "course_editable": course_editable and can_write(ctx),
        "members": members,
        "comparator_note": COMPARATOR_NOTE,
        "late_joiners": {"n": len(late), "reason": R6_LATE_JOINER_REASON, "specialist_ids": [m["specialist_id"] for m in late]},
        "hmo_scope_hub_ids": None,
        "hmo_empty_message": None,
        **env,
    }


@router.get("/v1/waves/{wave_id}/archive", summary="The intervention batch a close wrote (C11, read-only)")
async def get_archive(
    wave_id: int, ctx: AccessContext = Depends(get_ctx), conn: Any = Depends(get_db)
) -> dict[str, Any]:
    wave = await _load_wave(conn, wave_id)
    if int(wave["state_code"]) != 2150:
        return {
            "closed": False,
            "wave": wave,
            "interventions": [],
            "note": "wave not closed — the archive asserts nothing before close",
        }
    rows = await conn.fetch(
        """
        SELECT i.intervention_id, i.specialist_id, m.name_canonical AS name, m.emp_id, i.occurred_on, i.type, i.remark, i.source,
               i.cohort_id, i.wave_id, i.attendance_id, i.logged_by, i.logged_at, i.state_code, i.superseded_by_id
          FROM specialist_wbr.intervention i
          LEFT JOIN specialist.master m ON m.specialist_id = i.specialist_id
         WHERE i.wave_id = $1
         ORDER BY i.intervention_id
        """,
        wave_id,
    )
    note = BACKFILL_NOTE if wave["backfilled"] else None
    if wave["delivery_mode"] == "online" and not rows:
        note = "online wave — completions live in the MPLE stream; no intervention batch is written at close (R65/R66)"
    return {
        "closed": True,
        "wave": wave,
        "interventions": [_rec(r) for r in rows],
        "note": note,
        "remark": f"{wave['cohort_name']} wave {wave['wave_no']}",
    }


# --------------------------------------------------------------------------- #
# Writes (C5–C8a) — training_team and above
# --------------------------------------------------------------------------- #


SpecialistId = Annotated[int, Field(strict=True, gt=0, le=9007199254740991)]


async def _validate_member_ids(conn: Any, ids: list[int]) -> None:
    if not ids:
        return
    rows = await conn.fetch(
        "SELECT i.specialist_id FROM specialist_360.identity i "
        "JOIN specialist.master m ON m.specialist_id = i.specialist_id "
        "WHERE i.specialist_id = ANY($1::bigint[]) AND i.is_deleted = FALSE AND i.status = 'active'",
        sorted(set(ids)),
    )
    invalid = sorted(set(ids) - {int(r["specialist_id"]) for r in rows})
    if invalid:
        raise HTTPException(
            422, {"detail": "FieldSpecialist IDs must identify active, available FieldSpecialist", "invalid_specialist_ids": invalid}
        )


async def _validate_course(conn: Any, course_name: str, delivery_mode: str) -> None:
    if not await _table_exists(conn, "TrainingAcademy.course_config"):
        raise HTTPException(503, "Course catalogue unavailable")
    course = await conn.fetchrow("SELECT delivery_mode FROM TrainingAcademy.course_config WHERE course_name = $1", course_name)
    if course is None:
        raise HTTPException(422, "Choose a course from the course catalogue")
    if course["delivery_mode"] != delivery_mode:
        raise HTTPException(422, "Course delivery mode must match the wave")


class WaveCourseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course_name: str = Field(min_length=1)


@router.patch("/v1/waves/{wave_id}/course", dependencies=[Depends(require_wave_writer)])
async def configure_course(wave_id: int, body: WaveCourseBody, conn: Any = Depends(get_db)) -> dict[str, Any]:
    async with conn.transaction():
        # Log session-save and close take this same lock before reading course/state.
        wave = await conn.fetchrow("SELECT * FROM specialist_wbr.cohort_wave WHERE wave_id = $1 FOR UPDATE", wave_id)
        if wave is None:
            raise HTTPException(404, "wave not found")
        if int(wave["state_code"]) not in (2110, 2120):
            raise HTTPException(409, "Courses can only be configured on Draft or Open waves")
        if await conn.fetchval("SELECT EXISTS (SELECT 1 FROM training_offline.session WHERE wave_id = $1)", wave_id):
            raise HTTPException(409, "Course cannot change after a training session has been saved")
        await _validate_course(conn, body.course_name, wave["delivery_mode"])
        await conn.execute(
            "UPDATE specialist_wbr.cohort_wave SET course_name = $2 WHERE wave_id = $1", wave_id, body.course_name
        )
        return {"wave": await _load_wave(conn, wave_id)}


class CreateWaveBody(BaseModel):
    # extra='forbid' — any key outside this contract is 422 (R36 / R-20): a wave has
    # no measurement-exclusion attribute and an unknown key is never silently dropped.
    model_config = ConfigDict(extra="forbid")

    cohort_name: Optional[str] = None
    cohort_type: CohortType
    scope: str = "national"
    delivery_mode: Literal["online", "in_person"]
    course_name: Optional[str] = Field(default=None, min_length=1)
    selection_window_start: date
    selection_window_end: date
    selection_rule: str
    trained_on_planned: Optional[date] = None
    candidate_specialist_ids: list[SpecialistId] = []


@router.post(
    "/v1/waves", status_code=201, summary="Create a wave (C5, NOM-2)", dependencies=[Depends(require_wave_writer)]
)
async def create_wave(
    body: CreateWaveBody, ctx: AccessContext = Depends(get_ctx), conn: Any = Depends(get_db)
) -> dict[str, Any]:
    if body.selection_window_start < R5_FLOOR:
        raise HTTPException(422, f"selection_window_start before R5 floor {R5_FLOOR.isoformat()}")
    if body.selection_window_start > body.selection_window_end:
        raise HTTPException(422, "selection_window_start is after selection_window_end")
    if not body.selection_rule.strip():
        raise HTTPException(422, "selection_rule is required — the literal predicate is stored, not remembered")
    if body.course_name:
        await _validate_course(conn, body.course_name, body.delivery_mode)
    scope = (body.scope or "national").strip() or "national"
    meta = COHORT_TYPES[body.cohort_type]
    email = ctx_email(ctx)
    async with conn.transaction():
        await _validate_member_ids(conn, body.candidate_specialist_ids)
        cohort = None
        if body.cohort_name:
            cohort = await conn.fetchrow(
                "SELECT cohort_id FROM specialist_wbr.cohort WHERE cohort_name = $1 AND superseded_by_cohort_id IS NULL "
                "AND state_code IN (2010, 2020, 2030) ORDER BY cohort_id DESC LIMIT 1",
                body.cohort_name,
            )
        if cohort is None:
            cohort = await conn.fetchrow(
                "SELECT cohort_id FROM specialist_wbr.cohort WHERE cohort_type = $1 AND superseded_by_cohort_id IS NULL "
                "AND state_code IN (2010, 2020, 2030) ORDER BY cohort_id DESC LIMIT 1",
                body.cohort_type,
            )
        if cohort is None:
            cohort_name = body.cohort_name or f"{meta['label']} cohort"
            cohort = await conn.fetchrow(
                """
                INSERT INTO specialist_wbr.cohort (cohort_name, cohort_type, metric_id, badge_color, badge_label,
                                               state_code, created_by)
                VALUES ($1, $2, $3, $4, $5, 2020, $6)
                RETURNING cohort_id
                """,
                cohort_name,
                body.cohort_type,
                meta["metric_id"],
                meta["badge_color"],
                meta["label"],
                email,
            )
        cohort_id = int(cohort["cohort_id"])
        wave_no = int(
            await conn.fetchval(
                "SELECT COALESCE(MAX(wave_no), 0) + 1 FROM specialist_wbr.cohort_wave WHERE cohort_id = $1", cohort_id
            )
            or 1
        )
        wave_id = await conn.fetchval(
            """
            INSERT INTO specialist_wbr.cohort_wave
                (cohort_id, wave_no, delivery_mode, course_name, scope, selection_window_start, selection_window_end,
                 selection_rule, trained_on_planned, member_count, created_by, state_code)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, 2110)
            RETURNING wave_id
            """,
            cohort_id,
            wave_no,
            body.delivery_mode,
            body.course_name,
            scope,
            body.selection_window_start,
            body.selection_window_end,
            body.selection_rule,
            body.trained_on_planned,
            len(set(body.candidate_specialist_ids)),
            email,
        )
        inserted = 0
        for eid in sorted(set(body.candidate_specialist_ids)):
            await conn.execute(
                """
                INSERT INTO specialist_wbr.cohort_member
                    (wave_id, cohort_id, specialist_id, joined_at, nomination_source, added_by, state_code)
                VALUES ($1, $2, $3, $4::timestamptz, 'screen_nominated', $5, 2210)
                """,
                wave_id,
                cohort_id,
                eid,
                datetime.combine(body.selection_window_start, datetime.min.time(), tzinfo=timezone.utc),
                email,
            )
            inserted += 1
        await conn.execute(
            "UPDATE specialist_wbr.cohort SET state_code = 2020 WHERE cohort_id = $1 AND state_code = 2010", cohort_id
        )
    return {
        "wave_id": int(wave_id),
        "cohort_id": cohort_id,
        "wave_no": wave_no,
        "members_added": inserted,
        "state_code": 2110,
    }


@router.post(
    "/v1/waves/{wave_id}/members/{member_id}/confirm",
    summary="Confirm a member (C6)",
    dependencies=[Depends(require_wave_writer)],
)
async def confirm_member(
    wave_id: int, member_id: int, ctx: AccessContext = Depends(get_ctx), conn: Any = Depends(get_db)
) -> dict[str, Any]:
    email = ctx_email(ctx)
    async with conn.transaction():
        row = await conn.fetchrow(
            """
            UPDATE specialist_wbr.cohort_member
               SET state_code = 2220, confirmed_by = $3, confirmed_at = now()
             WHERE member_id = $1 AND wave_id = $2 AND state_code = 2210 AND left_at IS NULL
         RETURNING *
            """,
            member_id,
            wave_id,
            email,
        )
        if row is None:
            raise HTTPException(409, "member not provisional / already decided")
        await conn.execute(
            "UPDATE specialist_wbr.cohort_wave SET state_code = 2120 WHERE wave_id = $1 AND state_code = 2110", wave_id
        )
    return {"member": _rec(row), "state_code": 2220, "confirmed_by": email, "confirmed_at": _iso(row["confirmed_at"])}


class NotSelectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason_code: Literal["below_n_floor", "exited", "already_in_cohort", "other"]
    reason_text: Optional[str] = None


@router.post(
    "/v1/waves/{wave_id}/members/{member_id}/not-select",
    summary="Not-select a member with a reason (C6)",
    dependencies=[Depends(require_wave_writer)],
)
async def not_select_member(
    wave_id: int,
    member_id: int,
    body: NotSelectBody,
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    text = (body.reason_text or "").strip() or None
    if body.reason_code == "other" and not text:
        raise HTTPException(422, "reason_text required when reason_code=other")
    if body.reason_code != "other" and text:
        raise HTTPException(422, "reason_text only allowed when reason_code=other")
    # E1a: not-selected LEAVES 2210. exited → 2240 Suspended; everything else → 2230 Inactive (natural comparator).
    next_state = 2240 if body.reason_code == "exited" else 2230
    email = ctx_email(ctx)
    async with conn.transaction():
        row = await conn.fetchrow(
            """
            UPDATE specialist_wbr.cohort_member
               SET state_code = $3, left_at = now(), not_selected_reason_code = $4, not_selected_reason_text = $5,
                   confirmed_by = $6, confirmed_at = now()
             WHERE member_id = $1 AND wave_id = $2 AND state_code = 2210 AND left_at IS NULL
         RETURNING *
            """,
            member_id,
            wave_id,
            next_state,
            body.reason_code,
            text,
            email,
        )
        if row is None:
            raise HTTPException(409, "member not provisional / already decided")
        await conn.execute(
            "UPDATE specialist_wbr.cohort_wave SET state_code = 2120 WHERE wave_id = $1 AND state_code = 2110", wave_id
        )
    return {
        "member": _rec(row),
        "state_code": next_state,
        "left_at": _iso(row["left_at"]),
        "not_selected_reason_code": body.reason_code,
        "label": "not selected — exited" if next_state == 2240 else "not selected — natural comparator",
    }


# ---- roster upload (C7) ----------------------------------------------------


def _parse_roster(filename: str, data: bytes) -> tuple[list[str], list[list[str]]]:
    name = (filename or "").lower()
    if name.endswith(".xlsx") or name.endswith(".xlsm"):
        try:
            import openpyxl  # type: ignore
        except ImportError as exc:  # pragma: no cover
            raise HTTPException(422, "xlsx upload needs openpyxl on the server; upload CSV") from exc
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.active
        rows = [["" if c is None else str(c).strip() for c in r] for r in ws.iter_rows(values_only=True)]
    else:
        text = data.decode("utf-8-sig", errors="replace")
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text))]
    rows = [r for r in rows if any(c for c in r)]
    if not rows:
        raise HTTPException(422, "file has no header row")
    header = rows[0]
    if not any(header):
        raise HTTPException(422, "file has no header row")
    return header, rows[1:]


@router.post(
    "/v1/waves/{wave_id}/roster/resolve",
    summary="Parse + resolve a roster against specialist_360.identity; writes nothing (C7 step 1)",
    dependencies=[Depends(require_wave_writer)],
)
async def roster_resolve(
    wave_id: int,
    file: UploadFile = File(...),
    mapping: str = Form(
        ...,
        description='JSON: {"emp_id": "<file col>", "specialist_id": "<file col>", "name": "<file col>", "hub": "<file col>"}',
    ),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    await _load_wave(conn, wave_id)
    try:
        mp = json.loads(mapping)
    except ValueError as exc:
        raise HTTPException(422, "mapping must be JSON") from exc
    if not isinstance(mp, dict):
        raise HTTPException(422, "mapping must be a JSON object")
    if any(k not in ("emp_id", "specialist_id", "name", "hub") or not isinstance(v, str) for k, v in mp.items()):
        raise HTTPException(422, "mapping accepts emp_id, specialist_id, name and hub column names")
    header, rows = _parse_roster(file.filename or "", await file.read())
    if not mp:  # First upload discovers columns before the operator maps identities.
        return {
            "header": header,
            "row_count": len(rows),
            "matched": [],
            "unmatched": [],
            "already_member": [],
            "error": None,
        }
    missing = [f"{k} → {v!r}" for k, v in mp.items() if v and v not in header]
    if missing:
        raise HTTPException(
            422, {"detail": "mapping names a column absent from the header", "missing": missing, "header": header}
        )
    if any(v and header.count(v) > 1 for v in mp.values()):
        raise HTTPException(422, "Mapped column names must be unique in the file header")
    idx = {k: header.index(v) for k, v in mp.items() if v}
    if not any(k in idx for k in ("emp_id", "specialist_id", "name")):
        raise HTTPException(422, {"detail": "mapping needs emp_id, specialist_id or name", "header": header})

    def col(r: list[str], k: str) -> str:
        i = idx.get(k)
        return r[i].strip() if i is not None and i < len(r) else ""

    existing = {
        int(r["specialist_id"])
        for r in await conn.fetch("SELECT specialist_id FROM specialist_wbr.cohort_member WHERE wave_id = $1", wave_id)
    }
    matched: list[dict[str, Any]] = []
    unmatched: list[dict[str, Any]] = []
    already: list[dict[str, Any]] = []
    for n, r in enumerate(rows, start=2):
        emp_id, specialist_id, name, hub = col(r, "emp_id"), col(r, "specialist_id"), col(r, "name"), col(r, "hub")
        raw = {
            "row_no": n,
            "emp_id": emp_id or None,
            "source_specialist_id": specialist_id or None,
            "name": name or None,
            "hub": hub or None,
        }
        hit: dict[str, Any] | None = None
        cause = None
        if specialist_id:
            if not re.fullmatch(r"[1-9][0-9]{0,15}", specialist_id) or int(specialist_id) > 9007199254740991:
                cause = "FieldSpecialist ID must be a positive whole number"
            else:
                hits = await conn.fetch(
                    "SELECT i.specialist_id, i.emp_id, i.name_canonical AS name, i.status, m.hub_name "
                    "FROM specialist_360.identity i JOIN specialist.master m ON m.specialist_id = i.specialist_id "
                    "WHERE i.specialist_id = $1 AND i.is_deleted = FALSE",
                    int(specialist_id),
                )
                if len(hits) == 1:
                    if emp_id and (hits[0]["emp_id"] or "").upper() != emp_id.upper():
                        cause = "employee ID and FieldSpecialist ID identify different records"
                    else:
                        hit = {**dict(hits[0]), "matched_on": "FieldSpecialist ID"}
                else:
                    cause = "no available FieldSpecialist with that FieldSpecialist ID"
        elif emp_id:
            hits = await conn.fetch(
                "SELECT i.specialist_id, i.emp_id, i.name_canonical AS name, i.status, m.hub_name FROM specialist_360.identity i "
                "LEFT JOIN specialist.master m ON m.specialist_id = i.specialist_id WHERE upper(i.emp_id) = upper($1) AND i.is_deleted = FALSE",
                emp_id,
            )
            if len(hits) == 1:
                hit = {**dict(hits[0]), "matched_on": "emp id"}
            elif len(hits) > 1:
                cause = "emp id matches more than one FieldSpecialist"
            else:
                cause = "no FieldSpecialist with that emp id"
        if not specialist_id and not emp_id and name:
            hits = await conn.fetch(
                "SELECT i.specialist_id, i.emp_id, i.name_canonical AS name, i.status, m.hub_name FROM specialist_360.identity i "
                "LEFT JOIN specialist.master m ON m.specialist_id = i.specialist_id "
                "WHERE i.is_deleted = FALSE AND (lower(i.name_canonical) = lower($1) OR $1 = ANY(i.name_variants))",
                name,
            )
            if hub:
                known_hub = await conn.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM specialist.master WHERE lower(hub_name) = lower($1))", hub
                )
                if not known_hub:
                    cause = "hub is not a known hub or ServiceHub"
                    hits = []
                else:
                    hits = [h for h in hits if (h["hub_name"] or "").lower() == hub.lower()]
            if len(hits) == 1:
                hit = {**dict(hits[0]), "matched_on": "name and hub" if hub else "name"}
            elif len(hits) > 1:
                cause = (
                    "name matches two FieldSpecialist at that hub" if hub else "name matches more than one FieldSpecialist — add a hub"
                )
            elif cause is None:
                cause = "no FieldSpecialist with that name" + (" at that hub" if hub else "")
        if hit is not None and hit["status"] != "active":
            hit, cause = None, "FieldSpecialist is not active"
        if hit is None:
            unmatched.append({**raw, "cause": cause or "no FieldSpecialist matched"})
        elif int(hit["specialist_id"]) in existing:
            already.append({**raw, "specialist_id": int(hit["specialist_id"])})
        else:
            matched.append(
                {
                    **raw,
                    "specialist_id": int(hit["specialist_id"]),
                    "resolved_emp_id": hit["emp_id"],
                    "resolved_name": hit["name"],
                    "resolved_hub": hit["hub_name"],
                    "matched_on": hit["matched_on"],
                }
            )
            existing.add(int(hit["specialist_id"]))
    error = f"{len(unmatched)} rows did not match an FieldSpecialist — fix or drop" if unmatched else None
    return {
        "header": header,
        "row_count": len(rows),
        "matched": matched,
        "unmatched": unmatched,
        "already_member": already,
        "error": error,
    }


class RosterAppendBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    specialist_ids: list[SpecialistId]
    nomination_source: Literal["uploaded", "screen_nominated", "promoted_from_prior_wave"] = "uploaded"


@router.post(
    "/v1/waves/{wave_id}/roster/append",
    status_code=201,
    summary="Append resolved rows as provisional members (C7 step 2)",
    dependencies=[Depends(require_wave_writer)],
)
async def roster_append(
    wave_id: int, body: RosterAppendBody, ctx: AccessContext = Depends(get_ctx), conn: Any = Depends(get_db)
) -> dict[str, Any]:
    email = ctx_email(ctx)
    async with conn.transaction():
        await conn.fetchrow("SELECT wave_id FROM specialist_wbr.cohort_wave WHERE wave_id = $1 FOR UPDATE", wave_id)
        wave = await _load_wave(conn, wave_id)
        if int(wave["state_code"]) not in (2110, 2120):
            raise HTTPException(
                409, f"wave is {wave['state_label']} — members can only be added to a Draft or Open wave"
            )
        joined = datetime.combine(
            date.fromisoformat(wave["selection_window_start"][:10]), datetime.min.time(), tzinfo=timezone.utc
        )
        existing = {
            int(r["specialist_id"])
            for r in await conn.fetch("SELECT specialist_id FROM specialist_wbr.cohort_member WHERE wave_id = $1", wave_id)
        }
        await _validate_member_ids(conn, sorted(set(body.specialist_ids) - existing))
        appended: list[int] = []
        already: list[int] = []
        for eid in sorted(set(body.specialist_ids)):
            if eid in existing:
                already.append(eid)
                continue
            await conn.execute(
                """
                INSERT INTO specialist_wbr.cohort_member
                    (wave_id, cohort_id, specialist_id, joined_at, nomination_source, added_by, state_code)
                VALUES ($1, $2, $3, $4::timestamptz, $5, $6, 2210)
                """,
                wave_id,
                wave["cohort_id"],
                eid,
                joined,
                body.nomination_source,
                email,
            )
            appended.append(eid)
        await conn.execute(
            "UPDATE specialist_wbr.cohort_wave SET member_count = (SELECT COUNT(*) FROM specialist_wbr.cohort_member WHERE wave_id = $1) WHERE wave_id = $1",
            wave_id,
        )
    return {"appended": len(appended), "specialist_ids": appended, "already_member": already}


# ---- close (C8a) -----------------------------------------------------------


class CloseResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    specialist_id: int
    attended: bool = True
    result: Literal["pass", "fail", "done"]  # R61 — the trainer's explicit call; never derived from score
    score: Optional[int] = None
    remark: Optional[str] = None


class CloseSession(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trainer_specialist_id: int
    place_id: int
    results: list[CloseResult]


class CloseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trained_on: date | None = None
    # Accepted for old clients; saved attendance remains the sole result source.
    session: Optional[CloseSession] = None


@router.post(
    "/v1/waves/{wave_id}/close",
    summary="Close a wave (C8a, NOM-4 → ITV-2)",
    dependencies=[Depends(require_wave_writer)],
)
async def close_wave(
    wave_id: int, body: CloseBody, ctx: AccessContext = Depends(get_ctx), conn: Any = Depends(get_db)
) -> dict[str, Any]:
    email = ctx_email(ctx)
    trained_on = body.trained_on
    async with conn.transaction():
        wave = await conn.fetchrow("SELECT * FROM specialist_wbr.cohort_wave WHERE wave_id = $1 FOR UPDATE", wave_id)
        if wave is None:
            raise HTTPException(404, "wave not found")
        if int(wave["state_code"]) in (2150, 2160):
            raise HTTPException(409, "wave already closed/superseded")
        pending = int(
            await conn.fetchval(
                "SELECT COUNT(*) FROM specialist_wbr.cohort_member WHERE wave_id = $1 AND state_code = 2210", wave_id
            )
            or 0
        )
        if pending:
            raise HTTPException(409, f"{pending} candidates still provisional — confirm or not-select first")
        confirmed_ids = [
            int(r["specialist_id"])
            for r in await conn.fetch(
                "SELECT specialist_id FROM specialist_wbr.cohort_member WHERE wave_id = $1 AND state_code = 2220", wave_id
            )
        ]
        if wave["delivery_mode"] == "in_person":
            if not confirmed_ids:
                raise HTTPException(409, "wave has no confirmed members")
            # W1/R65: V2-LOG writes attendance and interventions once. Closing
            # verifies those saved facts, including an explicit absence.
            saved = await conn.fetch(
                """
                SELECT DISTINCT ON (a.specialist_id) a.specialist_id,
                       (s.occurred_at AT TIME ZONE 'Asia/Kolkata')::date AS trained_on
                  FROM training_offline.session s
                  JOIN training_offline.attendance a ON a.session_id = s.session_id
                 WHERE s.wave_id = $1 AND a.specialist_id = ANY($2::bigint[])
                   AND s.course_name = $3
                   AND s.state_code IN (4120, 4150) AND s.superseded_by_id IS NULL
                   AND a.state_code IN (4220, 4230, 4250) AND a.superseded_by_id IS NULL
                 ORDER BY a.specialist_id, s.occurred_at DESC, a.attendance_id DESC
                """,
                wave_id,
                confirmed_ids,
                wave["course_name"],
            )
            recorded = {int(r["specialist_id"]) for r in saved}
            unrecorded = [eid for eid in confirmed_ids if eid not in recorded]
            if unrecorded:
                raise HTTPException(
                    409,
                    detail={
                        "detail": (
                            "no session recorded for these confirmed members — save the session "
                            f"on the training log first ({V2_LOG_SESSION_DEP}), then close"
                        ),
                        "unrecorded_specialist_ids": unrecorded,
                    },
                )
            trained_on = max(r["trained_on"] for r in saved)
            if body.trained_on is not None and body.trained_on != trained_on:
                raise HTTPException(422, "training date does not match saved sessions")
        else:
            if body.session is not None:
                raise HTTPException(422, "session must be absent for online close")
            if trained_on is None:
                raise HTTPException(422, "training date required for online close")
        await conn.execute(
            "UPDATE specialist_wbr.cohort_wave SET state_code = 2150, closed_at = now(), closed_by = $3, trained_on = $2 WHERE wave_id = $1",
            wave_id,
            trained_on,
            email,
        )
        archived = int(
            await conn.fetchval(
                "WITH u AS (UPDATE specialist_wbr.cohort_member SET state_code = 2250 WHERE wave_id = $1 AND state_code = 2220 RETURNING 1) "
                "SELECT COUNT(*) FROM u",
                wave_id,
            )
            or 0
        )
        await conn.execute("UPDATE specialist_wbr.cohort SET state_code = 2020 WHERE cohort_id = $1", wave["cohort_id"])
        closed_at = await conn.fetchval("SELECT closed_at FROM specialist_wbr.cohort_wave WHERE wave_id = $1", wave_id)
    return {
        "wave": {
            "wave_id": wave_id,
            "state_code": 2150,
            "closed_at": _iso(closed_at),
            "trained_on": trained_on.isoformat(),
            "closed_by": email,
        },
        "members_archived": archived,
        "emitted": None,  # online: completions arrive via ITV-3 (mple_module_sync)
    }


__all__ = ["router"]
