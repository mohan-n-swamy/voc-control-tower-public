"""voc_complaints_api M28 — voc_metrics rollup read endpoints (v1-slim).

3 read endpoints over voc_metrics.{daily,weekly,monthly}_rollup:

  GET /v1/metrics/volume               — count rollup rows (volume / volume_resolved / dpmo_numerator)
  GET /v1/metrics/nps-trend            — NPS-trend-avg series
  GET /v1/metrics/capa-closure-rate    — CAPA closure rate over time

Iter-2 (2026-05-15): 'dpmo' metric_key renamed to 'dpmo_numerator' to make
the missing-denominator semantics explicit. Dashboards must NOT divide;
divide is unlocked in v1.1 when M10 order_patient daily counts feed lands.

All gated by X-Internal-Key (service-to-service) + M24 get_ctx (any tier OK
for reads — org_viewer + voc_agent both allowed). Reader role:
voc_orchestrator (mig 086 §7 grants SELECT on voc_metrics.*).

Spec: docs/plans/m28-voc-metrics-stage1.md §7.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from prometheus_client import Counter, Histogram

from src.services.voc_complaints_api.deps import (
    get_ctx,
    pg_conn,
    require_internal_key,
)
from src.services.voc_complaints_api.schemas_metrics import (
    ALLOWED_DIMENSIONS,
    ALLOWED_WINDOWS,
    CapaClosureRateResponse,
    MetricRow,
    NpsTrendResponse,
    VolumeResponse,
)
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/v1/metrics", tags=["voc_metrics"])
logger = logging.getLogger("voc-complaints-api.metrics")


# --------------------------------------------------------------------------- #
# Constants                                                                     #
# --------------------------------------------------------------------------- #

# Defaults — keep page size predictable.
DEFAULT_WEEKS = 12
DEFAULT_MONTHS = 6
DEFAULT_DAILY_LOOKBACK_DAYS = 30

# Bound the windows so a misconfigured client can't pull all-time.
MAX_DAYS = 366
MAX_WEEKS = 104
MAX_MONTHS = 24

# Hardcoded canonical metric_key per endpoint (route owns the metric_key
# selection; client picks the window + dimension only). The /volume endpoint
# is the exception — it serves any of {volume, volume_resolved, dpmo_numerator}
# via the `metric_key` query param. Iter-2 RENAME: 'dpmo' → 'dpmo_numerator'.
_VOLUME_METRIC_KEYS = ("volume", "volume_resolved", "dpmo_numerator")

# Table name per window — used to build the dynamic SELECT.
_TABLE_PER_WINDOW = {
    "daily": "voc_metrics.daily_rollup",
    "weekly": "voc_metrics.weekly_rollup",
    "monthly": "voc_metrics.monthly_rollup",
}

# Date column name per window.
_DATE_COL_PER_WINDOW = {
    "daily": "rollup_date",
    "weekly": "rollup_week_start",
    "monthly": "rollup_month_start",
}


# --------------------------------------------------------------------------- #
# Metrics                                                                       #
# --------------------------------------------------------------------------- #

REQ_COUNTER = Counter(
    "voc_complaints_api_metrics_requests_total",
    "voc-complaints-api M28 metrics request count by endpoint + status",
    ["endpoint", "status"],
)

REQ_LATENCY = Histogram(
    "voc_complaints_api_metrics_request_latency_seconds",
    "voc-complaints-api M28 metrics request latency seconds by endpoint",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


def _validate_window(window: str) -> str:
    if window not in ALLOWED_WINDOWS:
        raise HTTPException(
            status_code=400,
            detail=f"window must be one of {ALLOWED_WINDOWS} (got '{window}')",
        )
    return window


def _validate_dimension(dimension: str) -> str:
    if dimension not in ALLOWED_DIMENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"dimension must be one of {ALLOWED_DIMENSIONS} (got '{dimension}')",
        )
    return dimension


def _validate_metric_key(metric_key: str, allowed: tuple) -> str:
    if metric_key not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"metric_key must be one of {allowed} (got '{metric_key}')",
        )
    return metric_key


def _resolve_window_dates(
    window: str,
    since: Optional[date],
    until: Optional[date],
    fallback_days: int,
) -> tuple[date, date]:
    """Return (since, until) inclusive bounds, with defaults applied."""
    today = datetime.now(timezone.utc).date()
    if until is None:
        until = today
    if since is None:
        since = today - timedelta(days=fallback_days)
    if since > until:
        raise HTTPException(
            status_code=400,
            detail=f"since ({since}) must be <= until ({until})",
        )
    span_days = (until - since).days
    if span_days > MAX_DAYS:
        raise HTTPException(
            status_code=400,
            detail=f"window span {span_days}d exceeds MAX_DAYS={MAX_DAYS}",
        )
    return since, until


def _row_to_metric_row(cur, row: tuple) -> MetricRow:
    cols = [d[0] for d in cur.description]
    d = dict(zip(cols, row, strict=False))
    return MetricRow(
        rollup_date=d.get("rollup_date") or d.get("rollup_week_start") or d.get("rollup_month_start"),
        dimension=d["dimension"],
        dimension_value=d["dimension_value"],
        metric_key=d["metric_key"],
        metric_value=float(d["metric_value"]) if d["metric_value"] is not None else None,
        sample_size=int(d["sample_size"]) if d.get("sample_size") is not None else None,
        computed_at=d["computed_at"],
    )


def _select_rollups(
    window: str,
    metric_key: str,
    dimension: str,
    since: date,
    until: date,
) -> list[MetricRow]:
    """Generic rollup SELECT — projected to MetricRow shape."""
    table = _TABLE_PER_WINDOW[window]
    date_col = _DATE_COL_PER_WINDOW[window]

    sql = f"""
        SELECT
            {date_col} AS rollup_date,
            dimension,
            dimension_value,
            metric_key,
            metric_value,
            sample_size,
            computed_at
        FROM {table}
        WHERE metric_key = %s
          AND dimension = %s
          AND {date_col} >= %s
          AND {date_col} <= %s
        ORDER BY {date_col} ASC, dimension_value ASC
    """

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (metric_key, dimension, since, until))
            rows = cur.fetchall()
            return [_row_to_metric_row(cur, r) for r in rows]


# --------------------------------------------------------------------------- #
# GET /v1/metrics/volume                                                        #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate time-series metrics only, no customer data
@router.get(
    "/volume",
    response_model=VolumeResponse,
    summary="Volume rollup series — volume / volume_resolved / dpmo_numerator",
    dependencies=[Depends(require_internal_key)],
)
def get_volume(
    ctx: AccessContext = Depends(get_ctx),
    window: str = Query("daily", description="One of daily | weekly | monthly"),
    dimension: str = Query("overall", description="One of " + ", ".join(ALLOWED_DIMENSIONS)),
    metric_key: str = Query(
        "volume",
        description=(
            "One of volume | volume_resolved | dpmo_numerator. "
            "dpmo_numerator is defect-count only — full DPMO = "
            "dpmo_numerator / (86 * orders_count); orders feed v1.1 (M10)."
        ),
    ),
    since: Optional[date] = Query(None, description="ISO date (inclusive). Default = today - fallback."),
    until: Optional[date] = Query(None, description="ISO date (inclusive). Default = today."),
) -> VolumeResponse:
    """Return volume-family rollup rows. Tier gate: any tier OK (read endpoint)."""
    import time as _time

    t0 = _time.monotonic()
    endpoint = "volume"

    try:
        window = _validate_window(window)
        dimension = _validate_dimension(dimension)
        metric_key = _validate_metric_key(metric_key, _VOLUME_METRIC_KEYS)
        s, u = _resolve_window_dates(window, since, until, DEFAULT_DAILY_LOOKBACK_DAYS)

        rows = _select_rollups(window, metric_key, dimension, s, u)
        resp = VolumeResponse(
            window=window,
            dimension=dimension,
            since=s,
            until=u,
            rows=rows,
            row_count=len(rows),
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error(
            "metrics_volume_error",
            extra={"reason": str(exc)[:200]},
        )
        raise HTTPException(status_code=500, detail=f"volume read failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(_time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/nps-trend                                                     #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate time-series metrics only, no customer data
@router.get(
    "/nps-trend",
    response_model=NpsTrendResponse,
    summary="NPS trend rollup series (overall dimension v1)",
    dependencies=[Depends(require_internal_key)],
)
def get_nps_trend(
    ctx: AccessContext = Depends(get_ctx),
    window: str = Query("weekly", description="One of daily | weekly | monthly"),
    dimension: str = Query(
        "overall",
        description="One of " + ", ".join(ALLOWED_DIMENSIONS) + " (v1 only emits 'overall')",
    ),
    weeks: Optional[int] = Query(
        None,
        ge=1,
        le=MAX_WEEKS,
        description=f"Trailing weeks (window=weekly). Default {DEFAULT_WEEKS}.",
    ),
    months: Optional[int] = Query(
        None,
        ge=1,
        le=MAX_MONTHS,
        description=f"Trailing months (window=monthly). Default {DEFAULT_MONTHS}.",
    ),
    since: Optional[date] = Query(None, description="Explicit since (overrides weeks/months)."),
    until: Optional[date] = Query(None, description="Explicit until (defaults to today)."),
) -> NpsTrendResponse:
    """Return NPS trend rollup rows for window. Tier gate: any tier."""
    import time as _time

    t0 = _time.monotonic()
    endpoint = "nps-trend"

    try:
        window = _validate_window(window)
        dimension = _validate_dimension(dimension)

        today = datetime.now(timezone.utc).date()
        if since is None and until is None:
            if window == "weekly":
                w = weeks or DEFAULT_WEEKS
                since = today - timedelta(weeks=w)
            elif window == "monthly":
                m = months or DEFAULT_MONTHS
                since = today - timedelta(days=m * 31)
            else:
                since = today - timedelta(days=DEFAULT_DAILY_LOOKBACK_DAYS)
            until = today
        s, u = _resolve_window_dates(window, since, until, DEFAULT_DAILY_LOOKBACK_DAYS)

        rows = _select_rollups(window, "nps_trend_avg", dimension, s, u)
        resp = NpsTrendResponse(
            window=window,
            dimension=dimension,
            weeks=weeks,
            months=months,
            since=s,
            until=u,
            rows=rows,
            row_count=len(rows),
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error(
            "metrics_nps_trend_error",
            extra={"reason": str(exc)[:200]},
        )
        raise HTTPException(status_code=500, detail=f"nps-trend read failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(_time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# GET /v1/metrics/capa-closure-rate                                             #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate time-series metrics only, no customer data
@router.get(
    "/capa-closure-rate",
    response_model=CapaClosureRateResponse,
    summary="CAPA closure rate rollup series",
    dependencies=[Depends(require_internal_key)],
)
def get_capa_closure_rate(
    ctx: AccessContext = Depends(get_ctx),
    window: str = Query("monthly", description="One of daily | weekly | monthly"),
    dimension: str = Query("category", description="One of " + ", ".join(ALLOWED_DIMENSIONS)),
    months: Optional[int] = Query(
        None,
        ge=1,
        le=MAX_MONTHS,
        description=f"Trailing months (window=monthly). Default {DEFAULT_MONTHS}.",
    ),
    since: Optional[date] = Query(None, description="Explicit since (overrides months)."),
    until: Optional[date] = Query(None, description="Explicit until (defaults to today)."),
) -> CapaClosureRateResponse:
    """Return CAPA closure rate rollup rows. Tier gate: any tier."""
    import time as _time

    t0 = _time.monotonic()
    endpoint = "capa-closure-rate"

    try:
        window = _validate_window(window)
        dimension = _validate_dimension(dimension)

        today = datetime.now(timezone.utc).date()
        if since is None and until is None:
            if window == "monthly":
                m = months or DEFAULT_MONTHS
                since = today - timedelta(days=m * 31)
            elif window == "weekly":
                since = today - timedelta(weeks=DEFAULT_WEEKS)
            else:
                since = today - timedelta(days=DEFAULT_DAILY_LOOKBACK_DAYS)
            until = today
        s, u = _resolve_window_dates(window, since, until, DEFAULT_DAILY_LOOKBACK_DAYS)

        rows = _select_rollups(window, "capa_closure_rate", dimension, s, u)
        resp = CapaClosureRateResponse(
            window=window,
            dimension=dimension,
            months=months,
            since=s,
            until=u,
            rows=rows,
            row_count=len(rows),
        )
        REQ_COUNTER.labels(endpoint=endpoint, status="200").inc()
        return resp
    except HTTPException as e:
        REQ_COUNTER.labels(endpoint=endpoint, status=str(e.status_code)).inc()
        raise
    except Exception as exc:  # noqa: BLE001
        REQ_COUNTER.labels(endpoint=endpoint, status="500").inc()
        logger.error(
            "metrics_capa_closure_rate_error",
            extra={"reason": str(exc)[:200]},
        )
        raise HTTPException(status_code=500, detail=f"capa-closure-rate read failed: {str(exc)[:200]}")
    finally:
        REQ_LATENCY.labels(endpoint=endpoint).observe(_time.monotonic() - t0)
