"""V2-DEFS routes (spec 217, pack/V2-DEFS — components C2 · C3 · C4a · C5).

GET  /v1/definitions                        list (registry-backed; 503 while MEA-8 absent)
GET  /v1/definitions/reconciliation         nightly W3 result read from specialist_wbr.build_run
GET  /v1/definitions/export.csv             sheet-tab twin (PUB-5); registry-backed → 503 today
GET  /v1/definitions/{metric_id}            one entry; 404 unknown
POST /v1/definitions/{metric_id}/issues     open (any tier); registry must resolve the id
POST /v1/definitions/issues/{issue_id}/close  409 while the metric's guard is not green (B2)

Rules this module encodes (hld §2/§3, lld §4/§6):
- The registry is `src.lib.wbr_metrics.registry` and nothing else. When it is
  absent every registry-backed route answers 503 with the locked detail —
  never the hand-kept `scripts/build_wbr_definitions.py` list, never
  METRIC-REGISTRY.md, never an empty 200.
- Reconciliation is READ from `build_run.reconciliation_result`; it is never
  computed at request time.
- Issues are append-only (E5): close INSERTs a `kind='close'` event carrying
  `supersedes_id`; nothing here UPDATEs a prior row.
- No tier gate on reads or writes (minRank 0; write gate "any").
"""

from __future__ import annotations

import csv
import importlib
import io
import json
import logging
from datetime import date, datetime, timedelta, timezone
from types import ModuleType
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from src.lib.wbr_metrics.timebase import ist_today
from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.ctx import get_ctx
from src.services.specialist_360_api.deps import get_db
from src.services.specialist_360_api.schemas_definitions import (
    CloseIssueResponse,
    DefinitionEntry,
    DefinitionsResponse,
    GuardState,
    OpenIssueBody,
    OpenIssueResponse,
    OpenIssueRow,
    ReconciliationResponse,
    ReconciliationRow,
    RestatementEntry,
)
from src.shared.auth_gate import AccessContext

log = logging.getLogger("specialist_360_api.definitions")

router = APIRouter(tags=["definitions"], dependencies=[Depends(verify_internal_key)])

REGISTRY_MODULE = "src.lib.wbr_metrics.registry"
REGISTRY_ABSENT_DETAIL = "registry not built — src/lib/wbr_metrics/registry.py absent (MEA-8)"
GUARD_RED_DETAIL = "guard is red — fix the owning system first"
ISSUE_ALREADY_CLOSED_DETAIL = "issue already closed"

# E1a aliases; integers travel on the wire. 2870 Purged is never returned.
DEFINITION_STATE: dict[int, str] = {
    2810: "Provisional",
    2820: "Active",
    2830: "Inactive",
    2840: "Suspended",
    2850: "Archived",
    2860: "Superseded",
}
_PURGED = 2870

# METRIC-REGISTRY.md §Family A–H — the registry family keys.
_FAMILY_KEYS = frozenset("ABCDEFGH")

# Locked verbatim (SCREENS-BY-JOB.md:171; design/prompts/V2-DEFS.txt:55).
GUARD_LABELS: dict[str, str] = {
    "test-entity": "Test-entity guard — no draw by a flagged FieldSpecialist or in a flagged hub reached any report",
    "active-definition": "Active-definition guard — no rate uses a roster flag as its denominator",
}
_GUARD_RESULT_KEY = {"test-entity": "test_entity_guard", "active-definition": "active_definition_guard"}
_GUARD_STATES = frozenset({"green", "red", "not-computed"})
_ROW_STATES = frozenset({"agree", "differs", "not-computed"})

_R5_FLOOR_WEEK = (2026, 1)  # ISO 2026-W01

SENTENCE_SLOT_IDS = (
    "metric-count",
    "diff-week",
    "diff-metric",
    "diff-dimension",
    "app-value",
    "sheet-value",
    "open-issue-ref",
    "test-excluded-specialist",
    "test-excluded-hubs",
    "restatement-date",
    "restatement-rule",
)

_CSV_COLS = [  # lld §5 — locked; never rearrange per consumer
    "metric_id",
    "display_name",
    "family",
    "display_order",
    "rule",
    "numerator",
    "denominator",
    "exclusions",
    "sql_literal",
    "source_tables",
    "grains",
    "dimensions",
    "divergences",
    "unit",
    "precision",
    "state_alias",
]


