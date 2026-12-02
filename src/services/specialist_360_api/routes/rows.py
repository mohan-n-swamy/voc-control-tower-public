"""V2-RAW — the single raw-rows surface over specialist_wbr.order_fact (spec 217, pack V2-RAW).

GET /v1/rows              (C2) rows + context echo + saved-filter registry + counts
GET /v1/rows/export.csv   (C5) CSV twin over the SAME where builder; export-logged
POST /v1/rows/export-log  (C6) client PNG export logged with purpose

Rules this module makes structural (hld §2/§3, lld §3–§8):
- ONE where builder (`_rows_where`) feeds the list, the count and the CSV — the
  count and the list cannot diverge.
- The only source table named here is `specialist_wbr.order_fact` (plus the build_run
  envelope source, specialist_wbr.build_run, and the two audit sinks). No fallback to
  the scorecard, survey, penalty or customer-360 sources — ever (R4).
- The fact table absent → 503 "fact table not built", never an empty 200 (lld §6).
- A signal whose feed is not wired (hematoma before MEA-4, DV reschedules before
  MEA-6) → 503 needs_live_wire, never an empty list that reads as "no events".
- Test-entity exclusion is NOT here — it happens once at the fact build (R42).
- The endpoint returns `patient_number_masked` only; no unmasked patient contact
  field exists on the wire (GOV-2).
- Tier floor 0 (lld §4 route table: "0 masked"). Scope is a WHERE predicate here,
  not a grant check — the row surface is masked by construction. Reveal keeps its
  own tier gate on the existing reveal path.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from src.lib.wbr_metrics.timebase import ist_today
from src.lib.wbr_metrics.wire import dv_covered_predicate
from src.services.specialist_360_api.ctx import get_ctx
from src.services.specialist_360_api.deps import get_db
from src.services.specialist_360_api.schemas_rows import (
    DegradedInfo,
    EnrichedRow,
    ExportLogBody,
    RowContext,
    RowsResponse,
    SavedFilter,
)
from src.shared.auth_gate import AccessContext

router = APIRouter(tags=["rows"])

FACT_TABLE = "specialist_wbr.order_fact"
FACT_ABSENT_DETAIL = "fact table not built — specialist_wbr.order_fact absent; run the MEA-1 build"
PERIOD_FLOOR = date(2026, 1, 1)
SERVICE = "specialist-360-api"
EXPORT_PURPOSES = ("capacity review", "grievance", "audit")

# E1a place 33 (export) codes — specialist_wbr.state_code band 33
EXPORT_REQUESTED = 3310
EXPORT_DENIED = 3340
EXPORT_COMPLETED = 3350

# E1a place 30 (fact row) codes → alias. Frontend maps code → alias, never the reverse.
ROW_STATE: dict[int, str] = {
    3010: "Provisional",
    3020: "Active",
    3030: "Inactive",
    3040: "Suspended",
    3050: "Archived",
    3060: "Superseded",
    3070: "Purged",
}

_SIDE = Literal["numerator", "denominator"]
_PERIOD_TYPES = ("week", "month", "trainer_incentive", "custom", "rolling")

_ALLOWED_SORT: dict[str, str] = {  # whitelist — never interpolate raw sort strings
    "e_date_desc": "f.e_date DESC, f.request_id, f.specialist_id",
    "e_date_asc": "f.e_date ASC, f.request_id, f.specialist_id",
    "nps_asc": "f.nps ASC NULLS LAST, f.e_date DESC, f.request_id, f.specialist_id",
    "created_desc": "f.created_at DESC, f.request_id, f.specialist_id",
}

# MEA-8 landed: the per-metric fact predicates and aliases moved verbatim into
# src/lib/wbr_metrics/registry.py (the single source — METRIC-REGISTRY rules,
# pack lld §2.1 + slice lld §8). One dict, never scattered per column. Unknown
# metric_id → 422, never a catch-all. Local aliases kept so call sites and
# tests read unchanged.
from src.lib.wbr_metrics.registry import (  # noqa: E402
    FACT_COMPLETED as _COMPLETED,  # noqa: F401 - retained compatibility alias
)
from src.lib.wbr_metrics.registry import (
    FACT_NEITHER as _NEITHER,
)
from src.lib.wbr_metrics.registry import (
    FACT_PREDICATES as _METRICS,
)
from src.lib.wbr_metrics.registry import (
    METRIC_ALIASES as _METRIC_ALIASES,
)

# Saved-filter registry — server-owned (lld §4); the client never hard-codes the chips.
_SAVED_FILTERS: dict[str, dict[str, Any]] = {
    "painful_pricks": {"label": "Painful pricks", "sql": "f.is_painful IS TRUE"},
    "nps_lte3": {"label": "NPS ≤ 3", "sql": "f.nps_lte3 IS TRUE"},
    "more_than_two": {"label": "MoreThanTwo", "sql": "f.is_mpp IS TRUE"},
    "hematoma": {"label": "Hematoma", "sql": "f.is_hematoma IS TRUE", "wire": "hematoma_wire_state"},
    "grooming": {"label": "Grooming violations", "sql": "f.grooming_violation_count > 0"},
    "dv_reschedules": {"label": "DV reschedules", "sql": "f.is_dv_reschedule IS TRUE", "wire": "dv_resch_wire_state"},
}

# Closed filter vocabulary (lld §3). Unknown key → 422. Two keys have no fact
# column yet and 422 with the reason rather than silently matching nothing.
DRILL_KEYS = (
    "city",
    "channel",
    "collection_type",
    "hub_id",
    "specialist_id",
    "cohort_id",
    "age_segment",
    "collection_mode",
    "min_draws",
)
_NO_COLUMN_KEYS = {
    "collection_mode": "collection_mode is not a column of specialist_wbr.order_fact (registry follow-up)",
    "min_draws": "min_draws is an aggregate predicate, not a row column of specialist_wbr.order_fact",
}
_AGE_SEGMENT_ALIASES = {"pediatric": "paediatric", "normal": "neither"}  # R-8 input hardening
_AGE_SEGMENT_SQL = {
    "paediatric": "f.is_paediatric IS TRUE",
    "geriatric": "f.is_geriatric IS TRUE",
    "neither": _NEITHER,
}

# Column order = the wire type order (lld §5). LOCKED: identifier block first,
# patient_number_masked last. Changing it is a spec change, not a refactor.
CSV_COLUMNS: tuple[str, ...] = (
    "request_id",
    "alnum_request_id",
    "created_at",
    "completed_at",
    "e_date",
    "specialist_id",
    "emp_id",
    "name",
    "tenure_months",
    "doj",
    "hub_id",
    "hub_name",
    "city",
    "channel",
    "collection_type",
    "hmo_name",
    "hmo_emp_id",
    "area_manager_name",
    "area_manager_emp_id",
    "nps",
    "needle_prick_experience",
    "prick_count",
    "is_painful",
    "is_mpp",
    "nps_lte3",
    "is_hematoma",
    "feedback_comment",
    "patient_age",
    "patient_age_min",
    "patient_age_max",
    "age_segment",
    "is_paediatric",
    "is_geriatric",
    "grooming_violation_count",
    "penalty_issue_type",
    "voc_case_id",
    "case_status",
    "cohort_name",
    "wave",
    "trained_at",
    "in_cohort_at_event_time",
    "patient_number_masked",
)
_SELECT_COLUMNS = ", ".join(f"f.{c}" for c in CSV_COLUMNS) + ", f.state_code"


@dataclass
class RowsParams:
    metric_id: str
    metric: dict[str, Any]
    side: str
    scope: str
    period_type: str
    period_start: date
    period_end: date  # exclusive
    period_days: Optional[int]
    filters_raw: str
    filters: dict[str, list[str]]
    saved_filter: Optional[str]
    q: Optional[str]
    sort: str
    include_superseded: bool
    rate: Optional[str] = None
    where_sql: str = ""
    where_args: list[Any] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Parsing                                                                       #
# --------------------------------------------------------------------------- #


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    try:
        return row[key]
    except (KeyError, TypeError, IndexError):
        if isinstance(row, dict):
            return row.get(key, default)
        return getattr(row, key, default)


def _resolve_metric(metric_id: str) -> tuple[str, dict[str, Any]]:
    mid = _METRIC_ALIASES.get(metric_id, metric_id)
    metric = _METRICS.get(mid)
    if metric is None:
        raise HTTPException(status_code=422, detail=f"unknown metric: {metric_id!r}")
    if metric.get("no_fact_predicate"):
        # The registry exists (MEA-8) but this metric has no fact-row predicate:
        # its numerator is the VOC team's vetted complaints (registry Family E,
        # METRIC-REGISTRY.md:634), never approximated from survey rows here.
        raise HTTPException(
            status_code=503,
            detail={
                "reason": "needs_live_wire",
                "message": f"{mid} has no fact-row predicate — {metric['no_fact_predicate']}",
                "blocked_on": [metric["no_fact_predicate"]],
            },
        )
    return mid, metric


def _add_month(d: date) -> date:
    return date(d.year + (d.month // 12), d.month % 12 + 1, 1)


def _period_window(
    period_type: str, period_start: Optional[date], period_end: Optional[date], period_days: Optional[int]
) -> tuple[date, date, Optional[int]]:
    if period_type not in _PERIOD_TYPES:
        raise HTTPException(status_code=422, detail=f"period_type must be one of {list(_PERIOD_TYPES)}")
    if period_type == "rolling":
        days = period_days or 90
        if days <= 0 or days > 366:
            raise HTTPException(status_code=422, detail="period_days must be between 1 and 366")
        today = ist_today()
        start, end = today - timedelta(days=days), today + timedelta(days=1)
    else:
        if period_start is None:
            raise HTTPException(status_code=422, detail="period_start is required")
        start = period_start
        if period_type == "month":
            end = _add_month(date(start.year, start.month, 1))
            start = date(start.year, start.month, 1)
        elif period_type == "week":
            end = start + timedelta(days=7)
        else:  # custom · trainer_incentive
            if period_end is None:
                raise HTTPException(status_code=422, detail=f"period_end is required for period_type={period_type}")
            end = period_end + timedelta(days=1)  # inclusive on the wire, exclusive in SQL
        days = None
    if start < PERIOD_FLOOR:
        raise HTTPException(status_code=422, detail="period_start must be >= 2026-01-01 (R5)")
    if end <= start:
        raise HTTPException(status_code=422, detail="period_end must be after period_start")
    return start, end, days


def _parse_filters(raw: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for token in (t for t in raw.split(";") if t.strip()):
        if "=" not in token:
            raise HTTPException(status_code=422, detail=f"bad filter token: {token!r}")
        key, value = token.split("=", 1)
        key = key.strip()
        if key not in DRILL_KEYS:
            raise HTTPException(status_code=422, detail=f"unknown filter key: {key!r}; allowed {list(DRILL_KEYS)}")
        if key in _NO_COLUMN_KEYS:
            raise HTTPException(status_code=422, detail=_NO_COLUMN_KEYS[key])
        values = [v.strip() for v in value.split(",") if v.strip()]
        if not values:
            raise HTTPException(status_code=422, detail=f"filter {key!r} has no value")
        out[key] = values
    return out


def _parse_params(
    *,
    metric_id: str,
    side: str,
    scope: str,
    period_type: str,
    period_start: Optional[date],
    period_end: Optional[date],
    period_days: Optional[int],
    filters: str,
    saved_filter: Optional[str],
    q: Optional[str],
    sort: str,
    include_superseded: int,
    rate: Optional[str],
) -> RowsParams:
    mid, metric = _resolve_metric(metric_id)
    if side not in ("numerator", "denominator"):
        raise HTTPException(status_code=422, detail="side must be numerator or denominator")
    if sort not in _ALLOWED_SORT:
        raise HTTPException(status_code=422, detail=f"unknown sort: {sort!r}; allowed {sorted(_ALLOWED_SORT)}")
    if saved_filter is not None:
        keys = list(dict.fromkeys(key.strip() for key in saved_filter.split(",")))
        if any(key not in _SAVED_FILTERS for key in keys):
            raise HTTPException(
                status_code=422, detail=f"unknown saved_filter: {saved_filter!r}; allowed {sorted(_SAVED_FILTERS)}"
            )
        saved_filter = ",".join(keys)
    if scope.startswith("hmo:"):
        try:
            int(scope.split(":", 1)[1])
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="invalid hmo scope — expected hmo:{specialist_id}") from exc
    start, end, days = _period_window(period_type, period_start, period_end, period_days)
    p = RowsParams(
        metric_id=mid,
        metric=metric,
        side=side,
        scope=scope,
        period_type=period_type,
        period_start=start,
        period_end=end,
        period_days=days,
        filters_raw=filters,
        filters=_parse_filters(filters),
        saved_filter=saved_filter,
        q=(q or "").strip() or None,
        sort=sort,
        include_superseded=bool(include_superseded),
        rate=rate,
    )
    p.where_sql, p.where_args = _rows_where(p)
    return p


# --------------------------------------------------------------------------- #
# The ONE where builder                                                         #
# --------------------------------------------------------------------------- #


def _rows_where(p: RowsParams) -> tuple[str, list[Any]]:
    """Base predicate shared by list, count, both side counts and the CSV.

    Deliberately absent: is_test (R42 — exclusion is at the fact build). The
    side predicate is appended by `_side_sql` so numerator and denominator counts
    are the same WHERE with one extra term.
    """
    args: list[Any] = [p.period_start, p.period_end]
    clauses = ["f.e_date >= $1", "f.e_date < $2"]
    # scope (R34): national · {city_code} · hmo:{specialist_id} (At-Home only, R40)
    if p.scope != "national":
        if p.scope.startswith("hmo:"):
            args.append(int(p.scope.split(":", 1)[1]))
            clauses.append(f"f.hmo_specialist_id = ${len(args)}")
        else:
            args.append(p.scope.upper())
            clauses.append(f"UPPER(f.city) = ${len(args)}")
    # metric-level "both sides" restriction (age-segment variants)
    if p.metric.get("both"):
        clauses.append(p.metric["both"])
    # saved filter (registry predicate)
    for key in p.saved_filter.split(",") if p.saved_filter else []:
        clauses.append(_SAVED_FILTERS[key]["sql"])
    # serialized filters (lld §3): OR within a key, AND across keys
    for key, values in p.filters.items():
        if key == "age_segment":
            segs = []
            for v in values:
                seg = _AGE_SEGMENT_ALIASES.get(v.lower(), v.lower())
                if seg not in _AGE_SEGMENT_SQL:
                    raise HTTPException(
                        status_code=422,
                        detail=f"age_segment must be one of paediatric, geriatric, neither (aliases pediatric, normal); got {v!r}",
                    )
                segs.append(f"({_AGE_SEGMENT_SQL[seg]})")
            clauses.append("(" + " OR ".join(segs) + ")")
        elif key in ("hub_id", "specialist_id", "cohort_id"):
            try:
                ints = [int(v) for v in values]
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=f"filter {key!r} expects integers") from exc
            args.append(ints)
            clauses.append(f"f.{key} = ANY(${len(args)}::bigint[])")
        elif key == "city":
            args.append([v.upper() for v in values])
            clauses.append(f"UPPER(f.city) = ANY(${len(args)}::text[])")
        else:  # channel · collection_type
            args.append(values)
            clauses.append(f"f.{key} = ANY(${len(args)}::text[])")
    # free text
    if p.q:
        args.append(f"%{p.q}%")
        n = len(args)
        clauses.append(
            f"(f.request_id ILIKE ${n} OR f.alnum_request_id ILIKE ${n} OR f.emp_id ILIKE ${n} OR f.name ILIKE ${n})"
        )
    # state: 3070 never; 3060 only on request
    clauses.append("f.state_code <> 3070")
    if not p.include_superseded:
        clauses.append("f.state_code <> 3060")
    return " AND ".join(clauses), args


def _side_sql(p: RowsParams, side: str) -> str:
    return p.metric["num"] if side == "numerator" else p.metric["den"]


def _list_sql(p: RowsParams) -> str:
    return (
        f"SELECT {_SELECT_COLUMNS} FROM {FACT_TABLE} f "
        f"WHERE {p.where_sql} AND ({_side_sql(p, p.side)}) "
        f"ORDER BY {_ALLOWED_SORT[p.sort]}"
    )


def _count_sql(p: RowsParams, side: str) -> str:
    return f"SELECT count(*) FROM {FACT_TABLE} f WHERE {p.where_sql} AND ({_side_sql(p, side)})"


# --------------------------------------------------------------------------- #
# Envelope helpers                                                              #
# --------------------------------------------------------------------------- #


async def _require_fact_table(conn: Any) -> None:
    exists = await conn.fetchval(f"SELECT to_regclass('{FACT_TABLE}') IS NOT NULL")
    if not exists:
        raise HTTPException(status_code=503, detail=FACT_ABSENT_DETAIL)


async def _require_wire(conn: Any, wire_column: Optional[str], what: str) -> None:
    """503 needs_live_wire when the signal's feed has not landed (MEA-4 / MEA-6)."""
    if not wire_column:
        return
    live = await conn.fetchval(f"SELECT EXISTS (SELECT 1 FROM {FACT_TABLE} f WHERE f.{wire_column} = 'live')")
    if not live:
        raise HTTPException(
            status_code=503,
            detail={
                "reason": "needs_live_wire",
                "message": f"{what} has no live source column yet ({wire_column} = needs_live_wire on every row)",
                "blocked_on": [f"specialist_wbr.order_fact.{wire_column}"],
            },
        )


