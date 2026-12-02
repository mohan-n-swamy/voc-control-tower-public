"""V2-FLEET — fleet and certification reads (spec 217, pack/V2-FLEET, W9).

Eight GET routes under /v1/fleet (lld.md §4 route table, pack lld §1):

  /active · /joiners · /coverage · /coverage/rows · /joiner-list · /age-cohort
  /export.csv (ungated block twins) · /joiner-list/export.csv (gated, access-logged)

Rules this module encodes as code, not as comments elsewhere:

  R41  active = drew >=1 completed order (task_status=3) in the window, read from
       specialist_wbr.enriched_order_fact. Rostered-idle is roster.daily ANTI JOIN draws,
       its own number, never folded in. Scheduler IS_ACTIVE / Darwinbox status never
       appear here. If the fact table is absent the read 503s — never a roster number.
  R42  test entities are excluded once at the fact table; the live counts come from
       build_run.reconciliation_result->'test_excluded'. No name pattern in this file.
  R5   window floor 2026-01-01 on every period (422 below it).
  R52  two certification streams, MPLE and offline, never summed or averaged.
  R60  validity derived live (certification_due_v: completed + validity_months).
  R61  offline pass is attendance.result = 'pass' — the trainer's call, no score cut.
  Read policy 2026-09-08: every signed-in tier can read nationwide. Valid scope
       filters (national | city | hubs) select fact rows without geographic grants.
  R11/R50  the joiner-list export is deny-by-default until G-5/G-15 is decided; a denied
       call inserts nothing and streams nothing. An allowed call logs BEFORE the first byte.

Column facts this module relies on (read the DDL, do not restate it):
  201: order_fact.e_date is the ONLY window column; channel ∈ 'At-Home'|'ServiceHub'|'e-Clinic'|NULL.
  212: is_paediatric (patient_age_min < 12) · is_geriatric (patient_age_max >= 60).
  054: roster.daily(calendar_date, specialist_id, is_off, hub_id, city_code).
  188/208: people.employee(specialist_id, emp_id, date_of_joining) — column-scoped; joiners_v is
       not granted and not read.
  200: latest_course_wave(employee_code, training_name, ladder_level, completed_at).
  203: certification_due_v(specialist_id, course_name, stream, due_state, last_completed_at).
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, AsyncIterator, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.ctx import get_ctx
from src.services.specialist_360_api.deps import get_db
from src.shared.auth_gate import AccessContext, require_tier

router = APIRouter(
    prefix="/v1/fleet",
    tags=["fleet"],
    dependencies=[
        Depends(verify_internal_key),
        Depends(get_ctx),
        Depends(require_tier("org_viewer")),
    ],
)

SERVICE_NAME = "specialist-360-api"
PERIOD_FLOOR = date(2026, 1, 1)
DENOMINATOR_DEFINITION = "drew >=1 completed order (task_status=3) in the window"
NOT_WIRED_NOTE = "not wired: cohort tables, latest-wave join and training_offline not built"
FACT_ABSENT_DETAIL = "fact table not built — specialist_wbr.order_fact absent; run the MEA-1 build"
JOINER_RULE_NOTE = "first completed draw in full history, not an HR date of joining"
JOINER_SOURCE_NOTE = (
    "HR DOJ from people.employee.date_of_joining; joiner cohort by first completed draw. Never people.joiners_v."
)
ROSTER_NOTE = (
    "roster.daily rows in the window, not off-duty, minus FieldSpecialist with a completed draw; "
    "test hubs excluded by specialist.hubs.is_test_hub — the fact table's name-pattern rule "
    "cannot apply to rows that never enter it"
)

# The joiner-list export allow-list. EMPTY on purpose until G-5/G-15 (Mohan's ship decision):
# every resolved tier is denied and the 403 body is the prompt's State-2 sentence verbatim.
# When decided, the tier to admit is the G-9 'training_team' rung (rank 18) and above —
# never a "temporary" stand-in such as rbac_admin (the phone-book defect class).
_JOINER_EXPORT_ALLOWED: frozenset[str] = frozenset()
STATE2_DENIAL = (
    "Your role cannot export the joiner list; it is available to training leads and above. Ask the RBAC admin."
)

CHANNEL_SQL = (
    "CASE f.channel WHEN 'At-Home' THEN 'at_home' WHEN 'ServiceHub' THEN 'occ' "
    "WHEN 'e-Clinic' THEN 'e_clinic' ELSE 'not_yet_split' END"
)
# One winning mode per FieldSpecialist per period (METRIC-REGISTRY:481-488, locked): most draws,
# ties ServiceHub > e-Clinic > At-Home, anything unmapped last.
MODE_ORDER_SQL = "CASE ch WHEN 'occ' THEN 1 WHEN 'e_clinic' THEN 2 WHEN 'at_home' THEN 3 ELSE 4 END"
CHANNEL_ROWS = ("at_home", "occ", "e_clinic", "not_yet_split")

COVERAGE_LINES: tuple[tuple[str, str, Optional[str]], ...] = (
    ("post_induction_refresher", "calendar_month", None),
    ("paediatric", "iso_week", "paediatric"),
    ("difficult_vein", "iso_week", "difficult_vein"),
    ("geriatric", "iso_week", "geriatric"),
    ("refresher", "iso_week", "post_induction_refresher"),
)
COLLECTION_MODES: tuple[Optional[str], ...] = (None, "at_home", "occ")
COHORT_ACTIVE_MEMBER_STATES = (2210, 2220)

ExportWhat = Literal["active", "joiners", "coverage", "age_cohort"]


# --------------------------------------------------------------------------- #
# Period + scope                                                                #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Period:
    type: str  # 'iso_week' | 'calendar_month'
    label: str
    start: date
    end: date  # exclusive

    def payload(self, as_of: Optional[datetime]) -> dict[str, Any]:
        return {
            "type": self.type,
            "label": self.label,
            "window_start": self.start.isoformat(),
            "window_end": (self.end - timedelta(days=1)).isoformat(),
            "provisional": is_provisional(self, as_of),
        }


_WEEK_RE = re.compile(r"^(\d{4})-W(\d{2})$")
_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")


def parse_period(raw: str) -> Period:
    """'2026-W34' -> ISO week Mon..Sun · '2026-08' -> calendar month. 422 otherwise or below R5."""
    m = _WEEK_RE.match(raw or "")
    if m:
        year, week = int(m.group(1)), int(m.group(2))
        try:
            start = date.fromisocalendar(year, week, 1)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"period: {raw!r} is not an ISO week") from exc
        period = Period("iso_week", f"Week {week}", start, start + timedelta(days=7))
    else:
        m = _MONTH_RE.match(raw or "")
        if not m:
            raise HTTPException(
                status_code=422, detail="period must be YYYY-Www (ISO week) or YYYY-MM (calendar month)"
            )
        year, month = int(m.group(1)), int(m.group(2))
        if not 1 <= month <= 12:
            raise HTTPException(status_code=422, detail=f"period: {raw!r} month out of range")
        start = date(year, month, 1)
        end = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
        period = Period("calendar_month", start.strftime("%B %Y"), start, end)
    if period.start < PERIOD_FLOOR:
        raise HTTPException(status_code=422, detail=f"period: since {period.start} is before the 2026-01-01 floor (R5)")
    return period


def shift_period(p: Period, steps: int) -> Period:
    """The period `steps` before (negative) or after this one, same grain."""
    if p.type == "iso_week":
        start = p.start + timedelta(days=7 * steps)
        year, week, _ = start.isocalendar()
        return Period("iso_week", f"Week {week}", start, start + timedelta(days=7))
    month_index = p.start.year * 12 + (p.start.month - 1) + steps
    year, month = divmod(month_index, 12)
    start = date(year, month + 1, 1)
    end = date(year + 1, 1, 1) if month == 11 else date(year, month + 2, 1)
    return Period("calendar_month", start.strftime("%B %Y"), start, end)


def period_key(p: Period) -> str:
    if p.type == "iso_week":
        year, week, _ = p.start.isocalendar()
        return f"{year}-W{week:02d}"
    return p.start.strftime("%Y-%m")


def is_provisional(p: Period, as_of: Optional[datetime]) -> bool:
    """lld §3: provisional when the period end is within 7 days of as_of (or as_of is unknown)."""
    if as_of is None:
        return True
    last_day = p.end - timedelta(days=1)
    return (as_of.date() - last_day) < timedelta(days=7)


@dataclass(frozen=True)
class Scope:
    kind: str  # national | city | hubs
    city_code: Optional[str] = None
    hub_ids: tuple[int, ...] = ()

    def label(self) -> str:
        if self.kind == "city":
            return f"City: {self.city_code}"
        if self.kind == "hubs":
            return f"Hubs ({len(self.hub_ids)})"
        return "National"

    def payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind}
        if self.kind == "city":
            out["city_code"] = self.city_code
        if self.kind == "hubs":
            out["hub_ids"] = list(self.hub_ids)
        return out


async def resolve_scope(conn: Any, ctx: AccessContext, scope: str, scope_value: Optional[str]) -> Scope:
    """Turn optional read filters into SQL-ready values; no geographic grant required.

    hubs scope = the hubs whose HMO is the caller (hub_org.hub.hmo_specialist_id, the working
    path per .qa/g10-hmo-scope-probe.md), resolved through people.employee.company_email.
    """
    if scope == "national":
        return Scope("national")
    if scope == "city":
        if not scope_value:
            raise HTTPException(status_code=422, detail="scope=city requires scope_value=<city_code>")
        return Scope("city", city_code=scope_value.upper())
    if scope != "hubs":
        raise HTTPException(status_code=422, detail="scope must be national, city or hubs")
    if scope_value:
        try:
            hub_id = int(scope_value)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="scope=hubs requires a positive hub id") from exc
        if hub_id <= 0:
            raise HTTPException(status_code=422, detail="scope=hubs requires a positive hub id")
        return Scope("hubs", hub_ids=(hub_id,))
    rows = await conn.fetch(
        """
        SELECT h.hub_id
          FROM hub_org.hub h
          JOIN people.employee pe ON pe.specialist_id = h.hmo_specialist_id
         WHERE pe.company_email = lower($1) AND h.is_active
        """,
        ctx.email,
    )
    hub_ids = tuple(int(r["hub_id"]) for r in rows)
    return Scope("hubs", hub_ids=hub_ids)


class ParamBag:
    """Positional asyncpg parameters, appended in order; returns the '$n' placeholder."""

    def __init__(self) -> None:
        self.values: list[Any] = []

    def add(self, value: Any) -> str:
        self.values.append(value)
        return f"${len(self.values)}"


def scope_predicate(scope: Scope, params: ParamBag, city_col: str, hub_col: str) -> str:
    if scope.kind == "city":
        return f" AND {city_col} = {params.add(scope.city_code)}"
    if scope.kind == "hubs":
        return f" AND {hub_col} = ANY({params.add(list(scope.hub_ids))}::bigint[])"
    return ""


# --------------------------------------------------------------------------- #
# Envelope helpers                                                             #
# --------------------------------------------------------------------------- #


def _is_undefined_table(exc: BaseException) -> bool:
    """asyncpg raises UndefinedTableError (sqlstate 42P01) when order_fact does not exist."""
    return getattr(exc, "sqlstate", None) == "42P01" or exc.__class__.__name__ == "UndefinedTableError"


async def fact_or_503(coro):
    try:
        return await coro
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — only the absent-fact case is translated
        if _is_undefined_table(exc):
            raise HTTPException(status_code=503, detail=FACT_ABSENT_DETAIL) from exc
        raise


async def load_as_of(conn: Any) -> tuple[Optional[datetime], dict[str, Optional[int]]]:
    """Latest succeeded build_run -> (ended_at, test_excluded). Missing -> (None, nulls); never zeros."""
    try:
        row = await conn.fetchrow(
            """
            SELECT ended_at, reconciliation_result
              FROM specialist_wbr.build_run
             WHERE status = 'succeeded'
             ORDER BY ended_at DESC
             LIMIT 1
            """
        )
    except Exception as exc:  # noqa: BLE001
        if _is_undefined_table(exc):
            return None, {"specialist": None, "hubs": None}
        raise
    if row is None:
        return None, {"specialist": None, "hubs": None}
    recon = row["reconciliation_result"]
    if isinstance(recon, str):
        import json

        try:
            recon = json.loads(recon)
        except ValueError:
            recon = {}
    excluded = (recon or {}).get("test_excluded") or {}
    return row["ended_at"], {
        "specialist": int(excluded["specialist"]) if excluded.get("specialist") is not None else None,
        "hubs": int(excluded["hubs"]) if excluded.get("hubs") is not None else None,
    }


def envelope(period: Period, scope: Scope, as_of: Optional[datetime], test_excluded: dict[str, Any]) -> dict[str, Any]:
    return {
        "as_of": as_of.isoformat() if as_of else None,
        "provisional": is_provisional(period, as_of),
        "scope": scope.payload(),
        "scope_label": scope.label(),
        "period": period.payload(as_of),
        "test_excluded": test_excluded,
    }


# --------------------------------------------------------------------------- #
# C4a active fleet                                                              #
# --------------------------------------------------------------------------- #


def _active_modes_sql(scope: Scope, params: ParamBag, start: date, end: date) -> str:
    """Scope before ranking; both paths share the winning-mode population.

    Identity and placement come together from its latest scoped draw (request_id breaks
    same-day ties), not the current registry. COUNT-only callers can prune these arrays.
    """
    p_start, p_end = params.add(start), params.add(end)
    return f"""
        per_mode AS (
          SELECT f.specialist_id, {CHANNEL_SQL} AS ch, COUNT(*) AS n,
                 (ARRAY_AGG(f.emp_id ORDER BY f.e_date DESC, f.request_id DESC))[1] AS emp_id,
                 (ARRAY_AGG(f.name ORDER BY f.e_date DESC, f.request_id DESC))[1] AS name,
                 (ARRAY_AGG(f.hub_name ORDER BY f.e_date DESC, f.request_id DESC))[1] AS hub,
                 (ARRAY_AGG(f.city ORDER BY f.e_date DESC, f.request_id DESC))[1] AS city
            FROM specialist_wbr.enriched_order_fact f
           WHERE f.task_status = 3 AND f.e_date >= {p_start} AND f.e_date < {p_end}
                 {scope_predicate(scope, params, "f.city", "f.hub_id")}
           GROUP BY f.specialist_id, {CHANNEL_SQL}
        ), ranked AS (
          SELECT specialist_id, ch, emp_id, name, hub, city,
                 ROW_NUMBER() OVER (PARTITION BY specialist_id ORDER BY n DESC, {MODE_ORDER_SQL}) AS rn
            FROM per_mode
        )
    """


async def _mode_counts(conn: Any, scope: Scope, start: date, end: date) -> dict[str, int]:
    params = ParamBag()
    sql = f"""
        WITH {_active_modes_sql(scope, params, start, end)}
        SELECT ch, COUNT(*) AS active_n FROM ranked WHERE rn = 1 GROUP BY ch
    """
    rows = await conn.fetch(sql, *params.values)
    return {r["ch"]: int(r["active_n"]) for r in rows}


async def build_active_rows(conn: Any, scope: Scope, period: Period, channel: Optional[str]) -> dict[str, Any]:
    as_of, test_excluded = await load_as_of(conn)
    available = channel != "e_clinic" or await _e_clinic_wired(conn)
    params = ParamBag()
    cte = _active_modes_sql(scope, params, period.start, period.end)
    channel_filter = f" AND ch = {params.add(channel)}" if channel and available else ""
    if not available:
        channel_filter = " AND FALSE"
    rows = await conn.fetch(
        f"""
        WITH {cte}
        SELECT specialist_id, emp_id, name, hub, city, ch AS channel
          FROM ranked WHERE rn = 1 {channel_filter}
         ORDER BY city, hub, name, specialist_id
        """,
        *params.values,
    )
    out = [dict(r) for r in rows]
    return {
        **envelope(period, scope, as_of, test_excluded),
        "available": available,
        "channel": channel,
        "n": len(out),
        "rows": out,
    }


async def _distinct_active(conn: Any, scope: Scope, start: date, end: date) -> int:
    params = ParamBag()
    p_start, p_end = params.add(start), params.add(end)
    sql = f"""
        SELECT COUNT(DISTINCT f.specialist_id) AS n
          FROM specialist_wbr.enriched_order_fact f
         WHERE f.task_status = 3 AND f.e_date >= {p_start} AND f.e_date < {p_end}
               {scope_predicate(scope, params, "f.city", "f.hub_id")}
    """
    return int(await conn.fetchval(sql, *params.values) or 0)


async def _e_clinic_wired(conn: Any) -> bool:
    """GAP-5/MEA-7: e-Clinic is a split channel only once the fact carries it."""
    row = await conn.fetchrow(
        "SELECT 1 AS x FROM specialist_wbr.enriched_order_fact f WHERE f.channel = 'e-Clinic' LIMIT 1"
    )
    return row is not None


def channel_rows(counts: dict[str, int], e_clinic_wired: bool, value_key: str) -> list[dict[str, Any]]:
    rows = []
    for ch in CHANNEL_ROWS:
        if ch == "e_clinic" and not e_clinic_wired:
            rows.append({"channel": ch, value_key: None, "split_state": "channel_not_yet_split"})
        else:
            rows.append({"channel": ch, value_key: counts.get(ch, 0), "split_state": None})
    return rows


async def _rostered_idle(conn: Any, scope: Scope, start: date, end: date) -> int:
    params = ParamBag()
    p_start, p_end = params.add(start), params.add(end)
    sql = f"""
        SELECT COUNT(DISTINCT r.specialist_id) AS n
          FROM roster.daily r
          LEFT JOIN specialist.hubs eh ON eh.hub_id = r.hub_id
         WHERE r.calendar_date >= {p_start} AND r.calendar_date < {p_end}
           AND NOT r.is_off
           AND NOT COALESCE(eh.is_test_hub, FALSE)
           {scope_predicate(scope, params, "r.city_code", "r.hub_id")}
           AND NOT EXISTS (
                 SELECT 1 FROM specialist_wbr.enriched_order_fact f
                  WHERE f.specialist_id = r.specialist_id AND f.task_status = 3
                    AND f.e_date >= {p_start} AND f.e_date < {p_end})
    """
    return int(await conn.fetchval(sql, *params.values) or 0)


async def _active_series(conn: Any, scope: Scope, period: Period, e_clinic_wired: bool) -> list[dict[str, Any]]:
    out = []
    for step in range(-7, 1):
        p = shift_period(period, step)
        if p.start < PERIOD_FLOOR:
            continue
        counts = await _mode_counts(conn, scope, p.start, p.end)
        out.append(
            {
                "period_label": p.label,
                "period": period_key(p),
                "at_home_n": counts.get("at_home", 0),
                "occ_n": counts.get("occ", 0),
                "e_clinic_n": counts.get("e_clinic", 0) if e_clinic_wired else None,
                "not_yet_split_n": counts.get("not_yet_split", 0),
                "total_n": sum(counts.values()),
            }
        )
    return out


async def build_active(conn: Any, scope: Scope, period: Period) -> dict[str, Any]:
    as_of, test_excluded = await load_as_of(conn)
    counts = await _mode_counts(conn, scope, period.start, period.end)
    e_clinic_wired = await _e_clinic_wired(conn)
    rows = channel_rows(counts, e_clinic_wired, "active_n")
    total = sum(counts.values())
    # Partition invariant (C4a §2): one mode per FieldSpecialist => channel rows sum to the distinct-FieldSpecialist
    # count over the same rows. A mismatch is a 500, never a silently wrong total.
    distinct = await _distinct_active(conn, scope, period.start, period.end)
    if distinct != total:
        raise HTTPException(
            status_code=500, detail=f"partition invariant broken: channels sum {total}, distinct FieldSpecialist {distinct}"
        )
    return {
        **envelope(period, scope, as_of, test_excluded),
        "rows": rows,
        "total_active_n": total,
        "rostered_idle_n": await _rostered_idle(conn, scope, period.start, period.end),
        "rostered_idle_note": ROSTER_NOTE,
        "series": await _active_series(conn, scope, period, e_clinic_wired),
        "denominator_definition": DENOMINATOR_DEFINITION,
    }


# --------------------------------------------------------------------------- #
# C4b joiners · C5a joiner list                                                 #
# --------------------------------------------------------------------------- #


def _joiner_cohort_sql(scope: Scope, params: ParamBag, start: date, end: date) -> str:
    """CTEs: first_draw (full scorecard history) -> cohort (first draw in window) -> mode per joiner.

    First draw is MIN over specialist.scorecard (task_status=3, not deleted) — the FULL history,
    not the fact table's 2026-01-01 floor — so a returning FieldSpecialist is never a joiner. The
    cohort is then intersected with the fact table's rows in the window, which is where
    test entities were excluded (R42) and where scope applies.
    """
    p_start, p_end = params.add(start), params.add(end)
    return f"""
        first_draw AS (
          SELECT s.specialist_id,
                 MIN((s.created_at_sf AT TIME ZONE 'Asia/Kolkata')::date) AS first_on
            FROM specialist.scorecard s
           WHERE s.task_status = 3 AND s.deleted_at_sf IS NULL
           GROUP BY s.specialist_id
        ), cohort AS (
          SELECT specialist_id, first_on FROM first_draw
           WHERE first_on >= {p_start} AND first_on < {p_end}
        ), first_period_draws AS (
          SELECT f.specialist_id, {CHANNEL_SQL} AS ch, COUNT(*) AS n,
                 MAX(f.emp_id) AS emp_id, MAX(f.name) AS name, MAX(f.hub_name) AS hub, MAX(f.city) AS city
            FROM specialist_wbr.enriched_order_fact f
            JOIN cohort c ON c.specialist_id = f.specialist_id
           WHERE f.task_status = 3 AND f.e_date >= {p_start} AND f.e_date < {p_end}
                 {scope_predicate(scope, params, "f.city", "f.hub_id")}
           GROUP BY f.specialist_id, {CHANNEL_SQL}
        ), joiner_mode AS (
          SELECT d.specialist_id, d.ch AS channel, d.emp_id, d.name, d.hub, d.city, c.first_on,
                 ROW_NUMBER() OVER (PARTITION BY d.specialist_id ORDER BY d.n DESC, {MODE_ORDER_SQL}) AS rn
            FROM first_period_draws d JOIN cohort c ON c.specialist_id = d.specialist_id
        ), joiners AS (
          SELECT specialist_id, channel, emp_id, name, hub, city, first_on FROM joiner_mode WHERE rn = 1
        )
    """


# Earliest certification strictly before the first draw, per joiner, either stream.
# MPLE: latest_course_wave (RF-16 rule) keyed on the emp code; offline: attendance.result='pass'.
_CERT_BEFORE_FIRST_DRAW_SQL = """
        , cert AS (
          SELECT j.specialist_id, c.stream, MIN(c.completed_on) AS certified_on
            FROM joiners j
            JOIN LATERAL (
              SELECT 'mple'::text AS stream, lcw.completed_at::date AS completed_on
                FROM specialist_wbr.latest_course_wave lcw
               WHERE lcw.employee_code = j.emp_id
                 AND lcw.ladder_level IN ('completed','expert_certified')
                 AND lcw.completed_at IS NOT NULL
              UNION ALL
              SELECT 'offline'::text, (sess.occurred_at AT TIME ZONE 'Asia/Kolkata')::date
                FROM training_offline.attendance a
                JOIN training_offline.session sess ON sess.session_id = a.session_id
               WHERE a.specialist_id = j.specialist_id AND a.attended AND a.result = 'pass'
                 AND a.superseded_by_id IS NULL AND sess.superseded_by_id IS NULL
            ) c ON c.completed_on < j.first_on
           GROUP BY j.specialist_id, c.stream
        ), cert_first AS (
          SELECT DISTINCT ON (specialist_id) specialist_id, stream, certified_on
            FROM cert ORDER BY specialist_id, certified_on, stream
        )
