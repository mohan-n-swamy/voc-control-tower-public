"""V2-SCORECARD read API — spec 217 pack/V2-SCORECARD (C2/C3/C4a/C4b/C5/C8).

GET /v1/scorecard/scope · /summary · /table · /export.csv. Writes: NONE — "Log
intervention" is a client hand-off to #log?specialist={id} (R65) and "Request trainer
visit" belongs to V2-specialist's Acquire endpoint (entity 39b, SCREEN-LIST.md:457).

Auth: every signed-in user may read nationwide. Scope parameters select data;
they do not require geographic grants. Write and PII permissions are unchanged.

Identity → scope (C2, .qa/g10-hmo-scope-probe.md): hub_org.hub.hmo_specialist_id is
the authoritative HMO→hub map; identity via specialist_360.identity /
people.employee.company_email. NEVER the specialist.master HMO email/emp-id path
(measured 14% coverage in the probe).
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.services.specialist_360_api import pool as pool_module
from src.services.specialist_360_api import scorecard_agg as agg
from src.services.specialist_360_api.ctx import get_ctx
from src.services.specialist_360_api.learning_leg import learning_header_tag, learning_state
from src.services.specialist_360_api.scorecard_rows import DUTY_LEG_ORDER, sort_by_duty
from src.services.specialist_360_api.scorecard_sentence import NO_SCOPE_MESSAGE, compose_scorecard_sentence
from src.shared.auth_gate import AccessContext, require_tier

router = APIRouter(
    prefix="/v1/scorecard",
    tags=["scorecard"],
    dependencies=[Depends(get_ctx), Depends(require_tier("org_viewer"))],
)

FACT_TABLE_MISSING = "fact table not built"
LOCKED_PROBE_CAPTION = "locked probe figure, 2026-08-28"
DUTIES_HEADER = ["Performance", "Discipline", "Learning"]
DV_COLUMNS_TAG = "NEEDS_LIVE_WIRE"

LM_DESIGNATIONS = agg.LM_DESIGNATIONS
CITY_HEAD_DESIGNATIONS = agg.CITY_HEAD_DESIGNATIONS

PeriodType = Literal["week", "month", "custom"]
Grain = Literal["hmo", "city", "national"]
RankBy = Literal["performance", "discipline", "learning"]


# --------------------------------------------------------------------------- #
# Wire types (pack lld §2 + root lld §3 envelope)                               #
# --------------------------------------------------------------------------- #


class ScopeResponse(BaseModel):
    resolution: Literal["national", "city", "hubs", "none"]
    scope_value: str | None = None
    scope_label: str
    city: str | None = None
    city_name: str | None = None
    hub_count: int | None = None
    hub_ids: list[int] = Field(default_factory=list)
    caller_specialist_id: int | None = None
    role_label: str | None = None
    coverage: dict[str, int | None] = Field(default_factory=dict)
    no_scope_message: str | None = None


class SentenceSlots(BaseModel):
    learning_state: Literal["live", "blocked_pending_probe", "partial"] = "blocked_pending_probe"
    """Values only — no prose (R43). Null → em dash in the composer."""

    variant: Literal["hmo_all_clear", "hmo_not_clear", "city", "national", "unresolved"]
    period_type: str | None = None
    hub_count: int | None = None
    specialist_count: int | None = None
    hematoma_count: int | None = None
    painful_prick_count: int | None = None
    painful_prick_people: int | None = None
    painful_prick_repeated: int | None = None
    violation_count: int | None = None
    overdue_course_count: int | None = None
    own_below_floor: bool | None = None
    own_vpp: float | None = None
    own_orders: int | None = None
    own_response_pct: float | None = None
    team_vpp: float | None = None
    team_orders: int | None = None
    team_response_pct: float | None = None
    flagged_specialist_name: str | None = None
    flagged_hub: str | None = None
    flagged_pricks_this_week: int | None = None
    flagged_pricks_prior_week: int | None = None
    flagged_segment: str | None = None
    intervention_logged: bool | None = None
    duty_flagged: str | None = None
    ontime_unit: float | None = None
    ontime_city: float | None = None
    city_name: str | None = None
    hmo_team_count: int | None = None
    teams_needing_action: int | None = None
    named_flags: list[dict[str, Any]] | None = None
    occ_hub_count: int | None = None
    occ_below_duties: list[str] | None = None
    no_hmo_athome_count: int | None = None
    cities_total: int | None = None
    cities_flagged: int | None = None
    consecutive_weeks: int | None = None
    flagged_team_total: int | None = None
    city_share_city: str | None = None
    city_share_of_flagged: int | None = None
    data_to: date | None = None
    is_provisional: bool = True
    as_of: datetime | None = None


class LegCell(BaseModel):
    metric_id: str
    value: float | None = None
    n_num: int | None = None
    n_den: int | None = None
    state: Literal[
        "ok", "needs_action", "watch", "zero", "low_n", "no_draws", "not_attributable", "blocked", "needs_live_wire"
    ]
    peer_avg: float | None = None
    gap: float | None = None
    stream: str | None = None


class TableRow(BaseModel):
    row_kind: Literal[
        "you", "team", "city_avg", "gap", "lm_group", "hub", "occ_group", "no_hmo_empty", "city", "specialist"
    ]
    label: str
    definition_key: str
    unit_id: str | None = None
    legs: dict[str, LegCell]
    rank_in_city: str | None = None
    expandable: bool = False
    children: list["TableRow"] | None = None
    actions: list[Literal["log_intervention", "request_trainer_visit"]] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)


class PeriodEnvelope(BaseModel):
    grain: str
    since: date
    until: date  # exclusive


class InterventionItem(BaseModel):
    intervention_id: int
    specialist_id: int
    specialist_name: str | None = None
    occurred_on: date
    type: str
    remark: str | None = None
    logged_by: str
    source: str


class InterventionsBlock(BaseModel):
    state: Literal["live", "blocked"]
    blocked_reason: str | None = None
    items: list[InterventionItem] = Field(default_factory=list)


class SummaryResponse(BaseModel):
    scope: ScopeResponse
    slots: SentenceSlots
    learning_state: Literal["live", "blocked_pending_probe", "partial"]
    test_excluded: dict[str, int | None]
    duties_header: list[str]
    interventions: InterventionsBlock | None = None
    as_of: datetime | None = None
    is_provisional: bool = True
    period: PeriodEnvelope | None = None


class TableResponse(BaseModel):
    grain: Grain
    rows: list[TableRow]
    rank_by: str | None = None
    learning_header_tag: str | None = None
    dv_columns_tag: str = DV_COLUMNS_TAG
    as_of: datetime | None = None
    is_provisional: bool = True
    test_excluded: dict[str, int | None] = Field(default_factory=dict)
    period: PeriodEnvelope | None = None


# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


def _conn():
    if pool_module.get() is None:
        raise HTTPException(status_code=503, detail="database unavailable")
    return pool_module.acquire()


def _period(period_type: str, period_start: date, period_end: date | None) -> tuple[date, date]:
    if period_start < date(2026, 1, 1):
        raise HTTPException(status_code=422, detail="period_start before 2026-01-01")  # R5
    try:
        return agg.period_bounds(period_type, period_start, period_end)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


async def _require_order_fact(conn: Any) -> None:
    if not await agg.relation_exists(conn, "specialist_wbr.order_fact"):
        # Never fall back to roster denominators or 90d precomputes (lld §10).
        raise HTTPException(status_code=503, detail=FACT_TABLE_MISSING)


async def _coverage_counts(conn: Any) -> dict[str, int | None]:
    """C2 live coverage. A count that cannot be computed is None — never an
    invented 0 (R43)."""
    cov: dict[str, int | None] = {
        "hubs_total": None,
        "hubs_with_hmo": None,
        "hubs_no_hmo_athome": None,
        "hmo_ids_total": None,
        "hmo_ids_unresolved": None,
        "drew_30d": None,
        "rostered_idle_30d": None,
        "test_excluded_specialists": None,
        "test_excluded_hubs": None,
    }
    try:
        row = await conn.fetchrow(
            """
            SELECT COUNT(*)::int AS hubs_total,
                   COUNT(*) FILTER (WHERE hmo_specialist_id IS NOT NULL)::int AS hubs_with_hmo,
                   COUNT(*) FILTER (WHERE hmo_specialist_id IS NULL AND channel = 'at_home')::int AS hubs_no_hmo_athome,
                   COUNT(DISTINCT hmo_specialist_id)::int AS hmo_ids_total
              FROM hub_org.hub
             WHERE is_active
            """
        )
        if row:
            cov["hubs_total"] = row["hubs_total"]
            cov["hubs_with_hmo"] = row["hubs_with_hmo"]
            cov["hubs_no_hmo_athome"] = row["hubs_no_hmo_athome"]
            cov["hmo_ids_total"] = row["hmo_ids_total"]
        cov["hmo_ids_unresolved"] = await conn.fetchval(
            """
            SELECT COUNT(DISTINCT h.hmo_specialist_id)::int
              FROM hub_org.hub h
              LEFT JOIN people.employee pe ON pe.specialist_id = h.hmo_specialist_id
             WHERE h.is_active AND h.hmo_specialist_id IS NOT NULL AND pe.person_id IS NULL
            """
        )
    except Exception:
        pass
    try:
        if await agg.relation_exists(conn, "specialist_wbr.order_fact"):
            drew = await conn.fetchval(
                "SELECT COUNT(DISTINCT specialist_id)::int FROM specialist_wbr.order_fact WHERE task_status = 3 AND e_date >= (now() AT TIME ZONE 'Asia/Kolkata')::date - 30"
            )
            active = await conn.fetchval(
                "SELECT COUNT(*)::int FROM specialist.master WHERE status = 'active' AND is_deleted = FALSE"
            )
            cov["drew_30d"] = drew
            if drew is not None and active is not None:
                cov["rostered_idle_30d"] = max(int(active) - int(drew), 0)
    except Exception:
        pass
    try:
        run = await agg.latest_build_run(conn)
        cov["test_excluded_specialists"] = run["test_excluded"]["specialist"]
        cov["test_excluded_hubs"] = run["test_excluded"]["hubs"]
    except Exception:
        pass
    return cov


async def resolve_scope(conn: Any, ctx: AccessContext) -> ScopeResponse:
    """National read default with optional personal city/hub metadata for filters."""
    coverage = await _coverage_counts(conn)
    row = await conn.fetchrow(
        """
        SELECT person_id, first_name, last_name, designation_code, specialist_id
          FROM people.employee
         WHERE company_email = lower($1)
         LIMIT 1
        """,
        ctx.email,
    )
    if row is None:
        if ctx.tier in ("training_team", "rbac_admin"):
            return ScopeResponse(
                resolution="national",
                scope_value="national",
                scope_label="Scope: National",
                role_label="Training lead",
                coverage=coverage,
            )
        return ScopeResponse(
            resolution="national", scope_value="national", scope_label="Scope: National", coverage=coverage
        )

    specialist_id = row["specialist_id"]
    if specialist_id is not None:
        hubs = await conn.fetch(
            """
            SELECT h.hub_id, h.hub_name, h.city_code, c.city_name
              FROM hub_org.hub h
              JOIN hub_org.city c ON c.city_code = h.city_code
             WHERE h.hmo_specialist_id = $1 AND h.is_active AND h.channel = 'at_home'   -- R40: At-Home only
            """,
            specialist_id,
        )
        if hubs:
            return ScopeResponse(
                resolution="national",
                scope_value="national",
                scope_label="Scope: National",
                city=hubs[0]["city_code"],
                city_name=hubs[0]["city_name"],
                hub_count=len(hubs),
                hub_ids=[int(h["hub_id"]) for h in hubs],
                caller_specialist_id=int(specialist_id),
                role_label="HMO",
                coverage=coverage,
            )

    city_row = await conn.fetchrow(
        """
        SELECT h.city_code, c.city_name
          FROM hub_org.hub h
          JOIN hub_org.city c ON c.city_code = h.city_code
          JOIN people.employee e ON e.specialist_id = h.hmo_specialist_id
          JOIN people.hierarchy_v hv ON hv.person_id = e.person_id
         WHERE h.is_active AND (hv.manager_person_id = $1 OR hv.l2_person_id = $1)
         GROUP BY 1, 2
         ORDER BY COUNT(*) DESC
         LIMIT 1
        """,
        row["person_id"],
    )
    designation = row["designation_code"]
    if city_row:
        role = "City head" if designation in CITY_HEAD_DESIGNATIONS else "Area / Logistic Manager"
        return ScopeResponse(
            resolution="national",
            scope_value="national",
            scope_label="Scope: National",
            city=city_row["city_code"],
            city_name=city_row["city_name"],
            role_label=role,
            coverage=coverage,
        )

    if ctx.tier in ("training_team", "rbac_admin"):
        return ScopeResponse(
            resolution="national",
            scope_value="national",
            scope_label="Scope: National",
            caller_specialist_id=int(specialist_id) if specialist_id is not None else None,
            role_label="Training lead",
            coverage=coverage,
        )
    return ScopeResponse(
        resolution="national", scope_value="national", scope_label="Scope: National", coverage=coverage
    )


async def _resolve_request_scope(
    conn: Any, ctx: AccessContext, scope: str, scope_value: str | None, grain: str
) -> ScopeResponse:
    """Marry the requested (scope, scope_value) to the caller's resolved identity.
    grain must match the scope kind (R33/R34): hubs→hmo, city→city, national→national."""
    expected = {"hmo": "hubs", "city": "city", "national": "national"}[grain]
    if scope != expected:
        raise HTTPException(status_code=422, detail=f"grain={grain} requires scope={expected}")
    if scope == "national":
        return ScopeResponse(
            resolution="national",
            scope_value="national",
            scope_label="Scope: National",
            coverage=await _coverage_counts(conn),
        )
    if scope == "city":
        if not scope_value:
            raise HTTPException(status_code=422, detail="scope_value (city code) required for scope=city")
        return ScopeResponse(
            resolution="city",
            scope_value=scope_value,
            scope_label=f"Scope: {scope_value}",
            city=scope_value,
            coverage=await _coverage_counts(conn),
        )
    if scope == "hubs":
        if scope_value:
            try:
                hub_id = int(scope_value)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="scope_value must be a positive hub id") from exc
            if hub_id <= 0:
                raise HTTPException(status_code=422, detail="scope_value must be a positive hub id")
            hubs = await conn.fetch(
                "SELECT h.hub_id, h.hmo_specialist_id, h.city_code, c.city_name FROM hub_org.hub h "
                "JOIN hub_org.city c ON c.city_code = h.city_code "
                "WHERE h.hmo_specialist_id = (SELECT hmo_specialist_id FROM hub_org.hub WHERE hub_id = $1) "
                "AND h.is_active AND h.channel = 'at_home'",
                hub_id,
            )
            if not hubs:
                raise HTTPException(status_code=422, detail="Selected hub has no active HMO team")
            return ScopeResponse(
                resolution="hubs",
                scope_value=scope_value,
                scope_label=f"Scope: {len(hubs)} hubs",
                city=hubs[0]["city_code"],
                city_name=hubs[0]["city_name"],
                caller_specialist_id=int(hubs[0]["hmo_specialist_id"]),
                hub_count=len(hubs),
                hub_ids=[int(h["hub_id"]) for h in hubs],
                coverage=await _coverage_counts(conn),
            )
        resolved = await resolve_scope(conn, ctx)
        if not resolved.hub_ids:
            raise HTTPException(status_code=422, detail="No hubs resolve for this filter; select national or city.")
        resolved.resolution = "hubs"
        resolved.scope_label = f"Scope: {len(resolved.hub_ids)} hubs"
        return resolved


async def _load(conn: Any, start: date, end: date, city_code: str | None) -> dict[str, Any]:
    await _require_order_fact(conn)
    return await agg.load_window(conn, start, end, city_code)


def _interventions_block(win: dict[str, Any], names: dict[int, str | None]) -> InterventionsBlock:
    items = win.get("interventions")
    if items is None:
        # Entity 23 absent on this environment — honest blocked state, no sample rows.
        return InterventionsBlock(state="blocked", blocked_reason="interventions land with V2-WAVES")
    return InterventionsBlock(
        state="live",
        items=[
            InterventionItem(
                intervention_id=int(i["intervention_id"]),
                specialist_id=int(i["specialist_id"]),
                specialist_name=names.get(int(i["specialist_id"])),
                occurred_on=i["occurred_on"],
                type=str(i["type"]),
                remark=i.get("remark"),
                logged_by=str(i["logged_by"]),
                source=str(i["source"]),
            )
            for i in items
        ],
    )


async def _build_for_grain(
    conn: Any,
    win: dict[str, Any],
    grain: str,
    resolved: ScopeResponse,
    expand: str | None,
    period_type: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Rows + sentence slots from ONE aggregation (hld §6: the screen, its CSV twin
    and its sentence cannot disagree)."""
    if grain == "hmo":
        built = agg.build_hmo(win, int(resolved.caller_specialist_id or 0), resolved.hub_ids, resolved.city or "")
        slots = await agg.hmo_sentence_slots(conn, win, built, resolved.hub_ids, period_type)
    elif grain == "city":
        built = await agg.build_city(conn, win, resolved.city or "", resolved.coverage, expand)
        slots = agg.city_sentence_slots(built, period_type)
    else:
        built = await agg.build_national(conn, win, resolved.coverage, expand)
        slots = agg.national_sentence_slots(built, period_type)
    slots["learning_state"] = learning_state().value
    return built["rows"], slots