async def _build_meta(conn: Any) -> tuple[Optional[datetime], dict[str, int]]:
    """as_of + test-excluded counts from the newest succeeded build run.

    Column set mirrors people_api/routes_shell.py after b5692dbc (ended_at, status,
    state_code) — build_run has no finished_at.
    """
    row = await conn.fetchrow(
        """
        SELECT ended_at, reconciliation_result
          FROM specialist_wbr.build_run
         WHERE status = 'succeeded' AND state_code = 3120
         ORDER BY ended_at DESC
         LIMIT 1
        """
    )
    if row is None:
        return None, {"specialist": 0, "hubs": 0}
    rr = _row_get(row, "reconciliation_result") or {}
    if isinstance(rr, str):
        try:
            rr = json.loads(rr)
        except ValueError:
            rr = {}
    te = rr.get("test_excluded") if isinstance(rr, dict) else None
    te = te if isinstance(te, dict) else {}
    return _row_get(row, "ended_at"), {"specialist": int(te.get("specialist") or 0), "hubs": int(te.get("hubs") or 0)}


async def _partition_states(conn: Any, p: RowsParams) -> dict[int, list[date]]:
    rows = await conn.fetch(
        f"SELECT f.state_code, MIN(f.partition_month) AS partition_month FROM {FACT_TABLE} f "
        "WHERE f.e_date >= $1 AND f.e_date < $2 GROUP BY f.state_code, f.partition_month",
        p.period_start,
        p.period_end,
    )
    out: dict[int, list[date]] = {}
    for r in rows:
        out.setdefault(int(_row_get(r, "state_code")), []).append(_row_get(r, "partition_month"))
    return out