"""


async def _joiner_rows(conn: Any, scope: Scope, period: Period) -> list[dict[str, Any]]:
    params = ParamBag()
    sql = f"""
        WITH {_joiner_cohort_sql(scope, params, period.start, period.end)}
        {_CERT_BEFORE_FIRST_DRAW_SQL}
        SELECT j.specialist_id, j.channel, j.first_on, j.hub, j.city,
               COALESCE(pe.emp_id, j.emp_id) AS emp_id,
               COALESCE(j.name, m.name_canonical) AS name,
               pe.date_of_joining AS hr_doaj,
               cf.stream, cf.certified_on
          FROM joiners j
          LEFT JOIN people.employee pe ON pe.specialist_id = j.specialist_id
          LEFT JOIN specialist.master m ON m.specialist_id = j.specialist_id
          LEFT JOIN cert_first cf ON cf.specialist_id = j.specialist_id
         ORDER BY j.first_on, j.specialist_id
    """
    rows = await conn.fetch(sql, *params.values)
    out = []
    for r in rows:
        out.append(
            {
                "specialist_id": int(r["specialist_id"]),
                "emp_id": r["emp_id"],
                "name": r["name"],
                "hub": r["hub"],
                "city": r["city"],
                "channel": r["channel"],
                "hr_doaj": r["hr_doaj"].isoformat() if r["hr_doaj"] else None,
                "first_draw_on": r["first_on"].isoformat() if r["first_on"] else None,
                "certified": "yes" if r["certified_on"] else "no",
                "certified_on": r["certified_on"].isoformat() if r["certified_on"] else None,
                "stream": r["stream"],
            }
        )
    return out


async def build_joiners(conn: Any, scope: Scope, period: Period) -> dict[str, Any]:
    as_of, test_excluded = await load_as_of(conn)
    rows = await _joiner_rows(conn, scope, period)
    e_clinic_wired = await _e_clinic_wired(conn)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["channel"]] = counts.get(r["channel"], 0) + 1
    channel = channel_rows(counts, e_clinic_wired, "joiners_n")
    certified_n = sum(1 for r in rows if r["certified"] == "yes")
    return {
        **envelope(period, scope, as_of, test_excluded),
        "total_n": len(rows),
        "rows": channel,
        "certified_before_first_draw": {"n": certified_n, "of": len(rows)},
        "rule_note": JOINER_RULE_NOTE,
    }


async def build_joiner_list(conn: Any, scope: Scope, period: Period) -> dict[str, Any]:
    as_of, test_excluded = await load_as_of(conn)
    rows = await _joiner_rows(conn, scope, period)
    return {
        **envelope(period, scope, as_of, test_excluded),
        "rows": rows,
        "n": len(rows),
        "source_note": JOINER_SOURCE_NOTE,
    }


# --------------------------------------------------------------------------- #
# C4c coverage · C4d rows                                                       #
# --------------------------------------------------------------------------- #


def _coverage_where(
    line_code: str, collection_mode: Optional[str], scope: Scope, period: Period, params: ParamBag
) -> tuple[str, Optional[str]]:
    """ONE builder for the aggregate (C4c) and the row (C4d) paths, so they cannot drift.

    Returns (CTE block defining `den`, cohort_type or None). `den` = the line's population:
    drew >=1 completed order in the window (R41), at the scope, with their winning mode;
    for cohort-type lines intersected with the cohort's confirmed members.
    """
    cohort_type = next((c for code, _grain, c in COVERAGE_LINES if code == line_code), None)
    p_start, p_end = params.add(period.start), params.add(period.end)
    mode_filter = ""
    if collection_mode:
        mode_filter = f" AND ch = {params.add(collection_mode)}"
    cohort_join = ""
    if cohort_type:
        cohort_join = f"""
          JOIN (SELECT DISTINCT cm.specialist_id
                  FROM specialist_wbr.cohort_member cm
                  JOIN specialist_wbr.cohort c ON c.cohort_id = cm.cohort_id
                 WHERE c.cohort_type = {params.add(cohort_type)}
                   AND cm.left_at IS NULL
                   AND cm.state_code = ANY({params.add(list(COHORT_ACTIVE_MEMBER_STATES))}::int[])) mem
            ON mem.specialist_id = ranked.specialist_id"""
    cte = f"""
        per_mode AS (
          SELECT f.specialist_id, {CHANNEL_SQL} AS ch, COUNT(*) AS n,
                 MAX(f.emp_id) AS emp_id, MAX(f.name) AS name, MAX(f.hub_name) AS hub, MAX(f.city) AS city
            FROM specialist_wbr.enriched_order_fact f
           WHERE f.task_status = 3 AND f.e_date >= {p_start} AND f.e_date < {p_end}
                 {scope_predicate(scope, params, "f.city", "f.hub_id")}
           GROUP BY f.specialist_id, {CHANNEL_SQL}
        ), ranked AS (
          SELECT specialist_id, ch, emp_id, name, hub, city,
                 ROW_NUMBER() OVER (PARTITION BY specialist_id ORDER BY n DESC, {MODE_ORDER_SQL}) AS rn
            FROM per_mode
        ), den AS (
          SELECT ranked.specialist_id, ranked.ch AS channel, ranked.emp_id, ranked.name, ranked.hub, ranked.city
            FROM ranked {cohort_join}
           WHERE rn = 1 {mode_filter}
        )
    """
    return cte, cohort_type


# Stream status per person, from the R60 view: valid = certified with live validity.
_STREAM_CTE = """
        , stream_state AS (
          SELECT d.specialist_id,
                 BOOL_OR(v.stream = 'mple'      AND v.due_state = 'valid') AS mple_ok,
                 BOOL_OR(v.stream = 'in_person' AND v.due_state = 'valid') AS offline_ok,
                 MAX(v.last_completed_at) FILTER (WHERE v.stream = 'mple')      AS mple_completed_at,
                 MAX(v.last_completed_at) FILTER (WHERE v.stream = 'in_person') AS offline_completed_at,
                 MAX(v.expires_on) FILTER (WHERE v.stream = 'mple') AS mple_valid_until,
                 MAX(v.expires_on) FILTER (WHERE v.stream = 'in_person') AS offline_valid_until,
                 MAX(v.last_mple_level)   AS ladder_level,
                 MAX(v.last_offline_result) AS result
            FROM den d
            LEFT JOIN specialist_wbr.certification_due_v v ON v.specialist_id = d.specialist_id
           GROUP BY d.specialist_id
        )