# ---------------------------------------------------------------------------
# Registry (MEA-8) — STOP path
# ---------------------------------------------------------------------------


def _require_registry() -> ModuleType:
    """Import the single source. Absent → 503 (lld §6). No fallback of any kind."""
    try:
        return importlib.import_module(REGISTRY_MODULE)
    except ModuleNotFoundError as exc:
        raise HTTPException(status_code=503, detail=REGISTRY_ABSENT_DETAIL) from exc


def _entries_from_registry(reg: ModuleType, issue_counts: dict[str, int]) -> list[DefinitionEntry]:
    """Registry entries in R19 order within family; 2870 never returned (lld §7)."""
    raw = reg.entries()  # contract: list of dicts with lld §2 field names
    out: list[DefinitionEntry] = []
    for item in raw:
        code = int(item["state_code"])
        if code == _PURGED:
            continue
        if code not in DEFINITION_STATE:
            raise HTTPException(
                status_code=503, detail=f"registry entry {item.get('metric_id')!r} carries unknown state_code {code}"
            )
        out.append(DefinitionEntry(**item, issue_count_open=issue_counts.get(item["metric_id"], 0)))
    out.sort(key=lambda e: (e.family, e.display_order))
    return out


def _match(q: str, e: DefinitionEntry) -> bool:
    needle = q.lower()
    hay = " ".join([e.metric_id, e.display_name, e.rule, " ".join(e.source_tables)]).lower()
    return needle in hay


def _filter(entries: list[DefinitionEntry], q: Optional[str], family: Optional[str]) -> list[DefinitionEntry]:
    if family is not None:
        if family not in _FAMILY_KEYS:
            raise HTTPException(status_code=422, detail=f"unknown family: {family!r}")
        entries = [e for e in entries if e.family == family]
    if q:
        entries = [e for e in entries if _match(q, e)]
    return entries


def _registry_as_of(reg: ModuleType) -> Optional[datetime]:
    """Registry AS_OF, or None. Fabricating now() here would misrepresent
    definition freshness — absence renders as absence (C3)."""
    as_of = getattr(reg, "AS_OF", None)
    if isinstance(as_of, datetime):
        return as_of if as_of.tzinfo else as_of.replace(tzinfo=timezone.utc)
    return None


# ---------------------------------------------------------------------------
# build_run read — the nightly W3 result (never computed here)
# ---------------------------------------------------------------------------


def _as_dict(value: Any) -> Optional[dict[str, Any]]:
    """asyncpg hands JSONB back as str unless a codec is registered."""
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    if isinstance(value, (str, bytes)):
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


async def _latest_completed_build_run(conn: Any) -> Optional[dict[str, Any]]:
    """Latest SUCCEEDED run (3120). A failed run that merely ENDED must never be
    served as the reconciliation truth — same rule the heatmap read uses (#246).
    Returns None when the table is absent or empty."""
    try:
        row = await conn.fetchrow(
            """
            SELECT run_id, reconciliation_result, ended_at
              FROM specialist_wbr.build_run
             WHERE ended_at IS NOT NULL
               AND (state_code = 3120 OR status = 'succeeded')
             ORDER BY run_id DESC LIMIT 1
            """
        )
    except Exception as exc:  # table absent (mig 202 not applied) or grant missing
        log.warning("definitions.build_run_unreadable", extra={"error": str(exc)[:300]})
        return None
    if row is None:
        return None
    return {"run_id": row["run_id"], "result": _as_dict(row["reconciliation_result"]), "ended_at": row["ended_at"]}


def _guard_state(result: Optional[dict[str, Any]], guard: str) -> str:
    """green · red · not-computed exactly as the job reported; anything else → not-computed."""
    if not result:
        return "not-computed"
    value = result.get(_GUARD_RESULT_KEY[guard])
    return value if value in _GUARD_STATES else "not-computed"