def _scope_label(scope: str) -> str:
    if scope == "national":
        return "National"
    if scope.startswith("hmo:"):
        return f"HMO {scope.split(':', 1)[1]}"
    return scope.upper()


def _period_label(p: RowsParams) -> str:
    if p.period_type == "month":
        return p.period_start.strftime("%b %Y")
    if p.period_type == "week":
        return f"Week of {p.period_start.isoformat()}"
    if p.period_type == "rolling":
        return f"last {p.period_days} days"
    last = p.period_end - timedelta(days=1)
    return f"{p.period_start.isoformat()} to {last.isoformat()}"


def _wire_state(p: RowsParams, key: str) -> str:
    return "needs_live_wire" if _SAVED_FILTERS[key].get("wire") else "live"


def _context(
    p: RowsParams,
    *,
    as_of: Optional[datetime],
    test_excluded: dict[str, int],
    num_n: int,
    den_n: int,
    provisional: bool,
) -> RowContext:
    side_n = num_n if p.side == "numerator" else den_n
    period_label = _period_label(p)
    scope_label = _scope_label(p.scope)
    slots = {
        "scope-label": scope_label,
        "period-label": period_label,
        "metric-label": p.metric["label"],
        "rate": p.rate,  # echoed from the caller, never recomputed (hld §2)
        "numerator-n": num_n,
        "numerator-phrase": p.metric["num_phrase"],
        "denominator-n": den_n,
        "denominator-phrase": p.metric["den_phrase"],
        "side": p.side,
        "side-n": side_n,
        "as-of": as_of.isoformat() if as_of else None,
    }
    return RowContext(
        metric_id=p.metric_id,
        metric_label=p.metric["label"],
        definition_url=f"#definitions:{p.metric_id}",
        side=p.side,  # type: ignore[arg-type]
        scope=p.scope,
        scope_label=scope_label,
        period_type=p.period_type,
        period_start=p.period_start,
        period_end=p.period_end - timedelta(days=1),
        period_label=period_label,
        filters_applied={k: ",".join(v) for k, v in p.filters.items()},
        saved_filter=p.saved_filter,
        is_provisional=provisional,
        as_of=as_of,
        test_excluded=test_excluded,
        sentence_slots=slots,
        numerator_n=num_n,
        denominator_n=den_n,
    )


