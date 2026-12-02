"""voc_complaints_api — Golden Flow v2 read endpoints (spec 061).

GET /v1/metrics/golden-flow         — weekly/monthly golden-flow series
GET /v1/metrics/golden-flow/values  — distinct dimension_values (filter feed)

Source: golden_flow.rollup (mig 140), written solely by
src/workers/golden_flow_sync.py. Wide-format rows pivot here to one JSON
object per period:

  {"periods": [{"period_start": "2026-06-29", "provisional": true,
                "metrics": {"golden_pct": 84.1, "denominator": 21034, ...},
                "sample_sizes": {"golden_pct": 21034, "dpmo_g7": 1893, ...}}]}

provisional = period_start > (today − 7 days): report TAT ~6h + samples/lab same-day +
most NPS/complaints within a week, so a period ≥7d old is effectively final; GF5 renders
provisional periods dashed. Cutoff uses the UTC date — period_starts are IST dates, but the margin dwarfs the
5.5h offset, so no IST conversion here.

Auth: X-Internal-Key + M24 get_ctx (any tier — read endpoints). Reader role
voc_orchestrator (mig 140 grants SELECT on golden_flow.rollup).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from itertools import chain
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from prometheus_client import Counter, Histogram
from pydantic import BaseModel
from starlette.background import BackgroundTask

from src.lib.golden_flow_evidence import csv_chunks, csv_rows
from src.services.voc_complaints_api.deps import (
    get_ctx,
    pg_conn,
    require_internal_key,
)
from src.services.voc_complaints_api.schemas_s9 import DPMO_OPPORTUNITIES
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/v1/metrics", tags=["golden_flow"])
logger = logging.getLogger("voc-complaints-api.golden-flow")


# --------------------------------------------------------------------------- #
# Constants                                                                     #
# --------------------------------------------------------------------------- #

_ALLOWED_PERIOD_TYPES = ("week", "month")
_ALLOWED_DIMENSIONS = ("overall", "city", "channel")
# Mig 189 — collection-type scope. '_all_' = no filter (pre-189 rows). Values mirror the
# canonical collection_type map (docs/channel-source-classification.md, locked 2026-05-29).
_ALLOWED_COLLECTIONS = ("_all_", "At-Home", "In-Clinic", "Camps", "ServiceHub")
_ALL_COLLECTION_SENTINEL = "_all_"
_LAB_SIGNALS = ("late_arrival_lab", "lab_delay", "delivery_delay", "saved_by_lab", "timing_unknown", "mixed_delay")
_ALLOWED_FAILED_SIGNALS = _LAB_SIGNALS + ("g1", "g2", "g3", "g4", "g5", "g6", "g7", "g8", "milestone")
_OVERALL_SENTINEL = "_overall_"
_FAILED_CASES_HEADER = [
    "request_id",
    "alnum_request_id",
    "city",
    "channel",
    "completed_ist",
    "all_milestones",
    "g1",
    "g2",
    "g3",
    "g4",
    "g5",
    "g6",
    "g7",
    "g8",
    "fail_reasons",
    # Spec 063b (2026-07-28, mig 184) — drilldown context. collection_type is one of
    # At-Home | In-Clinic | Camps | ServiceHub. The three lab flags are TRI-STATE: true / false /
    # null, where null == "no lab data for this order" (no transaction_logs row), which is a
    # different fact from false ("this lab type was not involved"). NULL on rows computed
    # before the 063b backfill.
    "collection_type",
    "has_inhouse",
    "has_national_referral",
    "has_outsourced",
    *_LAB_SIGNALS,
]

# Spec 062 (2026-07-07, Mohan): report TAT is ~6h in most cases (not days), samples/lab
# settle same-day, and most NPS/complaints land within a week — so a period ≥7 days old is
# effectively final. Was 35 (assumed ~30d NPS/complaint settle); shortened to 7 so the current
# + immediately-prior period read provisional, older periods read final.
_PROVISIONAL_WINDOW_DAYS = 7
_DEFAULT_LOOKBACK_DAYS = 182  # ~26 weeks / 6 months
_MAX_SPAN_DAYS = 550  # backfill floor 2026-01-05 → bounded all-time pull


# --------------------------------------------------------------------------- #
# Metrics                                                                       #
# --------------------------------------------------------------------------- #

REQ_COUNTER = Counter(
    "voc_complaints_api_golden_flow_requests_total",
    "voc-complaints-api golden-flow request count by endpoint + status",
    ["endpoint", "status"],
)

REQ_LATENCY = Histogram(
    "voc_complaints_api_golden_flow_request_latency_seconds",
    "voc-complaints-api golden-flow request latency seconds by endpoint",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


# --------------------------------------------------------------------------- #
# Schemas (endpoint-private — see GF4 PLACEMENT note)                            #
# --------------------------------------------------------------------------- #


class GoldenFlowPeriod(BaseModel):
    period_start: date
    provisional: bool
    metrics: dict[str, Optional[float]]
    sample_sizes: dict[str, Optional[int]]
    # Spec 219: 'current' when every stored golden_count row of the period was computed under the
    # current Golden Flow rules (served from RULES_CURRENT_FROM), else 'previous' (until a backfill).
    rules: Optional[str] = None


class GoldenFlowResponse(BaseModel):
    period_type: str
    dimension: str
    dimension_value: str
    collection: str = "_all_"
    since: date
    until: date
    periods: list[GoldenFlowPeriod]
    period_count: int


class GoldenFlowValuesResponse(BaseModel):
    period_type: str
    dimension: str
    values: list[str]


# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


def _validate_period_type(period_type: str) -> str:
    if period_type not in _ALLOWED_PERIOD_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"period_type must be one of {_ALLOWED_PERIOD_TYPES} (got '{period_type}')",
        )
    return period_type


def _validate_dimension(dimension: str) -> str:
    if dimension not in _ALLOWED_DIMENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"dimension must be one of {_ALLOWED_DIMENSIONS} (got '{dimension}')",
        )
    return dimension


def _validate_collections(collection: str) -> list[str]:
    """Parse the comma-separated collection param into a validated, deduped list.

    '_all_' is only valid alone (it already means "no filter"). Order is normalised to
    _ALLOWED_COLLECTIONS order so equivalent selections cache/compare identically.
    """
    parts = [p.strip() for p in collection.split(",") if p.strip()]
    if not parts:
        parts = [_ALL_COLLECTION_SENTINEL]
    bad = [p for p in parts if p not in _ALLOWED_COLLECTIONS]
    if bad:
        raise HTTPException(
            status_code=400,
            detail=f"collection values must be among {_ALLOWED_COLLECTIONS} (got {bad})",
        )
    parts = [c for c in _ALLOWED_COLLECTIONS if c in set(parts)]
    if _ALL_COLLECTION_SENTINEL in parts and len(parts) > 1:
        raise HTTPException(
            status_code=400,
            detail="'_all_' cannot be combined with specific collection types",
        )
    return parts


# Multi-scope aggregation (2026-07-31): count metrics SUM across the selected scopes;
# these ratio keys are RECOMPUTED from the summed counts (a mean of ratios is wrong).
# per_1000_gX is derived from gX_count; the two keys below from their numerators.
_DERIVED_RATIOS = {
    "golden_pct": ("golden_count", 100.0),
    "response_rate_pct": ("nps_responses", 100.0),
}


def _sum_rows_across_scopes(rows: list[tuple]) -> list[tuple]:
    """Collapse (period_start, metric_key, value, sample) rows from N scopes into one series.

    Counts sum (None-safe: all-None stays None so 'metric absent' survives). golden_pct /
    response_rate_pct / per_1000_* are recomputed from the summed counts; sample_size for
    every key = the summed denominator of that period (same convention as the worker).
    """
    sums: dict[tuple, Optional[float]] = {}
    available: dict[tuple, int] = {}
    lab_metrics = {"late_arrival_lab_count", "saved_by_lab_count", "stage_drain_lab_delay", "stage_drain_delivery_delay", "stage_drain_timing_unknown", "stage_drain_mixed_delay"}
    for period_start, metric_key, metric_value, _sample in rows:
        k = (period_start, metric_key)
        if metric_value is not None:
            available[k] = available.get(k, 0) + 1
            sums[k] = (sums.get(k) or 0.0) + float(metric_value)
        else:
            sums.setdefault(k, None)
    periods = sorted({ps for (ps, _mk) in sums})
    out: list[tuple] = []
    for ps in periods:
        denom = sums.get((ps, "denominator"))
        for (ps2, mk), val in sums.items():
            if ps2 != ps:
                continue
            if mk in lab_metrics and available.get((ps, mk), 0) != available.get((ps, "denominator"), 0):
                val = None
            if mk in _DERIVED_RATIOS:
                num_key, scale = _DERIVED_RATIOS[mk]
                num = sums.get((ps, num_key))
                val = round(num / denom * scale, 2) if denom and num is not None else None
            elif mk.startswith("per_1000_"):
                num = sums.get((ps, f"{mk.removeprefix('per_1000_')}_count"))
                val = round(num / denom * 1000, 2) if denom and num is not None else None
            out.append((ps, mk, val, int(denom) if denom is not None else None))
    return out


_G_SIGNALS = tuple(f"g{i}" for i in range(1, 9))

# When the current Golden Flow rules went live: PR #287 served 2026-10-17 04:45 UTC (STATUS.md).
# Rows computed earlier use the previous arrival/logistics rules.
RULES_CURRENT_FROM = datetime(2026, 10, 17, 4, 45, tzinfo=timezone.utc)


def _add_unit_metrics(periods: list[GoldenFlowPeriod]) -> None:
    """Spec 219: every leak in two units, as SEPARATE keys — never one figure carrying both.

    pct_orders_gX = orders with the leak / orders x 100. dpmo_gX = defects x 1,000,000 /
    (orders x DPMO_OPPORTUNITIES), the repo DPMO the MBR and WBR pages use. dpmo_all = every leak.
    Derived from the counts AFTER any scope summing, so a multi-scope view is never a mean of ratios.
    """
    for p in periods:
        denom = p.metrics.get("denominator")
        sample = int(denom) if denom is not None else None
        total: Optional[float] = 0.0
        for g in _G_SIGNALS:
            count = p.metrics.get(f"{g}_count")
            known = bool(denom) and count is not None
            p.metrics[f"pct_orders_{g}"] = round(count / denom * 100, 2) if known else None
            p.metrics[f"dpmo_{g}"] = round(count * 1_000_000 / (denom * DPMO_OPPORTUNITIES), 1) if known else None
            p.sample_sizes[f"pct_orders_{g}"] = p.sample_sizes[f"dpmo_{g}"] = sample
            total = total + count if known and total is not None else None
        p.metrics["dpmo_all"] = round(total * 1_000_000 / (denom * DPMO_OPPORTUNITIES), 1) if total is not None else None
        p.sample_sizes["dpmo_all"] = sample
        # The divisor itself, so the UI's formula label cannot drift from the number it explains.
        p.metrics["dpmo_opportunities"] = float(DPMO_OPPORTUNITIES)
        p.sample_sizes["dpmo_opportunities"] = sample


def _rules_for(oldest_computed_at: Optional[datetime]) -> str:
    """'current' only when every golden_count row of the period was written under the current rules.
    No golden_count row means the current worker never computed the period, so it is 'previous'."""
    if oldest_computed_at is not None and oldest_computed_at >= RULES_CURRENT_FROM:
        return "current"
    return "previous"


_OLDEST_COMPUTED_SQL = """
    SELECT period_start, MIN(computed_at)
    FROM golden_flow.rollup
    WHERE period_type = %s
      AND collection_scope = ANY(%s)
      AND dimension = %s
      AND dimension_value = %s
      AND period_start >= %s
      AND period_start <= %s
      AND metric_key = 'golden_count'  -- rewritten by every run; dropped keys leave stale rows
    GROUP BY period_start