def _guards(result: Optional[dict[str, Any]], last_run_at: Optional[datetime]) -> list[GuardState]:
    out: list[GuardState] = []
    for guard in ("test-entity", "active-definition"):
        state = _guard_state(result, guard)
        detail: Optional[str] = None
        if result:
            if guard == "test-entity" and "test_entity_rows" in (result.get("reconciliation") or {}):
                detail = f"flagged rows reaching a report: {result['reconciliation']['test_entity_rows']}"
            if guard == "active-definition":
                hits = ((result.get("reconciliation") or {}).get("active_definition_detail") or {}).get("hits") or []
                detail = "; ".join(str(h) for h in hits) or None
            if state == "not-computed" and result.get("reconciliation", {}).get("reason"):
                detail = str(result["reconciliation"]["reason"])
        out.append(
            GuardState(guard=guard, label=GUARD_LABELS[guard], state=state, last_run_at=last_run_at, detail=detail)
        )
    return out


def _metric_guard_state(result: Optional[dict[str, Any]], metric_id: str) -> str:
    """lld §4 B2 derivation. green ⇔ app_vs_sheet = agree ∧ live_vs_bucketed = agree ∧ metric not in exceptions."""
    if not result:
        return "not-computed"
    avs = result.get("app_vs_sheet")
    lvb = result.get("live_vs_bucketed")
    if avs not in _ROW_STATES or lvb not in _ROW_STATES:
        return "not-computed"
    exceptions = _exception_metric_ids(result)
    if avs == "differs" or lvb == "differs" or metric_id in exceptions:
        return "red"
    if avs == "agree" and lvb == "agree":
        return "green"
    return "not-computed"


def _exception_metric_ids(result: dict[str, Any]) -> set[str]:
    cells = (result.get("reconciliation") or {}).get("cells") or []
    return {str(c.get("metric")) for c in cells if isinstance(c, dict) and c.get("agree") is False}