async def _saved_filter_registry(conn: Any) -> list[SavedFilter]:
    # Wire states are DERIVED, never asserted: a filter with a wire column is live
    # exactly when its column says so. The old static form claimed needs_live_wire
    # forever — false the day MEA-4's wire landed (the route stopped 503ing).
    live_cols: dict[str, bool] = {}
    for col in {saved_filter["wire"] for saved_filter in _SAVED_FILTERS.values() if saved_filter.get("wire")}:
        live_cols[col] = bool(
            await conn.fetchval(f"SELECT EXISTS (SELECT 1 FROM {FACT_TABLE} f WHERE f.{col} = 'live')")
        )
    out = []
    for key, saved_filter in _SAVED_FILTERS.items():
        wire = "live" if (not saved_filter.get("wire") or live_cols.get(saved_filter["wire"])) else "needs_live_wire"
        out.append(
            SavedFilter(
                key=key,
                label=saved_filter["label"],
                wire_state=wire,  # type: ignore[arg-type]
                reason=(
                    f"feed not landed — {saved_filter['wire']} is needs_live_wire; the route 503s until it lands"
                    if wire == "needs_live_wire"
                    else None
                ),
            )
        )
    return out


def _row_model(r: Any) -> EnrichedRow:
    d = {c: _row_get(r, c) for c in CSV_COLUMNS}
    code = int(_row_get(r, "state_code") or 3020)
    d["row_state_code"] = code
    d["row_state_alias"] = ROW_STATE.get(code, str(code))
    return EnrichedRow(**d)