def _rank_rows(rows: list[dict[str, Any]], grain: str, rank_by: str | None) -> list[dict[str, Any]]:
    if grain == "hmo" or not rank_by:
        return rows
    head = [r for r in rows if r["row_kind"] == "lm_group"]
    sortable = [r for r in rows if r["row_kind"] in ("hub", "city")]
    tail = [r for r in rows if r["row_kind"] in ("occ_group", "no_hmo_empty")]
    return [*head, *sort_by_duty(sortable, rank_by), *tail]


# --------------------------------------------------------------------------- #
# Routes                                                                        #
# --------------------------------------------------------------------------- #


@router.get("/scope", response_model=ScopeResponse)
async def scope_route(ctx: AccessContext = Depends(get_ctx)) -> ScopeResponse:
    async with _conn() as conn:
        return await resolve_scope(conn, ctx)


@router.get("/summary", response_model=SummaryResponse)
async def summary(
    scope: Literal["national", "city", "hubs"],
    period_type: PeriodType,
    period_start: date,
    period_end: date | None = None,
    scope_value: str | None = None,
    ctx: AccessContext = Depends(get_ctx),
) -> SummaryResponse:
    grain = {"hubs": "hmo", "city": "city", "national": "national"}[scope]
    start, end = _period(period_type, period_start, period_end)
    async with _conn() as conn:
        resolved = await _resolve_request_scope(conn, ctx, scope, scope_value, grain)
        run = await agg.latest_build_run(conn)
        provisional = agg.is_provisional(end, run["as_of"])
        period_env = PeriodEnvelope(grain=period_type, since=start, until=end)
        if resolved.resolution == "none":
            return SummaryResponse(
                scope=resolved,
                slots=SentenceSlots(
                    variant="unresolved", period_type=period_type, is_provisional=provisional, as_of=run["as_of"]
                ),
                learning_state=learning_state().value,
                test_excluded=dict(run["test_excluded"]),
                duties_header=DUTIES_HEADER,
                as_of=run["as_of"],
                is_provisional=provisional,
                period=period_env,
            )
        win = await _load(conn, start, end, resolved.city if grain in ("hmo", "city") else None)
        _rows, slots = await _build_for_grain(conn, win, grain, resolved, None, period_type)
        slots.update({"is_provisional": provisional, "as_of": run["as_of"]})
        names = {int(r["specialist_id"]): r.get("name") for r in win["records"].values()}
        return SummaryResponse(
            scope=resolved,
            slots=SentenceSlots(**slots),
            learning_state=learning_state().value,
            test_excluded=dict(run["test_excluded"]),
            duties_header=DUTIES_HEADER,
            interventions=_interventions_block(win, names),
            as_of=run["as_of"],
            is_provisional=provisional,
            period=period_env,
        )