def _iso_week_str(d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def _trailing_iso_weeks(weeks: int, today: Optional[date] = None) -> list[str]:
    """Trailing ISO weeks ending this week, floored at 2026-W01 (R5).

    Anchored on the IST calendar date — the registry buckets in IST; a UTC
    anchor is a day behind for 5.5 hours around midnight IST."""
    today = today or ist_today()
    monday = today - timedelta(days=today.weekday())
    out: list[str] = []
    for i in range(weeks):
        d = monday - timedelta(weeks=i)
        y, w, _ = d.isocalendar()
        if (y, w) < _R5_FLOOR_WEEK:
            break
        out.append(_iso_week_str(d))
    return out


def _rows_from_result(
    result: Optional[dict[str, Any]], weeks: list[str], open_ids: dict[str, list[int]]
) -> list[ReconciliationRow]:
    """One row per computed cell for the job's fixed week; every other requested week → not-computed."""
    recon = (result or {}).get("reconciliation") or {}
    fixed_week = str(recon.get("week") or (result or {}).get("fixed_week") or "")
    lvb = recon.get("live_vs_bucketed")
    lvb = lvb if lvb in _ROW_STATES else "not-computed"
    cells = recon.get("cells") if recon.get("status") == "computed" else None
    rows: list[ReconciliationRow] = []
    for week in weeks:
        if cells and week == fixed_week:
            for c in cells:
                if not isinstance(c, dict):
                    continue
                metric = str(c.get("metric", ""))
                rows.append(
                    ReconciliationRow(
                        iso_week=week,
                        metric_id=metric,
                        dimension=str(c.get("city", "national")),
                        app_value=_num(c.get("app")),
                        sheet_value=_num(c.get("sheet")),
                        golden_flow_value=None,
                        live_vs_bucketed=lvb,
                        status="agree" if c.get("agree") else "differs",
                        open_issue_ids=open_ids.get(metric, []),
                    )
                )
        else:
            rows.append(
                ReconciliationRow(
                    iso_week=week,
                    metric_id="",
                    dimension="",
                    app_value=None,
                    sheet_value=None,
                    golden_flow_value=None,
                    live_vs_bucketed="not-computed",
                    status="not-computed",
                    open_issue_ids=[],
                )
            )
    return rows


def _num(v: Any) -> Optional[int | float]:
    """Counts stay exact ints on the wire (E3 class); only real fractions float."""
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f.is_integer() else f


# ---------------------------------------------------------------------------
# Issue / restatement reads (C4a tables — mig 205)
# ---------------------------------------------------------------------------


# An issue is OPEN iff its 'open' event has no 'close' event pointing at it via
# supersedes_id. (mig 205's metric_issue_current keys on issue_id, which is the
# PK — every event is its own key there, so it cannot express "latest event per
# issue"; the supersedes_id join is the derivation that can. Reported in the
# build report as a spec-vs-repo contradiction.)
_OPEN_ISSUES_SQL = """
    SELECT o.issue_id, o.metric_id, o.description, o.actor_email, o.occurred_at
      FROM specialist_wbr.metric_issue o
      LEFT JOIN specialist_wbr.metric_issue c
        ON c.supersedes_id = o.issue_id AND c.kind = 'close'
     WHERE o.kind = 'open' AND c.issue_id IS NULL
     ORDER BY o.issue_id
"""


async def _open_issues(conn: Any) -> list[OpenIssueRow]:
    try:
        rows = await conn.fetch(_OPEN_ISSUES_SQL)
    except Exception as exc:
        log.warning("definitions.metric_issue_unreadable", extra={"error": str(exc)[:300]})
        return []
    return [
        OpenIssueRow(
            issue_id=int(r["issue_id"]),
            metric_id=r["metric_id"],
            description=r["description"],
            opened_by=r["actor_email"],
            opened_at=r["occurred_at"],
        )
        for r in rows
    ]


async def _open_issue_ids_by_metric(conn: Any) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for i in await _open_issues(conn):
        out.setdefault(i.metric_id, []).append(i.issue_id)
    return out


async def _restatements(conn: Any) -> list[RestatementEntry]:
    try:
        rows = await conn.fetch(
            "SELECT restated_on, rule_ref, per_tab FROM specialist_wbr.restatement ORDER BY restated_on DESC, restatement_id DESC"
        )
    except Exception as exc:
        log.warning("definitions.restatement_unreadable", extra={"error": str(exc)[:300]})
        return []
    out: list[RestatementEntry] = []
    for r in rows:
        per_tab = _as_dict(r["per_tab"]) or {}
        out.append(RestatementEntry(restated_on=r["restated_on"], rule_ref=r["rule_ref"], per_tab=per_tab))
    return out


# ---------------------------------------------------------------------------
# Routes — static paths BEFORE /{metric_id}
# ---------------------------------------------------------------------------


@router.get("/v1/definitions", response_model=DefinitionsResponse)
async def list_definitions(
    conn: Any = Depends(get_db),
    ctx: AccessContext = Depends(get_ctx),
    q: Optional[str] = None,
    family: Optional[str] = None,
) -> DefinitionsResponse:
    reg = _require_registry()
    open_ids = await _open_issue_ids_by_metric(conn)
    entries = _filter(_entries_from_registry(reg, {k: len(v) for k, v in open_ids.items()}), q, family)
    run = await _latest_completed_build_run(conn)
    result = run["result"] if run else None
    test_ex = _test_excluded(result)
    slots: dict[str, Any] = {k: None for k in SENTENCE_SLOT_IDS}
    slots["metric-count"] = len(entries)
    slots["test-excluded-specialist"] = test_ex.get("specialist")
    slots["test-excluded-hubs"] = test_ex.get("hubs")
    if result:
        recon = result.get("reconciliation") or {}
        diff = next((c for c in (recon.get("cells") or []) if isinstance(c, dict) and c.get("agree") is False), None)
        if diff:
            slots["diff-week"] = recon.get("week")
            slots["diff-metric"] = diff.get("metric")
            slots["diff-dimension"] = diff.get("city")
            slots["app-value"] = _num(diff.get("app"))
            slots["sheet-value"] = _num(diff.get("sheet"))
            ids = open_ids.get(str(diff.get("metric")), [])
            slots["open-issue-ref"] = f"#{ids[0]}" if ids else None
    restatements = await _restatements(conn)
    if restatements:
        slots["restatement-date"] = restatements[0].restated_on.isoformat()
        slots["restatement-rule"] = restatements[0].rule_ref
    return DefinitionsResponse(
        entries=entries,
        sentence_slots=slots,
        as_of=(run["ended_at"] if run and run["ended_at"] else _registry_as_of(reg)),
        test_excluded={k: v for k, v in test_ex.items() if v is not None},
    )


def _test_excluded(result: Optional[dict[str, Any]]) -> dict[str, Optional[int]]:
    """Live counts from the fact build (R42); absent → None, never a probe figure."""
    te = (result or {}).get("test_excluded") or {}

    def _int(v: Any) -> Optional[int]:
        try:
            return None if v is None else int(v)
        except (TypeError, ValueError):
            return None

    return {"specialist": _int(te.get("specialist")), "hubs": _int(te.get("hubs"))}


@router.get("/v1/definitions/reconciliation", response_model=ReconciliationResponse)
async def get_reconciliation(
    conn: Any = Depends(get_db),
    ctx: AccessContext = Depends(get_ctx),
    weeks: int = Query(8, ge=1, le=52),
) -> ReconciliationResponse:
    run = await _latest_completed_build_run(conn)
    result = run["result"] if run else None
    open_issues = await _open_issues(conn)
    open_ids: dict[str, list[int]] = {}
    for i in open_issues:
        open_ids.setdefault(i.metric_id, []).append(i.issue_id)
    week_list = _trailing_iso_weeks(weeks)
    blocked: list[str] = []
    if run is None:
        blocked.append("specialist_wbr.build_run: no completed run readable")
    elif not result:
        blocked.append(f"specialist_wbr.build_run run {run['run_id']}: reconciliation_result is null")
    else:
        recon = result.get("reconciliation") or {}
        if recon.get("status") != "computed":
            blocked.append(f"W3 reconcile: {recon.get('reason') or 'not-computed'}")
    return ReconciliationResponse(
        rows=_rows_from_result(result, week_list, open_ids),
        open_issues=[
            i.model_copy(update={"guard_state": _metric_guard_state(result, i.metric_id)}) for i in open_issues
        ],
        guards=_guards(result, run["ended_at"] if run else None),
        restatements=await _restatements(conn),
        # No succeeded run -> as_of is ABSENT, never a fabricated now() (C3).
        as_of=(run["ended_at"] if run and run["ended_at"] else None),
        blocked_on=blocked,
    )


def _csv_line(values: list[Any]) -> str:
    buf = io.StringIO()
    csv.writer(buf, quoting=csv.QUOTE_MINIMAL, lineterminator="").writerow(values)
    return buf.getvalue()


@router.get("/v1/definitions/export.csv")
async def export_definitions_csv(
    conn: Any = Depends(get_db),
    ctx: AccessContext = Depends(get_ctx),
    q: Optional[str] = None,
    family: Optional[str] = None,
) -> StreamingResponse:
    reg = _require_registry()  # 503 STOP if absent — never the hand-kept R list (lld §6)
    open_ids = await _open_issue_ids_by_metric(conn)
    entries = _filter(_entries_from_registry(reg, {k: len(v) for k, v in open_ids.items()}), q, family)
    run = await _latest_completed_build_run(conn)
    as_of = run["ended_at"] if run and run["ended_at"] else _registry_as_of(reg)
    test_ex = _test_excluded(run["result"] if run else None)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    em = test_ex["specialist"] if test_ex["specialist"] is not None else "—"
    hb = test_ex["hubs"] if test_ex["hubs"] is not None else "—"
    header1 = (
        f"# generated_from=src/lib/wbr_metrics/registry.py"
        f" as_of={as_of.isoformat() if as_of else 'absent'}"
        f" metric_count={len(entries)} test_excluded={em}e/{hb}h"
    )
    lines = [header1, ",".join(_CSV_COLS)]
    for e in entries:
        lines.append(
            _csv_line(
                [
                    e.metric_id,
                    e.display_name,
                    e.family,
                    e.display_order,
                    e.rule,
                    e.numerator,
                    e.denominator,
                    e.exclusions,
                    e.sql_literal,
                    ";".join(e.source_tables),
                    ";".join(e.grains),
                    ";".join(e.dimensions),
                    ";".join(e.divergences),
                    e.unit,
                    e.precision,
                    DEFINITION_STATE[e.state_code],
                ]
            )
        )
    body = "\r\n".join(lines) + "\r\n"
    # GOV-1 / PUB-1 — one rbac.access_log row per download (same columns as auth_gate.log_access).
    # Best-effort: a failed audit insert must not 500 the CSV, and never invents rows.
    try:
        await conn.execute(
            """
            INSERT INTO rbac.access_log (email, resolved_tier, service, endpoint, method, status_code, pii_revealed, notes)
            VALUES ($1, $2, 'specialist_360', '/v1/definitions/export.csv', 'GET', 200, FALSE, $3)
            """,
            ctx.email,
            ctx.tier,
            f"definitions.export.csv:n={len(entries)}",
        )
    except Exception as exc:
        log.warning("definitions.access_log_failed", extra={"error": str(exc)[:300]})
    return StreamingResponse(
        iter([body]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="definitions_{ts}.csv"',
            "X-Row-Count": str(len(entries)),
            "Cache-Control": "no-store",
        },
    )


@router.get("/v1/definitions/{metric_id}", response_model=DefinitionEntry)
async def get_definition(
    metric_id: str,
    conn: Any = Depends(get_db),
    ctx: AccessContext = Depends(get_ctx),
) -> DefinitionEntry:
    reg = _require_registry()
    open_ids = await _open_issue_ids_by_metric(conn)
    for e in _entries_from_registry(reg, {k: len(v) for k, v in open_ids.items()}):
        if e.metric_id == metric_id:
            return e
    raise HTTPException(status_code=404, detail=f"unknown metric id: {metric_id}")


# ---------------------------------------------------------------------------
# Writes — the issue attribute only, append-only (E5)
# ---------------------------------------------------------------------------


@router.post("/v1/definitions/{metric_id}/issues", response_model=OpenIssueResponse, status_code=201)
async def open_issue(
    metric_id: str,
    body: OpenIssueBody,
    conn: Any = Depends(get_db),
    ctx: AccessContext = Depends(get_ctx),
) -> OpenIssueResponse:
    reg = _require_registry()  # metric_id must resolve in the registry (C4a); absent → 503
    if not any(e.metric_id == metric_id for e in _entries_from_registry(reg, {})):
        raise HTTPException(status_code=404, detail=f"unknown metric id: {metric_id}")
    row = await conn.fetchrow(
        """
        INSERT INTO specialist_wbr.metric_issue (metric_id, kind, description, actor_email)
        VALUES ($1, 'open', $2, $3)
        RETURNING issue_id, occurred_at
        """,
        metric_id,
        body.description,
        ctx.email,
    )
    return OpenIssueResponse(
        issue_id=int(row["issue_id"]), metric_id=metric_id, opened_at=row["occurred_at"], opened_by=ctx.email
    )


@router.post("/v1/definitions/issues/{issue_id}/close", response_model=CloseIssueResponse)
async def close_issue(
    issue_id: int,
    conn: Any = Depends(get_db),
    ctx: AccessContext = Depends(get_ctx),
) -> CloseIssueResponse:
    current = await conn.fetchrow(
        """
        SELECT o.issue_id, o.metric_id, o.description,
               CASE WHEN c.issue_id IS NULL THEN 'open' ELSE 'close' END AS kind
          FROM specialist_wbr.metric_issue o
          LEFT JOIN specialist_wbr.metric_issue c
            ON c.supersedes_id = o.issue_id AND c.kind = 'close'
         WHERE o.issue_id = $1 AND o.kind = 'open'
        """,
        issue_id,
    )
    if current is None:
        raise HTTPException(status_code=404, detail=f"unknown issue id: {issue_id}")
    if current["kind"] == "close":
        raise HTTPException(status_code=409, detail=ISSUE_ALREADY_CLOSED_DETAIL)
    run = await _latest_completed_build_run(conn)
    guard = _metric_guard_state(run["result"] if run else None, current["metric_id"])
    if guard != "green":
        raise HTTPException(status_code=409, detail=GUARD_RED_DETAIL)
    # Append the close event; the open row is never UPDATEd (E5).
    row = await conn.fetchrow(
        """
        INSERT INTO specialist_wbr.metric_issue (metric_id, kind, description, actor_email, guard_state_at_event, supersedes_id)
        VALUES ($1, 'close', $2, $3, 'green', $4)
        RETURNING occurred_at
        """,
        current["metric_id"],
        current["description"],
        ctx.email,
        int(current["issue_id"]),
    )
    return CloseIssueResponse(issue_id=issue_id, closed_at=row["occurred_at"], closed_by=ctx.email, guard_state="green")