def _params_dep(
    metric_id: str = Query(..., description="registry id of the aggregate opened FROM"),
    side: str = Query(...),
    scope: str = Query("national"),
    period_type: str = Query("month"),
    period_start: Optional[date] = Query(None),
    period_end: Optional[date] = Query(None),
    period_days: Optional[int] = Query(None),
    filters: str = Query(""),
    saved_filter: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    sort: str = Query("e_date_desc"),
    include_superseded: int = Query(0),
    rate: Optional[str] = Query(None, description="the caller's displayed rate, echoed only"),
) -> RowsParams:
    return _parse_params(
        metric_id=metric_id,
        side=side,
        scope=scope,
        period_type=period_type,
        period_start=period_start,
        period_end=period_end,
        period_days=period_days,
        filters=filters,
        saved_filter=saved_filter,
        q=q,
        sort=sort,
        include_superseded=include_superseded,
        rate=rate,
    )


async def _require_known_scope(conn: Any, scope: str) -> None:
    """422 an unknown scope instead of serving it as zero rows.

    `metric_id` is a closed vocabulary and answers `unknown metric: 'x'` with a
    422. `scope` was open: `_rows_where` turns anything that is not `national`
    or `hmo:<id>` into `UPPER(f.city) = <input>`, so an unrecognised place
    matched nothing and this screen returned 200 with 0 rows over a period
    holding 96,949 completed orders (observed on prod 2026-08-31 for
    `BENGALURU`, `all` and `zzznotacity`; `national` -> 96,949, `BLR` -> 55,570).

    That is exactly the false zero this screen exists to prevent: "0 rows" reads
    as "there were no such orders", when it means "you named a place I do not
    know". `BENGALURU` is the trap — it is the city NAME; the code is `BLR`.

    Validated against the FACT TABLE, deliberately, and not against the separate
    city reference table: the single-table guard
    (test_single_table_guard_rows_py_names_no_other_source_table)
    keeps this module reading one source so a disputed number has exactly one
    provenance. It is also the right vocabulary for this screen — a city with no
    rows in the fact table has no number here to check.
    """
    if scope == "national":
        return
    if scope.startswith("hmo:"):
        # An hmo id arrives from the shell, never typed: validate the shape, not
        # the id's existence.
        if not scope.split(":", 1)[1].isdigit():
            raise HTTPException(
                status_code=422,
                detail=f"malformed hmo scope: {scope!r} — expected 'hmo:<specialist_id>'",
            )
        return
    known = await conn.fetchval(f"SELECT EXISTS (SELECT 1 FROM {FACT_TABLE} f WHERE UPPER(f.city) = $1)", scope.upper())
    if known:
        return
    # Only on the failure path — the happy path stays a single indexed probe.
    cities = await conn.fetch(f"SELECT DISTINCT f.city FROM {FACT_TABLE} f WHERE f.city IS NOT NULL ORDER BY 1")
    codes = sorted({r["city"] for r in cities})
    raise HTTPException(
        status_code=422,
        detail=(f"unknown scope: {scope!r} — expected 'national', 'hmo:<specialist_id>' " f"or a city code: {codes}"),
    )