"""


async def _due_view_populated(conn: Any) -> bool:
    row = await conn.fetchrow("SELECT 1 AS x FROM specialist_wbr.certification_due_v LIMIT 1")
    return row is not None


async def _coverage_line(
    conn: Any, line_code: str, collection_mode: Optional[str], scope: Scope, period: Period, view_populated: bool
) -> dict[str, Any]:
    params = ParamBag()
    cte, cohort_type = _coverage_where(line_code, collection_mode, scope, period, params)
    sql = f"""
        WITH {cte} {_STREAM_CTE}
        SELECT COUNT(*) AS den_n,
               COUNT(*) FILTER (WHERE COALESCE(mple_ok, FALSE)) AS mple_n,
               COUNT(*) FILTER (WHERE COALESCE(offline_ok, FALSE)) AS offline_n,
               COUNT(*) FILTER (WHERE COALESCE(mple_ok, FALSE) <> COALESCE(offline_ok, FALSE)) AS one_stream_n
          FROM stream_state
    """
    row = await conn.fetchrow(sql, *params.values)
    den_n = int(row["den_n"] or 0)
    grain = next(g for code, g, _c in COVERAGE_LINES if code == line_code)

    def pct(n: int) -> Optional[float]:
        return round(100.0 * n / den_n, 1) if den_n else None

    if view_populated:
        mple_n: Optional[int] = int(row["mple_n"] or 0)
        offline_n: Optional[int] = int(row["offline_n"] or 0)
        one_stream: Optional[int] = int(row["one_stream_n"] or 0)
        wire_note = None
    else:
        mple_n = offline_n = one_stream = None
        wire_note = (
            "certification_due_v returns 0 rows: TrainingAcademy.training_matrix designation codes do not "
            "match people.employee.designation_code (designation-vocabulary gap); both streams unwired"
        )
    return {
        "line_code": line_code,
        "grain": grain,
        "collection_mode": collection_mode,
        "cohort_type": cohort_type,
        "certified_mple_pct": pct(mple_n) if mple_n is not None else None,
        "certified_mple_num": mple_n,
        "certified_mple_den": den_n if mple_n is not None else None,
        "certified_offline_pct": pct(offline_n) if offline_n is not None else None,
        "certified_offline_num": offline_n,
        "certified_offline_den": den_n if offline_n is not None else None,
        "in_one_stream_only_n": one_stream,
        "drew_in_period_n": den_n,
        "rostered_idle_n": await _rostered_idle(conn, scope, period.start, period.end),
        "wire_note": wire_note,
    }


async def build_coverage(conn: Any, scope: Scope, period: Period) -> dict[str, Any]:
    as_of, test_excluded = await load_as_of(conn)
    view_populated = await _due_view_populated(conn)
    lines = []
    for line_code, _grain, cohort_type in COVERAGE_LINES:
        modes = (None,) if cohort_type is None else COLLECTION_MODES
        for mode in modes:
            lines.append(await _coverage_line(conn, line_code, mode, scope, period, view_populated))
    return {
        **envelope(period, scope, as_of, test_excluded),
        "lines": lines,
        "denominator_definition": DENOMINATOR_DEFINITION,
        "not_wired_note": NOT_WIRED_NOTE,
        "validity_note": "valid until = completed + validity months, derived live (R60); is_latest_wave is not used",
    }


async def build_coverage_rows(
    conn: Any,
    line: str,
    collection_mode: Optional[str],
    stream: str,
    side: str,
    scope: Scope,
    period: Period,
) -> dict[str, Any]:
    available = await _due_view_populated(conn)
    params = ParamBag()
    cte, _cohort_type = _coverage_where(line, collection_mode, scope, period, params)
    ok_col = "mple_ok" if stream == "mple" else "offline_ok"
    side_filter = f"WHERE COALESCE(s.{ok_col}, FALSE)" if side == "numerator" else ""
    if not available:
        side_filter = "WHERE FALSE"
    sql = f"""
        WITH {cte} {_STREAM_CTE}
        SELECT d.specialist_id, d.emp_id, d.name, d.hub, d.city, d.channel,
               s.ladder_level, s.result, s.mple_completed_at, s.offline_completed_at,
               s.mple_valid_until, s.offline_valid_until
          FROM den d JOIN stream_state s ON s.specialist_id = d.specialist_id
          {side_filter}
         ORDER BY d.city, d.hub, d.name
    """
    rows = await conn.fetch(sql, *params.values)
    out = []
    for r in rows:
        valid_until = r["mple_valid_until" if stream == "mple" else "offline_valid_until"]
        out.append(
            {
                "specialist_id": int(r["specialist_id"]),
                "emp_id": r["emp_id"],
                "name": r["name"],
                "hub": r["hub"],
                "city": r["city"],
                "channel": r["channel"],
                "stream": stream,
                "ladder_level": r["ladder_level"] if stream == "mple" else None,
                "result": r["result"] if stream == "offline" else None,
                "completed_at": (r["mple_completed_at"].isoformat() if r["mple_completed_at"] else None)
                if stream == "mple"
                else None,
                "attended_on": (r["offline_completed_at"].isoformat() if r["offline_completed_at"] else None)
                if stream == "offline"
                else None,
                "valid_until": valid_until.isoformat() if valid_until else None,
            }
        )
    return {
        "available": available,
        "rows": out,
        "side": side,
        "stream": stream,
        "n": len(out),
        "line": line,
        "collection_mode": collection_mode,
    }


# --------------------------------------------------------------------------- #
# C7a age-cohort split (tab S7)                                                 #
# --------------------------------------------------------------------------- #

AGE_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("paediatric", "f.is_paediatric"),
    ("adult", "f.patient_age_min >= 12 AND f.patient_age_max < 60"),
    ("geriatric", "f.is_geriatric"),
    ("not_recorded", "f.patient_age_min IS NULL"),
)


async def build_age_cohort(conn: Any, scope: Scope, period: Period) -> dict[str, Any]:
    as_of, test_excluded = await load_as_of(conn)
    params = ParamBag()
    p_start, p_end = params.add(period.start), params.add(period.end)
    scope_sql = scope_predicate(scope, params, "f.city", "f.hub_id")
    selects = ",\n".join(
        f"COUNT(DISTINCT f.specialist_id) FILTER (WHERE {pred}) AS {seg}_active, COUNT(*) FILTER (WHERE {pred}) AS {seg}_orders"
        for seg, pred in AGE_SEGMENTS
    )
    sql = f"""
        SELECT COUNT(DISTINCT f.specialist_id) AS total_active, {selects}
          FROM specialist_wbr.enriched_order_fact f
         WHERE f.task_status = 3 AND f.e_date >= {p_start} AND f.e_date < {p_end} {scope_sql}
    """
    row = await conn.fetchrow(sql, *params.values)
    total = int(row["total_active"] or 0)
    rows = []
    for seg, _pred in AGE_SEGMENTS:
        active = int(row[f"{seg}_active"] or 0)
        rows.append(
            {
                "cohort": seg,
                "active_n": active,
                "orders_n": int(row[f"{seg}_orders"] or 0),
                "share_pct": round(100.0 * active / total, 1) if total else None,
            }
        )
    return {
        **envelope(period, scope, as_of, test_excluded),
        "rows": rows,
        "total_active_n": total,
        "segment_note": "an FieldSpecialist can appear in more than one segment (a family booking can be both), so segment counts do not sum to the active fleet",
    }


# --------------------------------------------------------------------------- #
# Routes                                                                        #
# --------------------------------------------------------------------------- #


def _ctx(request: Request) -> AccessContext:
    return request.state.access_context


async def _scoped(
    conn: Any, request: Request, scope: str, scope_value: Optional[str], period: str
) -> tuple[Scope, Period]:
    p = parse_period(period)
    s = await resolve_scope(conn, _ctx(request), scope, scope_value)
    return s, p


@router.get("/active", summary="Block 1 — active fleet by channel + rostered-idle + 8-period series (C4a)")
async def fleet_active(
    request: Request,
    scope: str = Query(...),
    period: str = Query(...),
    scope_value: Optional[str] = Query(None),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    s, p = await _scoped(conn, request, scope, scope_value, period)
    return await fact_or_503(build_active(conn, s, p))


@router.get("/active/rows", summary="Active fleet person drill, total or winning channel (C4a)")
async def fleet_active_rows(
    request: Request,
    scope: str = Query(...),
    period: str = Query(...),
    channel: Optional[Literal["at_home", "occ", "e_clinic", "not_yet_split"]] = Query(None),
    scope_value: Optional[str] = Query(None),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    s, p = await _scoped(conn, request, scope, scope_value, period)
    return await fact_or_503(build_active_rows(conn, s, p, channel))


@router.get("/joiners", summary="Block 2 — new joiners by channel, first-draw rule (C4b)")
async def fleet_joiners(
    request: Request,
    scope: str = Query(...),
    period: str = Query(...),
    scope_value: Optional[str] = Query(None),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    s, p = await _scoped(conn, request, scope, scope_value, period)
    return await fact_or_503(build_joiners(conn, s, p))


@router.get("/coverage", summary="Block 3 — certification coverage, two streams (C4c)")
async def fleet_coverage(
    request: Request,
    scope: str = Query(...),
    period: str = Query(...),
    scope_value: Optional[str] = Query(None),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    s, p = await _scoped(conn, request, scope, scope_value, period)
    return await fact_or_503(build_coverage(conn, s, p))


@router.get("/coverage/rows", summary="Coverage drill-through, one stream, one side (C4d)")
async def fleet_coverage_rows(
    request: Request,
    line: Literal["post_induction_refresher", "paediatric", "difficult_vein", "geriatric", "refresher"] = Query(...),
    stream: Literal["mple", "offline"] = Query(...),
    side: Literal["numerator", "denominator"] = Query(...),
    scope: str = Query(...),
    period: str = Query(...),
    collection_mode: Optional[Literal["at_home", "occ"]] = Query(None),
    scope_value: Optional[str] = Query(None),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    s, p = await _scoped(conn, request, scope, scope_value, period)
    return await fact_or_503(build_coverage_rows(conn, line, collection_mode, stream, side, s, p))


@router.get("/joiner-list", summary="Joiner list — emp id + HR DOJ + first draw (C5a)")
async def fleet_joiner_list(
    request: Request,
    scope: str = Query(...),
    period: str = Query(...),
    scope_value: Optional[str] = Query(None),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    s, p = await _scoped(conn, request, scope, scope_value, period)
    return await fact_or_503(build_joiner_list(conn, s, p))


@router.get("/age-cohort", summary="Age-cohort split of the active fleet, tab S7 (C7a)")
async def fleet_age_cohort(
    request: Request,
    scope: str = Query(...),
    period: str = Query(...),
    scope_value: Optional[str] = Query(None),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    s, p = await _scoped(conn, request, scope, scope_value, period)
    return await fact_or_503(build_age_cohort(conn, s, p))


# --------------------------------------------------------------------------- #
# CSV                                                                           #
# --------------------------------------------------------------------------- #


def _csv_header_line(payload: dict[str, Any], what: str) -> str:
    te = payload.get("test_excluded") or {}
    return (
        f"# {what} · scope={payload.get('scope_label')} · period={payload['period']['label']} "
        f"({payload['period']['window_start']} to {payload['period']['window_end']}) · "
        f"as_of={payload.get('as_of') or '-'} · provisional={str(payload.get('provisional')).lower()} · "
        f"test_excluded={te.get('specialist') if te.get('specialist') is not None else '-'} FieldSpecialist, "
        f"{te.get('hubs') if te.get('hubs') is not None else '-'} hubs · {DENOMINATOR_DEFINITION}"
    )


def _fmt(v: Any) -> str:
    return "" if v is None else str(v)


def _csv_document(header_line: str, columns: list[str], rows: list[list[Any]]) -> str:
    buf = io.StringIO()
    buf.write(header_line + "\r\n")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(columns)
    for r in rows:
        w.writerow([_fmt(c) for c in r])
    return buf.getvalue()


def _block_csv(what: str, payload: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    if what == "active":
        cols = ["line", "value", "split_state", "note"]
        rows: list[list[Any]] = [["active_total", payload["total_active_n"], None, DENOMINATOR_DEFINITION]]
        rows += [[r["channel"], r["active_n"], r["split_state"], None] for r in payload["rows"]]
        rows.append(["rostered_idle", payload["rostered_idle_n"], None, payload["rostered_idle_note"]])
        for s in payload["series"]:
            rows.append(
                [
                    f"series:{s['period']}",
                    s["total_n"],
                    None,
                    f"at_home={s['at_home_n']} occ={s['occ_n']} e_clinic={_fmt(s['e_clinic_n'])} not_yet_split={s['not_yet_split_n']}",
                ]
            )
        return cols, rows
    if what == "joiners":
        cols = ["line", "value", "split_state", "note"]
        rows = [["joiners_total", payload["total_n"], None, payload["rule_note"]]]
        rows += [[r["channel"], r["joiners_n"], r["split_state"], None] for r in payload["rows"]]
        c = payload["certified_before_first_draw"]
        rows.append(["certified_before_first_draw", c["n"], None, f"of {c['of']}"])
        return cols, rows
    if what == "coverage":
        cols = [
            "line_code",
            "grain",
            "collection_mode",
            "certified_mple_pct",
            "certified_mple_num",
            "certified_mple_den",
            "certified_offline_pct",
            "certified_offline_num",
            "certified_offline_den",
            "in_one_stream_only_n",
            "drew_in_period_n",
            "rostered_idle_n",
            "wire_note",
        ]
        rows = [[ln[c] for c in cols] for ln in payload["lines"]]
        return cols, rows
    cols = ["cohort", "active_n", "orders_n", "share_pct"]
    rows = [[r[c] for c in cols] for r in payload["rows"]]
    return cols, rows


async def _log_export(conn: Any, ctx: AccessContext, endpoint: str, *, pii: bool, notes: str) -> None:
    """One rbac.access_log row BEFORE the first byte (lld §3; R11). Append-only by REVOKE."""
    await conn.execute(
        """
        INSERT INTO rbac.access_log
            (email, resolved_tier, service, endpoint, method, status_code, pii_revealed, notes)
        VALUES ($1, $2, $3, $4, 'GET', 200, $5, $6)
        """,
        ctx.email,
        ctx.tier,
        SERVICE_NAME,
        endpoint,
        pii,
        notes,
    )


def _stream(text: str) -> AsyncIterator[bytes]:
    async def gen() -> AsyncIterator[bytes]:
        yield text.encode("utf-8")

    return gen()


def _csv_response(text: str, filename: str, row_count: int) -> StreamingResponse:
    return StreamingResponse(
        _stream(text),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Row-Count": str(row_count),
            "Cache-Control": "no-store",
        },
    )


@router.get("/export.csv", summary="Ungated per-block CSV twins (C6): what=active|joiners|coverage|age_cohort")
async def fleet_block_export(
    request: Request,
    what: ExportWhat = Query(...),
    scope: str = Query(...),
    period: str = Query(...),
    scope_value: Optional[str] = Query(None),
    conn: Any = Depends(get_db),
) -> StreamingResponse:
    s, p = await _scoped(conn, request, scope, scope_value, period)
    builder = {
        "active": build_active,
        "joiners": build_joiners,
        "coverage": build_coverage,
        "age_cohort": build_age_cohort,
    }[what]
    payload = await fact_or_503(builder(conn, s, p))
    cols, rows = _block_csv(what, payload)
    text = _csv_document(_csv_header_line(payload, what), cols, rows)
    await _log_export(
        conn, _ctx(request), f"/v1/fleet/export.csv?what={what}", pii=False, notes=f"fleet block csv: {what}"
    )
    stamp = (payload.get("as_of") or datetime.now(timezone.utc).isoformat())[:10]
    return _csv_response(text, f"fleet-{what}-{s.kind}-{period_key(p)}-{stamp}.csv", len(rows))


JOINER_CSV_COLUMNS = [
    "specialist_id",
    "emp_id",
    "name",
    "hub",
    "city",
    "channel",
    "hr_doaj",
    "first_draw_on",
    "certified",
    "certified_on",
    "stream",
]


@router.get("/joiner-list/export.csv", summary="Joiner-list CSV — tier-gated, access-logged (C5b, R11/R50)")
async def fleet_joiner_list_export(
    request: Request,
    scope: str = Query(...),
    period: str = Query(...),
    scope_value: Optional[str] = Query(None),
    conn: Any = Depends(get_db),
) -> StreamingResponse:
    ctx = _ctx(request)
    # Gate FIRST. A denied call inserts nothing and streams nothing (C5b §4.2).
    if ctx.tier not in _JOINER_EXPORT_ALLOWED:
        raise HTTPException(status_code=403, detail=STATE2_DENIAL)
    s, p = await _scoped(conn, request, scope, scope_value, period)
    payload = await fact_or_503(build_joiner_list(conn, s, p))
    rows = [[r[c] for c in JOINER_CSV_COLUMNS] for r in payload["rows"]]
    text = _csv_document(_csv_header_line(payload, "joiner-list"), JOINER_CSV_COLUMNS, rows)
    # Audit BEFORE any bytes leave (GOV-1 / R11). If this INSERT fails, no CSV bytes.
    await _log_export(conn, ctx, "/v1/fleet/joiner-list/export.csv", pii=True, notes="joiner list: emp_id + DOJ")
    stamp = (payload.get("as_of") or datetime.now(timezone.utc).isoformat())[:10]
    return _csv_response(text, f"joiner-list-{s.kind}-{period_key(p)}-{stamp}.csv", len(rows))