"""


def _validate_signal(signal: Optional[str]) -> Optional[str]:
    if signal is not None and signal not in _ALLOWED_FAILED_SIGNALS:
        raise HTTPException(
            status_code=400,
            detail=f"signal must be one of {_ALLOWED_FAILED_SIGNALS} (got '{signal}')",
        )
    return signal


def _resolve_dates(since: Optional[date], until: Optional[date]) -> tuple[date, date]:
    today = datetime.now(timezone.utc).date()
    if until is None:
        until = today
    if since is None:
        since = today - timedelta(days=_DEFAULT_LOOKBACK_DAYS)
    if since > until:
        raise HTTPException(status_code=400, detail=f"since ({since}) must be <= until ({until})")
    if (until - since).days > _MAX_SPAN_DAYS:
        raise HTTPException(
            status_code=400,
            detail=f"window span {(until - since).days}d exceeds MAX={_MAX_SPAN_DAYS}",
        )
    return since, until


def _period_end(period_start: date, period_type: str) -> date:
    """Exclusive end (first day AFTER the period): +7d for a week, +1 month for a month."""
    if period_type == "month":
        y, m = period_start.year, period_start.month
        return date(y + 1, 1, 1) if m == 12 else date(y, m + 1, 1)
    return period_start + timedelta(days=7)


def _pivot_periods(rows: list[tuple], period_type: str) -> list[GoldenFlowPeriod]:
    """rows = (period_start, metric_key, metric_value, sample_size), any order.

    provisional = the period's END is within _PROVISIONAL_WINDOW_DAYS of today, i.e. any day of
    the period is still settling. Comparing period-END (not period-START) fixes months: a month
    whose 1st is >7d ago but is still the CURRENT month must read provisional (adversary #3, spec
    062). For weeks the two are equivalent since a week spans exactly the window.
    """
    today = datetime.now(timezone.utc).date()
    by_period: dict[date, GoldenFlowPeriod] = {}
    for period_start, metric_key, metric_value, sample_size in rows:
        p = by_period.get(period_start)
        if p is None:
            # >= (not >) so a period ending EXACTLY WINDOW days ago is still provisional —
            # "within 7 days" is inclusive of day 7 (adversary boundary catch, spec 062).
            provisional = (_period_end(period_start, period_type) - today).days >= -_PROVISIONAL_WINDOW_DAYS
            p = GoldenFlowPeriod(
                period_start=period_start,
                provisional=provisional,
                metrics={},
                sample_sizes={},
            )
            by_period[period_start] = p
        p.metrics[metric_key] = float(metric_value) if metric_value is not None else None
        p.sample_sizes[metric_key] = int(sample_size) if sample_size is not None else None
    return [by_period[k] for k in sorted(by_period)]


def _build_failed_cases_sql(
    *,
    period_type: str,
    period_start: date,
    dimension: str,
    dimension_value: Optional[str],
    signal: Optional[str],
    limit: int,
    collection: str = _ALL_COLLECTION_SENTINEL,
    include_evidence: bool = False,
) -> tuple[str, list[Any]]:
    period_type = _validate_period_type(period_type)
    dimension = _validate_dimension(dimension)
    signal = _validate_signal(signal)
    collections = _validate_collections(collection)
    clauses = ["period_type = %s", "period_start = %s"]
    params: list[Any] = [period_type, period_start]
    if collections != [_ALL_COLLECTION_SENTINEL]:
        clauses.append("collection_type = ANY(%s)")
        params.append(collections)

    if dimension == "city":
        if not dimension_value:
            raise HTTPException(status_code=400, detail="dimension_value required when dimension='city'")
        clauses.append("city = %s")
        params.append(dimension_value)
    elif dimension == "channel":
        if not dimension_value:
            raise HTTPException(status_code=400, detail="dimension_value required when dimension='channel'")
        clauses.append("channel = %s")
        params.append(dimension_value)

    if signal is None:
        clauses.append("(g1 OR g2 OR g3 OR g4 OR g5 OR g6 OR g7 OR g8)")
    if signal == "milestone":
        clauses.append("all_milestones = FALSE")
    elif signal:
        clauses.append(f"{signal} = TRUE")  # noqa: S608 — signal is allow-list validated above.

    params.append(limit)
    # Column order MUST match _FAILED_CASES_HEADER 1:1 — _failed_case_dict zips them positionally
    # with strict=True, so a mismatch raises rather than silently mislabelling every field.
    sql = f"""
        SELECT request_id, alnum_request_id, city, channel, completed_ist, all_milestones,
               g1, g2, g3, g4, g5, g6, g7, g8, fail_reasons,
               collection_type, has_inhouse, has_national_referral, has_outsourced,
               late_arrival_lab, lab_delay, delivery_delay, saved_by_lab, timing_unknown, mixed_delay
               {", evidence, computed_at, COUNT(*) OVER() AS matching_orders" if include_evidence else ""}
        FROM golden_flow.order_detail
        WHERE {" AND ".join(clauses)}
        ORDER BY completed_ist ASC, request_id ASC
        LIMIT %s
    """
    return sql, params


def _failed_case_dict(row: tuple, *, include_evidence: bool = False) -> dict[str, Any]:
    columns = _FAILED_CASES_HEADER + (["evidence", "computed_at"] if include_evidence else [])
    return dict(zip(columns, row, strict=True))


def _failed_case_csv_value(key: str, value: Any) -> Any:
    if key in ("all_milestones", "g1", "g2", "g3", "g4", "g5", "g6", "g7", "g8"):
        return 1 if value else 0
    # Spec 063b — TRI-STATE lab flags. Deliberately NOT folded into the branch above: `1 if value
    # else 0` would render NULL as 0, claiming "this lab type was not involved" when the truth is
    # "we have no lab data for this order at all". Empty cell keeps those distinguishable in the
    # CSV exactly as null does in the JSON.
    if key in ("has_inhouse", "has_national_referral", "has_outsourced") + _LAB_SIGNALS:
        return "" if value is None else (1 if value else 0)
    if isinstance(value, date):
        return value.isoformat()
    return value if value is not None else ""


# --------------------------------------------------------------------------- #
# GET /v1/metrics/golden-flow                                                   #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate time-series metrics only, no customer data
@router.get(
    "/golden-flow",
    response_model=GoldenFlowResponse,
    summary="Golden Flow v2 rollup series — all metric_keys per period, pivoted",
    dependencies=[Depends(require_internal_key)],
)
def get_golden_flow(
    ctx: AccessContext = Depends(get_ctx),
    period_type: str = Query("week", description="One of week | month"),
    dimension: str = Query("overall", description="One of " + ", ".join(_ALLOWED_DIMENSIONS)),
    dimension_value: Optional[str] = Query(
        None,
        description="City code / channel name. Ignored (forced '_overall_') when dimension=overall; "
        "REQUIRED otherwise — list valid values via /golden-flow/values.",
    ),
    since: Optional[date] = Query(None, description="ISO date (inclusive). Default = today - 182d."),
    until: Optional[date] = Query(None, description="ISO date (inclusive). Default = today."),
    collection: str = Query(
        _ALL_COLLECTION_SENTINEL,
        description="Collection-type scope: comma-separated subset of " + ", ".join(_ALLOWED_COLLECTIONS) + ". "
        "'_all_' (alone) = no filter. Multiple values sum the precomputed per-scope rollups; "
        "ratio metrics are recomputed from the summed counts. The Golden Flow UI defaults to "
        "At-Home (G3 arrival-late is only meaningful for At-Home collection).",
    ),
) -> GoldenFlowResponse:
    """Return pivoted golden-flow periods. Tier gate: any tier (read endpoint)."""
    import time as _time

    t0 = _time.monotonic()
    endpoint = "golden-flow"

    try:
        period_type = _validate_period_type(period_type)
        dimension = _validate_dimension(dimension)
        if dimension == "overall":
            dimension_value = _OVERALL_SENTINEL
        elif not dimension_value:
            raise HTTPException(
                status_code=400,
                detail=f"dimension_value required when dimension='{dimension}' "
                "(discover values via /v1/metrics/golden-flow/values)",
            )
        collections = _validate_collections(collection)
        s, u = _resolve_dates(since, until)

        sql = """
            SELECT period_start, metric_key, metric_value, sample_size
            FROM golden_flow.rollup
            WHERE period_type = %s
              AND collection_scope = ANY(%s)
              AND dimension = %s
              AND dimension_value = %s
              AND period_start >= %s
              AND period_start <= %s
        """
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (period_type, collections, dimension, dimension_value, s, u))
                rows = cur.fetchall()
                cur.execute(_OLDEST_COMPUTED_SQL, (period_type, collections, dimension, dimension_value, s, u))
                oldest = {r[0]: r[1] for r in cur.fetchall()}
        if len(collections) > 1:
            rows = _sum_rows_across_scopes(rows)

        periods = _pivot_periods(rows, period_type)
        _add_unit_metrics(periods)
        for p in periods:
            ts = oldest.get(p.period_start)
            p.rules = _rules_for(ts)
        resp = GoldenFlowResponse(
            period_type=period_type,
            dimension=dimension,
            dimension_value=dimension_value,
            collection=",".join(collections),
            since=s,
            until=u,
            periods=periods,
            period_count=len(periods),
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("golden_flow_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"golden-flow read failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(_time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/golden-flow/failed-cases                                     #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — order metadata, no customer data
def _csv_evidence_stream(sql: str, params: list, context: dict, counts: dict):
    """Server-side cursor keeps even a 20,000-order evidence export bounded."""
    with pg_conn() as conn:
        with conn.cursor(name="golden_flow_csv") as cur:
            cur.execute(sql, params)
            batch = cur.fetchmany(100)
            matching = int(batch[0][-1]) if batch else 0
            counts["orders"] = min(matching, context["order_limit"])
            context = {**context, "matching_orders": matching, "exported_orders": counts["orders"],
                       "export_truncated": matching > context["order_limit"]}
            columns, _ = csv_rows([], _FAILED_CASES_HEADER, context)
            yield from csv_chunks(columns, [])
            emitted_rules = set()
            while batch:
                _, records = csv_rows([_failed_case_dict(row[:-1], include_evidence=True) for row in batch],
                                      _FAILED_CASES_HEADER, context, emitted_rules)
                yield from csv_chunks(columns, records, header=False)
                batch = cur.fetchmany(100)


# pii-mask: not-applicable — order metadata, no customer contact data
@router.get(
    "/golden-flow/failed-cases",
    summary="Golden Flow failed order drilldown for one period",
    dependencies=[Depends(require_internal_key)],
)
def get_golden_flow_failed_cases(
    ctx: AccessContext = Depends(get_ctx),
    period_type: str = Query("week", description="One of week | month"),
    period_start: date = Query(..., description="ISO period start date"),
    dimension: str = Query("overall", description="One of overall | city | channel"),
    dimension_value: Optional[str] = Query(None, description="Required for city/channel"),
    signal: Optional[str] = Query(None, description="Optional stored g1..g8, milestone, or lab timing signal"),
    limit: int = Query(5000, ge=1, le=20000),
    collection: str = Query(_ALL_COLLECTION_SENTINEL, description="Collection-type filter; '_all_' = no filter"),
) -> dict[str, Any]:
    """Failed orders by default; timing signals also expose stage-eligible saved orders."""
    import time as _time

    del ctx
    t0 = _time.monotonic()
    endpoint = "golden-flow-failed-cases"

    try:
        sql, params = _build_failed_cases_sql(
            period_type=period_type,
            period_start=period_start,
            dimension=dimension,
            dimension_value=dimension_value,
            signal=signal,
            limit=limit,
            collection=collection,
        )
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()

        dimension = _validate_dimension(dimension)
        resp = {
            "period_type": _validate_period_type(period_type),
            "period_start": period_start,
            "dimension": dimension,
            "dimension_value": _OVERALL_SENTINEL if dimension == "overall" else dimension_value,
            "collection": collection,
            "signal": _validate_signal(signal),
            "count": len(rows),
            "cases": [_failed_case_dict(r) for r in rows],
        }
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("golden_flow_failed_cases_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"golden-flow failed cases read failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(_time.monotonic() - t0)


# pii-mask: not-applicable — order metadata, no customer data
@router.get(
    "/golden-flow/failed-cases.csv",
    summary="Golden Flow failed order CSV for one period",
    dependencies=[Depends(require_internal_key)],
)
def get_golden_flow_failed_cases_csv(
    ctx: AccessContext = Depends(get_ctx),
    period_type: str = Query("week", description="One of week | month"),
    period_start: date = Query(..., description="ISO period start date"),
    dimension: str = Query("overall", description="One of overall | city | channel"),
    dimension_value: Optional[str] = Query(None, description="Required for city/channel"),
    signal: Optional[str] = Query(None, description="Optional stored g1..g8, milestone, or lab timing signal"),
    limit: int = Query(20000, ge=1, le=20000),
    collection: str = Query(_ALL_COLLECTION_SENTINEL, description="Collection-type filter; '_all_' = no filter"),
) -> StreamingResponse:
    """Stream failed non-golden orders as CSV. Tier gate: any tier (read endpoint)."""
    import time as _time

    del ctx
    t0 = _time.monotonic()
    endpoint = "golden-flow-failed-cases-csv"

    try:
        sql, params = _build_failed_cases_sql(
            period_type=period_type,
            period_start=period_start,
            dimension=dimension,
            dimension_value=dimension_value,
            signal=signal,
            limit=limit,
            collection=collection,
            include_evidence=True,
        )
        counts: dict[str, int] = {}
        stream = _csv_evidence_stream(sql, params, {
            "period_type": period_type, "period_start": period_start,
            "filter_dimension": dimension, "filter_dimension_value": dimension_value,
            "filter_collection": collection, "filter_signal": signal, "order_limit": limit,
        }, counts)
        first_chunk = next(stream)  # Execute and fetch before sending HTTP 200.

        safe_dim = dimension if dimension == "overall" else f"{dimension}_{dimension_value}"
        safe_signal = signal or "all"
        safe_coll = "all-collections" if collection == _ALL_COLLECTION_SENTINEL else collection.replace(",", "+")
        filename = f"golden_flow_failed_{period_start}_{safe_coll}_{safe_dim}_{safe_signal}.csv".replace("/", "_")
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return StreamingResponse(
            chain([first_chunk], stream),
            media_type="text/csv; charset=utf-8",
            background=BackgroundTask(stream.close),
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Row-Count": str(counts["orders"]),
                "Cache-Control": "no-store",
            },
        )
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("golden_flow_failed_cases_csv_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"golden-flow failed cases CSV failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(_time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/golden-flow/values                                            #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — dimension labels only (city codes / channel names)
@router.get(
    "/golden-flow/values",
    response_model=GoldenFlowValuesResponse,
    summary="Distinct dimension_values present in golden_flow.rollup (filter feed)",
    dependencies=[Depends(require_internal_key)],
)
def get_golden_flow_values(
    ctx: AccessContext = Depends(get_ctx),
    period_type: str = Query("week", description="One of week | month"),
    dimension: str = Query("city", description="One of city | channel"),
) -> GoldenFlowValuesResponse:
    """Return sorted distinct dimension_values. Tier gate: any tier."""
    import time as _time

    t0 = _time.monotonic()
    endpoint = "golden-flow-values"

    try:
        period_type = _validate_period_type(period_type)
        if dimension not in ("city", "channel"):
            raise HTTPException(
                status_code=400,
                detail=f"dimension must be city | channel (got '{dimension}')",
            )

        sql = """
            SELECT DISTINCT dimension_value
            FROM golden_flow.rollup
            WHERE period_type = %s AND dimension = %s
            ORDER BY dimension_value ASC
        """
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (period_type, dimension))
                values = [r[0] for r in cur.fetchall()]

        resp = GoldenFlowValuesResponse(period_type=period_type, dimension=dimension, values=values)
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error("golden_flow_values_error", extra={"reason": str(exc)[:200]})
        raise HTTPException(status_code=500, detail=f"golden-flow values read failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(_time.monotonic() - t0)