async def _preflight(conn: Any, p: RowsParams) -> None:
    await _require_known_scope(conn, p.scope)
    await _require_fact_table(conn)
    await _require_wire(conn, p.metric.get("wire"), p.metric["label"])
    if p.metric_id == "vpp-per-1000-difficult-vein":
        dark = await conn.fetchval(
            f"SELECT EXISTS (SELECT 1 FROM {FACT_TABLE} f WHERE {p.where_sql} AND f.task_status=3) "
            f"AND NOT EXISTS (SELECT 1 FROM {FACT_TABLE} f WHERE {p.where_sql} AND {dv_covered_predicate('f')})",
            *p.where_args,
        )
        if dark:
            raise HTTPException(
                503,
                detail={
                    "reason": "needs_live_wire",
                    "message": "DV flag feed has no covered completed orders in this scope and period",
                },
            )
    for key in p.saved_filter.split(",") if p.saved_filter else []:
        await _require_wire(conn, _SAVED_FILTERS[key].get("wire"), _SAVED_FILTERS[key]["label"])


async def _envelope(
    conn: Any, p: RowsParams
) -> tuple[RowContext, Optional[DegradedInfo], Optional[str], Optional[str]]:
    as_of, test_excluded = await _build_meta(conn)
    num_n = int(await conn.fetchval(_count_sql(p, "numerator"), *p.where_args) or 0)
    den_n = int(await conn.fetchval(_count_sql(p, "denominator"), *p.where_args) or 0)
    states = await _partition_states(conn, p)
    provisional = 3010 in states or (as_of is not None and (p.period_end - as_of.date()).days > -7)
    degraded = None
    if 3040 in states:
        degraded = DegradedInfo(
            state_code=3040,
            state_alias=ROW_STATE[3040],
            message="build failed for a partition in range — rows incomplete",
            partitions=sorted({d for d in states[3040] if d}),
        )
    superseded_note = "rebuilt after source correction (E5)" if (p.include_superseded and 3060 in states) else None
    inactive_note = "superseded period pending rebuild" if 3030 in states else None
    return (
        _context(p, as_of=as_of, test_excluded=test_excluded, num_n=num_n, den_n=den_n, provisional=provisional),
        degraded,
        superseded_note,
        inactive_note,
    )