@router.get("/table", response_model=TableResponse)
async def table(
    grain: Grain,
    scope: Literal["national", "city", "hubs"],
    period_type: PeriodType,
    period_start: date,
    period_end: date | None = None,
    scope_value: str | None = None,
    rank_by: RankBy | None = None,
    expand: str | None = None,
    ctx: AccessContext = Depends(get_ctx),
) -> TableResponse:
    start, end = _period(period_type, period_start, period_end)
    async with _conn() as conn:
        resolved = await _resolve_request_scope(conn, ctx, scope, scope_value, grain)
        if resolved.resolution == "none":
            raise HTTPException(status_code=403, detail="Scope not granted: caller resolves to no scope.")
        run = await agg.latest_build_run(conn)
        win = await _load(conn, start, end, resolved.city if grain in ("hmo", "city") else None)
        rows, _slots = await _build_for_grain(conn, win, grain, resolved, expand, period_type)
        rows = _rank_rows(rows, grain, rank_by)
        provisional = agg.is_provisional(end, run["as_of"])
        return TableResponse(
            grain=grain,
            rows=[TableRow(**r) for r in rows],
            rank_by=rank_by,
            learning_header_tag=learning_header_tag(),
            dv_columns_tag=DV_COLUMNS_TAG,
            as_of=run["as_of"],
            is_provisional=provisional,
            test_excluded=dict(run["test_excluded"]),
            period=PeriodEnvelope(grain=period_type, since=start, until=end),
        )