# --------------------------------------------------------------------------- #
# Routes                                                                        #
# --------------------------------------------------------------------------- #


@router.get("/v1/rows", response_model=RowsResponse, dependencies=[Depends(get_ctx)])
async def get_rows(
    p: RowsParams = Depends(_params_dep),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    conn: Any = Depends(get_db),
) -> RowsResponse:
    await _preflight(conn, p)
    context, degraded, superseded_note, inactive_note = await _envelope(conn, p)
    total = context.numerator_n if p.side == "numerator" else context.denominator_n
    n = len(p.where_args)
    rows = await conn.fetch(
        _list_sql(p) + f" LIMIT ${n + 1} OFFSET ${n + 2}",
        *p.where_args,
        page_size,
        (page - 1) * page_size,
    )
    return RowsResponse(
        context=context,
        rows=[_row_model(r) for r in rows],
        total_rows=total,
        page=page,
        page_size=page_size,
        saved_filters=await _saved_filter_registry(conn),
        degraded=degraded,
        superseded_note=superseded_note,
        inactive_note=inactive_note,
    )


# --------------------------------------------------------------------------- #
# Export logging (GOV-1 / PUB-1 / R37): rbac.access_log with purpose + export_log  #
# --------------------------------------------------------------------------- #


def _export_filters(p: RowsParams) -> dict[str, Any]:
    return {
        "metric_id": p.metric_id,
        "side": p.side,
        "scope": p.scope,
        "period_type": p.period_type,
        "period_start": p.period_start.isoformat(),
        "period_end": (p.period_end - timedelta(days=1)).isoformat(),
        "filters": p.filters_raw,
        "saved_filter": p.saved_filter,
        "q": p.q,
    }


async def _log_export(
    conn: Any,
    *,
    ctx: AccessContext,
    endpoint: str,
    method: str,
    purpose: Optional[str],
    report_id: str,
    fmt: str,
    filters: dict[str, Any],
    period: str,
    row_count: Optional[int],
    status_code: int,
    state_code: int,
    notes: str,
) -> None:
    await conn.execute(
        """
        INSERT INTO rbac.access_log
            (email, resolved_tier, service, endpoint, method, status_code, pii_revealed, notes, purpose)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
        """,
        ctx.email,
        ctx.tier,
        SERVICE,
        endpoint,
        method,
        status_code,
        False,
        notes,
        purpose,
    )
    await conn.execute(
        """
        INSERT INTO specialist_wbr.export_log
            (report_id, actor_email, resolved_tier, format, filters, period, row_count,
             pii_included, purpose, completed_at, state_code)
        VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7, $8, $9, $10, $11)
        """,
        report_id,
        ctx.email,
        ctx.tier,
        fmt,
        json.dumps(filters),
        period,
        row_count,
        False,
        purpose,
        datetime.now(timezone.utc) if state_code == EXPORT_COMPLETED else None,
        state_code,
    )


def _csv_cell(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    s = str(v)
    # formula-injection guard: a cell that starts with = + - @ is quoted with a leading '
    return "'" + s if s[:1] in ("=", "+", "-", "@") and not re.fullmatch(r"-?\d+(\.\d+)?", s) else s


def _csv_filename(p: RowsParams, stamp: datetime) -> str:
    end = (p.period_end - timedelta(days=1)).isoformat() if p.period_type != "rolling" else "open"
    return f"raw-rows_{p.metric_id}_{p.side}_{p.scope}_{p.period_start.isoformat()}_{end}_{stamp.strftime('%Y%m%dT%H%M%SZ')}.csv"


@router.get("/v1/rows/export.csv", dependencies=[Depends(get_ctx)])
async def get_rows_csv(
    p: RowsParams = Depends(_params_dep),
    purpose: Optional[str] = Query(None, description="capacity review | grievance | audit (R37 — required)"),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    selected_rows: Optional[str] = Query(None, max_length=60000),
) -> StreamingResponse:
    if purpose not in EXPORT_PURPOSES:
        raise HTTPException(
            status_code=422, detail=f"purpose is required for an export and must be one of {list(EXPORT_PURPOSES)}"
        )
    selected = None
    if selected_rows is not None:
        try:
            items = json.loads(selected_rows)
        except ValueError as exc:
            raise HTTPException(422, "selected_rows must be a JSON array") from exc
        if (
            not isinstance(items, list)
            or not 1 <= len(items) <= 200
            or any(
                not isinstance(item, dict)
                or set(item) != {"request_id", "specialist_id"}
                or not isinstance(item["request_id"], str)
                or not 1 <= len(item["request_id"]) <= 200
                or type(item["specialist_id"]) is not int
                or item["specialist_id"] <= 0
                for item in items
            )
        ):
            raise HTTPException(422, "selected_rows must contain 1 to 200 request_id/specialist_id pairs")
        selected = {(item["request_id"], item["specialist_id"]) for item in items}
    export_filters = {
        **_export_filters(p),
        "page": page,
        "page_size": page_size,
        "sort": p.sort,
        "selected_rows": [{"request_id": rid, "specialist_id": eid} for rid, eid in sorted(selected)]
        if selected is not None
        else None,
    }
    period = f"{p.period_type}:{p.period_start.isoformat()}..{(p.period_end - timedelta(days=1)).isoformat() if p.period_type != 'rolling' else 'open'}"
    try:
        await _preflight(conn, p)
        context, _degraded, _s, _i = await _envelope(conn, p)
    except HTTPException as exc:
        # a denial is logged, never silent (state 3340)
        await _log_export(
            conn,
            ctx=ctx,
            endpoint="/v1/rows/export.csv",
            method="GET",
            purpose=purpose,
            report_id="rows-export-csv",
            fmt="csv",
            filters=export_filters,
            period=period,
            row_count=None,
            status_code=exc.status_code,
            state_code=EXPORT_DENIED,
            notes=f"rows_csv denied {exc.status_code}: {str(exc.detail)[:160]}",
        )
        raise
    n = len(p.where_args)
    rows = await conn.fetch(
        _list_sql(p) + f" LIMIT ${n + 1} OFFSET ${n + 2}",
        *p.where_args,
        page_size,
        (page - 1) * page_size,
    )
    if selected is not None:
        rows = [row for row in rows if (_row_get(row, "request_id"), _row_get(row, "specialist_id")) in selected]

    buf = io.StringIO()
    w = csv.writer(buf)
    as_of_iso = context.as_of.isoformat() if context.as_of else "—"
    w.writerow(
        [
            f"# metric={p.metric_id} side={p.side} scope={p.scope} period={period} "
            f"filters={p.filters_raw} saved_filter={p.saved_filter or ''} as_of={as_of_iso} "
            f"test_excluded={context.test_excluded['specialist']}e/{context.test_excluded['hubs']}h"
        ]
    )
    w.writerow(CSV_COLUMNS)
    for r in rows:
        w.writerow([_csv_cell(_row_get(r, c)) for c in CSV_COLUMNS])

    await _log_export(
        conn,
        ctx=ctx,
        endpoint="/v1/rows/export.csv",
        method="GET",
        purpose=purpose,
        report_id="rows-export-csv",
        fmt="csv",
        filters=export_filters,
        period=period,
        row_count=len(rows),
        status_code=200,
        state_code=EXPORT_COMPLETED,
        notes=f"rows_csv metric={p.metric_id} side={p.side} scope={p.scope} period={period}"
        + f" page={page} page_size={page_size} selection={len(selected) if selected is not None else 'all_on_page'}",
    )
    stamp = datetime.now(timezone.utc)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{_csv_filename(p, stamp)}"',
            "X-Row-Count": str(len(rows)),
            "X-Truncated": "0",
            "Cache-Control": "no-store",
        },
    )


@router.post("/v1/rows/export-log", dependencies=[Depends(get_ctx)])
async def post_rows_export_log(
    body: ExportLogBody,
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, bool]:
    """The client-rendered PNG has no server byte stream; it is logged here (PUB-2, R37)."""
    await _log_export(
        conn,
        ctx=ctx,
        endpoint="/v1/rows/export-log",
        method="POST",
        purpose=body.purpose,
        report_id="rows-export-png",
        fmt="png",
        filters={"metric_id": body.metric_id, "side": body.side, "scope": body.scope, "filters": body.filters},
        period=body.period_label,
        row_count=None,
        status_code=200,
        state_code=EXPORT_COMPLETED,
        notes=f"rows_png metric={body.metric_id} side={body.side} scope={body.scope} period={body.period_label}",
    )
    return {"ok": True}