@router.get("/export.csv")
async def export_csv(
    grain: Grain,
    scope: Literal["national", "city", "hubs"],
    period_type: PeriodType,
    period_start: date,
    period_end: date | None = None,
    scope_value: str | None = None,
    rank_by: RankBy | None = None,
    ctx: AccessContext = Depends(get_ctx),
) -> StreamingResponse:
    """Server-side CSV twin of /table (R2 — never client-assembled). Shares the
    aggregation with /table and the sentence with the Python composer twin (C3)."""
    start, end = _period(period_type, period_start, period_end)
    async with _conn() as conn:
        resolved = await _resolve_request_scope(conn, ctx, scope, scope_value, grain)
        if resolved.resolution == "none":
            raise HTTPException(status_code=403, detail="Scope not granted: caller resolves to no scope.")
        run = await agg.latest_build_run(conn)
        win = await _load(conn, start, end, resolved.city if grain in ("hmo", "city") else None)
        rows, slots = await _build_for_grain(conn, win, grain, resolved, None, period_type)
        rows = _rank_rows(rows, grain, rank_by)
        provisional = agg.is_provisional(end, run["as_of"])
        slots.update({"is_provisional": provisional})
        # No writes from this module — pack verification §2 pins routes/scorecard.py
        # write-free. The lld §3 envelope's export_log/access_log row is owned by the
        # V2-GOV hardening pass, not this slice (recorded in the build report).
        _ = ctx

    out = io.StringIO()
    writer = csv.writer(out)
    as_of_txt = run["as_of"].isoformat() if run["as_of"] else "—"
    te = run["test_excluded"]
    writer.writerow(
        [
            f"# scorecard grain={grain}",
            f"scope={scope}:{scope_value or resolved.scope_value or ''}",
            f"period={start}..{end}",
            f"as_of={as_of_txt}",
            f"provisional={str(provisional).lower()}",
            f"test_excluded_specialists={te['specialist'] if te['specialist'] is not None else '—'}",
            f"test_excluded_hubs={te['hubs'] if te['hubs'] is not None else '—'}",
        ]
    )
    writer.writerow([f"# {compose_scorecard_sentence(slots)}"])
    header = ["row_kind", "label", "definition_key", "unit_id"]
    for mid in DUTY_LEG_ORDER:
        header.extend([mid, f"{mid} n_num", f"{mid} n_den", f"{mid} state"])
        if mid.startswith("learning-"):
            header.append(f"{mid} stream")
    writer.writerow(header)

    count = 0
    for row in rows:
        line: list[Any] = [row["row_kind"], row["label"], row["definition_key"], row["unit_id"] or ""]
        for mid in DUTY_LEG_ORDER:
            cell = (row.get("legs") or {}).get(mid) or {}
            line.extend(
                [
                    cell.get("value") if cell.get("value") is not None else "",
                    cell.get("n_num") if cell.get("n_num") is not None else "",
                    cell.get("n_den") if cell.get("n_den") is not None else "",
                    cell.get("state") or "",
                ]
            )
            if mid.startswith("learning-"):
                line.append(cell.get("stream") or "")
        writer.writerow(line)
        count += 1

    duty_tag = rank_by or "all-duties"
    as_of_tag = (
        run["as_of"].date().isoformat() if run["as_of"] else "na"
    )  # header stays honest; filename must be latin-1
    filename = f"scorecard-{grain}-{(scope_value or resolved.scope_value or scope)}-{duty_tag}-{start}-{as_of_tag}.csv"
    return StreamingResponse(
        iter([out.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Row-Count": str(count),
            "Cache-Control": "no-store",  # pattern export.py:338-346 (:344)
        },
    )


__all__ = ["router", "resolve_scope", "NO_SCOPE_MESSAGE", "FACT_TABLE_MISSING", "LOCKED_PROBE_CAPTION"]
