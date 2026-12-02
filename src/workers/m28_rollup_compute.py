"""M28 m28_rollup_compute — voc_metrics daily/weekly/monthly rollups (Phase 2).

Typer CLI with three subcommands:

  compute-daily   : Daily cron path. Runs all 5 metrics x 6 dimensions = up
                    to 30 rollup rows per metric (1 row per (date, dim, dim_value, metric_key)).
                    Idempotent UPSERT (ON CONFLICT REPLACE on PK).
                    Per-metric SAVEPOINT — one failing metric does NOT
                    nuke siblings.

  compute-weekly  : Weekly cron path. Aggregates 7 daily rollups for the
                    week (ISO Monday start) into one weekly row per
                    (week_start, dim, dim_value, metric_key) tuple.
                    Volume metrics sum; rate metrics weighted-average by
                    sample_size; NPS-trend averages by sample_size.

  compute-monthly : Monthly cron path. Aggregates daily rows for the month
                    (1st-of-month inclusive) into monthly_rollup.

Locked design (M28 spec, 2026-05-15):
  - Wide-format storage: one row per (date, dim, dim_value, metric_key).
  - 5 v1 metric_keys: volume · volume_resolved · nps_trend_avg ·
    capa_closure_rate · dpmo_numerator.
  - 6 dimensions: hub · category · subcategory · channel · city · overall.
  - Iter-2 (2026-05-15) RENAME: 'dpmo' → 'dpmo_numerator'. Stress-test
    audit B1: storing numerator-only under label 'dpmo' is a name-mismatch
    that misleads dashboard consumers. 'dpmo' label is now RESERVED for
    v1.1 when M10 order_patient daily counts feed lands.
  - Iter-2 (2026-05-15) IST: bucket on
    (received_at AT TIME ZONE 'Asia/Kolkata')::date — production probe
    shows 12,659 legacy cases (100%) have UTC date != IST date because
    received_at=18:30:00+00 = 00:00 IST next day. UTC-bucketing
    misallocated every legacy row by one day.
  - Iter-2 (2026-05-15) hub: dimension dropped from v1 emission until
    M7 roster JOIN wires real hub_id (re-enable in v1.1). All other dims
    unchanged.
  - DPMO formula INHERITED from voc-dashboard config.py:
        dpmo = (defects / (86 * orders)) * 1,000,000
    v1-slim emits ONLY the numerator (defects after exclude-categories
    filter) stored under metric_key='dpmo_numerator' with sample_size=NULL.
    True DPMO ratio == dpmo_numerator / (86 * orders_count); orders feed
    arrives with M10 customer_360 — until then, dashboards must NOT divide.
  - NPS source: nps.response.nps (0-5 scale post-2026-05-12). Grant
    applied defensively in mig 086.
  - CAPA closure: voc_complaints.case.capa_handoff_at IS NOT NULL is
    the launched-CAPA set; capa_completed_at IS NOT NULL is the closed set.

Connection: psycopg (sync), advisory lock 824 (M28 mnemonic).
Write-guard: --dry-run flag (no env gate — caller controls).

Exit codes (src.workers._cli.ExitCode):
  0 = ok           | 1 = upstream-error (compute / UPSERT failure)
  2 = data-error   | 3 = config-error (DB unreachable / role unset)
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import M28RollupComputeSummary

try:  # pragma: no cover
    from prometheus_client import Counter
except ImportError:  # pragma: no cover
    Counter = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Advisory-lock key — distinct from sibling workers
# (M16=816 refresh, 817 reflect-ext, 818 sheet-flush, 819 sheet-gap,
#  M6=821 freshdesk-voc, M5=??, ... — 824 reserved here for M28).
_ADVISORY_LOCK_KEY = 824

# Sentinel for the 'overall' dimension where dimension_value is N/A.
_OVERALL_SENTINEL = "_overall_"

# Metric key list — closed enum. Schema-canon, not config-driven (v1-slim).
# Phase 1: numerator-only. dpmo == dpmo_numerator / (86 * orders_count) — orders feed v1.1 (M10).
_METRIC_KEYS = (
    "volume",
    "volume_resolved",
    "nps_trend_avg",
    "capa_closure_rate",
    "dpmo_numerator",
)

# Dimensions covered per spec.
# Iter-2 (2026-05-15): 'hub' dropped from emission until M7 roster JOIN wires
# real hub_id. Schema still permits 'hub' for v1.1 forward-compat.
_DIMENSIONS = ("category", "subcategory", "channel", "city", "overall")
_DIMENSIONS_RESERVED = ("hub",)  # v1.1 — pending M7 hub_id JOIN

# Pipeline-statuses that count as "resolved" for volume_resolved metric.
_RESOLVED_STATUSES = ("resolved", "closed")

# DPMO categories to EXCLUDE (inherited from voc-dashboard config.py
# DPMO_EXCLUDE_CATS). Stored in dashboard_config too but hardcoded as
# the canonical fallback so the worker runs even if config row is missing.
_DPMO_EXCLUDE_CATEGORIES = ("Not A Complaint", "Testing Ticket", "Suggestion")


# ---------------------------------------------------------------------------
# Prometheus counters (best-effort)
# ---------------------------------------------------------------------------


if Counter is not None:  # pragma: no cover
    _M_ROWS_WRITTEN = Counter(
        "voc_metrics_rollup_rows_written_total",
        "voc_metrics rollup rows written by window + metric",
        ["window", "metric"],
    )
    _M_ROWS_SKIPPED = Counter(
        "voc_metrics_rollup_rows_skipped_total",
        "voc_metrics rollup rows skipped (insufficient data) by window + metric",
        ["window", "metric"],
    )
    _M_ERRORS = Counter(
        "voc_metrics_rollup_errors_total",
        "voc_metrics rollup errors by window + metric",
        ["window", "metric"],
    )
else:  # pragma: no cover
    _M_ROWS_WRITTEN = _M_ROWS_SKIPPED = _M_ERRORS = None


def _metric_inc(metric, window: str, metric_key: str, n: int = 1) -> None:
    """Best-effort metric increment; never raises."""
    if metric is None or n == 0:
        return
    try:
        metric.labels(window=window, metric=metric_key).inc(n)
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# DB connection — voc_metrics_writer (sole writer on voc_metrics.*)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_metrics_writer via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_metrics_writer", autocommit=False)


def _try_advisory_lock(conn, key: int = _ADVISORY_LOCK_KEY) -> bool:
    """pg_try_advisory_lock(key) — non-blocking, session-scoped."""
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", (key,))
        row = cur.fetchone()
    return bool(row and row[0])


def _release_advisory_lock(conn, key: int = _ADVISORY_LOCK_KEY) -> None:
    """Best-effort release. Session-close drops it too."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", (key,))
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# SQL — wide-format UPSERT (idempotent on PK)
# ---------------------------------------------------------------------------

# Daily UPSERT — wide format. Overwrites metric_value + sample_size + computed_at
# on conflict so re-runs produce the freshest value.
_DAILY_UPSERT_SQL = """
INSERT INTO voc_metrics.daily_rollup (
    rollup_date, dimension, dimension_value, metric_key,
    metric_value, sample_size, computed_at
)
VALUES (%s, %s, %s, %s, %s, %s, NOW())
ON CONFLICT (rollup_date, dimension, dimension_value, metric_key)
DO UPDATE SET
    metric_value = EXCLUDED.metric_value,
    sample_size = EXCLUDED.sample_size,
    computed_at = NOW()
"""

_WEEKLY_UPSERT_SQL = """
INSERT INTO voc_metrics.weekly_rollup (
    rollup_week_start, dimension, dimension_value, metric_key,
    metric_value, sample_size, computed_at
)
VALUES (%s, %s, %s, %s, %s, %s, NOW())
ON CONFLICT (rollup_week_start, dimension, dimension_value, metric_key)
DO UPDATE SET
    metric_value = EXCLUDED.metric_value,
    sample_size = EXCLUDED.sample_size,
    computed_at = NOW()
"""

_MONTHLY_UPSERT_SQL = """
INSERT INTO voc_metrics.monthly_rollup (
    rollup_month_start, dimension, dimension_value, metric_key,
    metric_value, sample_size, computed_at
)
VALUES (%s, %s, %s, %s, %s, %s, NOW())
ON CONFLICT (rollup_month_start, dimension, dimension_value, metric_key)
DO UPDATE SET
    metric_value = EXCLUDED.metric_value,
    sample_size = EXCLUDED.sample_size,
    computed_at = NOW()
"""


# ---------------------------------------------------------------------------
# Per-metric SELECT helpers — daily compute
# ---------------------------------------------------------------------------
# Each helper returns a list[tuple[dimension, dimension_value, metric_value, sample_size]].
# Empty result list = no data for that (date, metric) — skip the UPSERT entirely.


def _select_overall_or_dim(group_col: Optional[str]) -> tuple[str, str]:
    """Return (select_cols, group_clause) for a given group column.

    None group_col → 'overall' dimension; returns sentinel value.
    """
    if group_col is None:
        return f"'overall' AS dimension, '{_OVERALL_SENTINEL}' AS dimension_value", ""
    # We name the source column as `_dim_raw` and coalesce NULL → 'unknown'
    return (
        f"'{_group_col_to_dimension(group_col)}' AS dimension, "
        f"COALESCE({group_col}::text, 'unknown') AS dimension_value"
    ), f"GROUP BY {group_col}"


def _group_col_to_dimension(group_col: str) -> str:
    # `voc_category` → 'category'; `voc_subcategory` → 'subcategory'; rest as-is.
    if group_col == "voc_category":
        return "category"
    if group_col == "voc_subcategory":
        return "subcategory"
    if group_col == "city":
        return "city"
    if group_col == "channel":
        return "channel"
    if group_col == "hub":
        return "hub"
    return group_col


# Group columns per dimension. NULL = overall.
# 'hub' is read from voc_complaints.case.complaint_source_label as a v1
# fallback when hub_org M2 dimension is not joined — v1.1 will join through
# specialist_360 → hub_org. v1 emits hub='unknown' for now to keep the dimension
# schema-stable; the worker still emits the rows (so the API stays consistent).
_GROUP_COLS = {
    "category": "voc_category",
    "subcategory": "voc_subcategory",
    "channel": "channel",
    "city": "city",
}


# ---------------------------------------------------------------------------
# Metric: volume = COUNT(*) of cases with received_at::date = target_date
# ---------------------------------------------------------------------------


def _compute_volume_daily(
    conn, target_date: date, log: logging.Logger
) -> list[tuple[str, str, Optional[float], Optional[int]]]:
    """Return list of (dimension, dimension_value, metric_value, sample_size).

    Iter-2: bucket on IST date — see module docstring B2 fix.
    Iter-2: hub dimension dropped from emission — see B3 fix.
    """
    out: list[tuple[str, str, Optional[float], Optional[int]]] = []
    with conn.cursor() as cur:
        # overall — IST bucket
        cur.execute(
            """
            SELECT COUNT(*)::numeric, COUNT(*)
            FROM voc_complaints.case
            WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date = %s
            """,
            (target_date,),
        )
        row = cur.fetchone()
        if row is not None:
            cnt, n = row
            out.append(("overall", _OVERALL_SENTINEL, cnt, int(n)))

        # category / subcategory / channel / city — IST bucket
        for dim_name, group_col in _GROUP_COLS.items():
            cur.execute(
                f"""
                SELECT
                    COALESCE({group_col}::text, 'unknown'),
                    COUNT(*)::numeric,
                    COUNT(*)
                FROM voc_complaints.case
                WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date = %s
                GROUP BY 1
                """,
                (target_date,),
            )
            for r in cur.fetchall():
                dim_value, cnt, n = r
                out.append((dim_name, dim_value, cnt, int(n)))

        # Iter-2 (B3): hub dimension intentionally NOT emitted in v1.
        # voc_complaints.case has no populated hub_id; the M7 roster JOIN is
        # deferred to v1.1. Re-enable here once hub_id is available.
    return out


# ---------------------------------------------------------------------------
# Metric: volume_resolved
# ---------------------------------------------------------------------------


def _compute_volume_resolved_daily(
    conn, target_date: date, log: logging.Logger
) -> list[tuple[str, str, Optional[float], Optional[int]]]:
    """Iter-2: IST bucket; hub dimension dropped — see module docstring."""
    out: list[tuple[str, str, Optional[float], Optional[int]]] = []
    statuses = _RESOLVED_STATUSES
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*)::numeric, COUNT(*)
            FROM voc_complaints.case
            WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date = %s
              AND pipeline_status = ANY(%s)
            """,
            (target_date, list(statuses)),
        )
        row = cur.fetchone()
        if row is not None:
            cnt, n = row
            out.append(("overall", _OVERALL_SENTINEL, cnt, int(n)))

        for dim_name, group_col in _GROUP_COLS.items():
            cur.execute(
                f"""
                SELECT
                    COALESCE({group_col}::text, 'unknown'),
                    COUNT(*)::numeric,
                    COUNT(*)
                FROM voc_complaints.case
                WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date = %s
                  AND pipeline_status = ANY(%s)
                GROUP BY 1
                """,
                (target_date, list(statuses)),
            )
            for r in cur.fetchall():
                dim_value, cnt, n = r
                out.append((dim_name, dim_value, cnt, int(n)))

        # Iter-2 (B3): hub dimension intentionally NOT emitted — see _compute_volume_daily.
    return out


# ---------------------------------------------------------------------------
# Metric: nps_trend_avg — AVG(nps.response.nps) for completed_at::date = target
# ---------------------------------------------------------------------------


def _compute_nps_trend_avg_daily(
    conn, target_date: date, log: logging.Logger
) -> list[tuple[str, str, Optional[float], Optional[int]]]:
    """Read nps.response. Returns empty list when grant denied or schema absent.

    Iter-2: IST bucket on completed_at — keeps NPS / volume / dpmo windows
    in the same timezone canon so cross-metric comparisons line up.
    """
    out: list[tuple[str, str, Optional[float], Optional[int]]] = []
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT AVG(nps)::numeric, COUNT(*)
                FROM nps.response_live
                WHERE (completed_at AT TIME ZONE 'Asia/Kolkata')::date = %s
                  AND nps IS NOT NULL
                """,
                (target_date,),
            )
            row = cur.fetchone()
            if row is None:
                return out
            avg_val, n = row
            if n and n > 0 and avg_val is not None:
                out.append(("overall", _OVERALL_SENTINEL, avg_val, int(n)))
            # NPS is per-FieldSpecialist; v1 does NOT split nps by hub/category — leave
            # only the overall dimension. v1.1 will join through specialist_360.
    except Exception as exc:  # noqa: BLE001
        # Grant denied / schema missing / table missing — surface as empty.
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        log.warning(
            "nps_trend_avg_skipped",
            extra={"reason": str(exc)[:200], "target_date": target_date.isoformat()},
        )
    return out


# ---------------------------------------------------------------------------
# Metric: capa_closure_rate = capa_completed_at::date set / capa_handoff_at::date set
# ---------------------------------------------------------------------------
# We compute the rate for CAPAs LAUNCHED on target_date (i.e. capa_handoff_at::date
# = target_date). closed-fraction = count(capa_completed_at IS NOT NULL) /
# count(capa_handoff_at IS NOT NULL). Returns NULL metric_value when denominator=0.


def _compute_capa_closure_rate_daily(
    conn, target_date: date, log: logging.Logger
) -> list[tuple[str, str, Optional[float], Optional[int]]]:
    """Iter-2: IST bucket on capa_handoff_at."""
    out: list[tuple[str, str, Optional[float], Optional[int]]] = []
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE capa_completed_at IS NOT NULL)::numeric / NULLIF(COUNT(*), 0),
                COUNT(*)
            FROM voc_complaints.case
            WHERE (capa_handoff_at AT TIME ZONE 'Asia/Kolkata')::date = %s
            """,
            (target_date,),
        )
        row = cur.fetchone()
        if row is not None:
            rate, n = row
            if n and n > 0:
                out.append(("overall", _OVERALL_SENTINEL, rate, int(n)))

        # Per-category split — only emit when sample_size >= 1.
        for dim_name, group_col in _GROUP_COLS.items():
            cur.execute(
                f"""
                SELECT
                    COALESCE({group_col}::text, 'unknown'),
                    COUNT(*) FILTER (WHERE capa_completed_at IS NOT NULL)::numeric / NULLIF(COUNT(*), 0),
                    COUNT(*)
                FROM voc_complaints.case
                WHERE (capa_handoff_at AT TIME ZONE 'Asia/Kolkata')::date = %s
                GROUP BY 1
                """,
                (target_date,),
            )
            for r in cur.fetchall():
                dim_value, rate, n = r
                if n and n > 0:
                    out.append((dim_name, dim_value, rate, int(n)))
    return out


# ---------------------------------------------------------------------------
# Metric: dpmo_numerator — defect count after exclude-categories filter
# v1-slim emits NUMERATOR ONLY (denominator requires M10 orders feed).
# sample_size stays NULL so API consumers cannot accidentally divide.
# True DPMO == dpmo_numerator / (86 * orders_count) — orders feed v1.1.
# Iter-2 (2026-05-15) RENAME from 'dpmo' (B1 fix) + IST bucket (B2 fix).
# ---------------------------------------------------------------------------


def _compute_dpmo_numerator_daily(
    conn, target_date: date, log: logging.Logger
) -> list[tuple[str, str, Optional[float], Optional[int]]]:
    out: list[tuple[str, str, Optional[float], Optional[int]]] = []
    exclude = list(_DPMO_EXCLUDE_CATEGORIES)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*)::numeric
            FROM voc_complaints.case
            WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date = %s
              AND (voc_category IS NULL OR voc_category != ALL(%s))
            """,
            (target_date, exclude),
        )
        row = cur.fetchone()
        if row is not None:
            (cnt,) = row
            if cnt and cnt > 0:
                # sample_size=None here — denominator (orders) not joined v1.
                out.append(("overall", _OVERALL_SENTINEL, cnt, None))

        for dim_name, group_col in _GROUP_COLS.items():
            cur.execute(
                f"""
                SELECT
                    COALESCE({group_col}::text, 'unknown'),
                    COUNT(*)::numeric
                FROM voc_complaints.case
                WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date = %s
                  AND (voc_category IS NULL OR voc_category != ALL(%s))
                GROUP BY 1
                """,
                (target_date, exclude),
            )
            for r in cur.fetchall():
                dim_value, cnt = r
                if cnt and cnt > 0:
                    out.append((dim_name, dim_value, cnt, None))
    return out


# Registry — metric_key → daily-compute function.
_DAILY_METRIC_REGISTRY = {
    "volume": _compute_volume_daily,
    "volume_resolved": _compute_volume_resolved_daily,
    "nps_trend_avg": _compute_nps_trend_avg_daily,
    "capa_closure_rate": _compute_capa_closure_rate_daily,
    "dpmo_numerator": _compute_dpmo_numerator_daily,
}


# ---------------------------------------------------------------------------
# Compute orchestration — daily
# ---------------------------------------------------------------------------


@dataclass
class _MetricResult:
    """Per-metric compute result."""

    metric_key: str
    rows_written: int = 0
    rows_skipped: int = 0
    error: Optional[str] = None
    dimensions_covered: list[str] = field(default_factory=list)


def _compute_one_metric_daily(
    conn,
    target_date: date,
    metric_key: str,
    dry_run: bool,
    log: logging.Logger,
) -> _MetricResult:
    """Compute one metric for target_date; per-metric SAVEPOINT.

    SAVEPOINT pattern: failures roll back to savepoint, batch survives.
    """
    result = _MetricResult(metric_key=metric_key)
    fn = _DAILY_METRIC_REGISTRY[metric_key]

    try:
        with conn.cursor() as cur:
            cur.execute("SAVEPOINT metric_sp")

        try:
            rows = fn(conn, target_date, log)
        except Exception as exc:  # noqa: BLE001
            # Rollback the savepoint — preserves sibling metrics.
            try:
                with conn.cursor() as cur_rb:
                    cur_rb.execute("ROLLBACK TO SAVEPOINT metric_sp")
                    cur_rb.execute("RELEASE SAVEPOINT metric_sp")
            except Exception:  # pragma: no cover
                try:
                    conn.rollback()
                except Exception:
                    pass
            result.error = f"compute failed: {str(exc)[:200]}"
            _metric_inc(_M_ERRORS, "daily", metric_key)
            log.error(
                "metric_compute_failed",
                extra={
                    "metric_key": metric_key,
                    "reason": str(exc)[:200],
                    "target_date": target_date.isoformat(),
                },
            )
            return result

        if not rows:
            # Empty result — release savepoint, count nothing.
            with conn.cursor() as cur_r:
                cur_r.execute("RELEASE SAVEPOINT metric_sp")
            result.rows_skipped += 1
            return result

        if dry_run:
            with conn.cursor() as cur_r:
                cur_r.execute("RELEASE SAVEPOINT metric_sp")
            result.rows_written = len(rows)
            result.dimensions_covered = sorted({r[0] for r in rows})
            return result

        with conn.cursor() as cur:
            for dim, dim_value, mv, ss in rows:
                cur.execute(
                    _DAILY_UPSERT_SQL,
                    (target_date, dim, dim_value, metric_key, mv, ss),
                )
                result.rows_written += 1
            cur.execute("RELEASE SAVEPOINT metric_sp")

        result.dimensions_covered = sorted({r[0] for r in rows})
        _metric_inc(_M_ROWS_WRITTEN, "daily", metric_key, result.rows_written)
    except Exception as exc:  # noqa: BLE001
        # Outer-level failure — rollback once.
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        result.error = f"savepoint frame failed: {str(exc)[:200]}"
        _metric_inc(_M_ERRORS, "daily", metric_key)
        log.error(
            "metric_outer_failed",
            extra={
                "metric_key": metric_key,
                "reason": str(exc)[:200],
            },
        )
    return result


# ---------------------------------------------------------------------------
# Weekly / Monthly — aggregate from daily_rollup
# ---------------------------------------------------------------------------


# Weekly: SUM for volume + volume_resolved + dpmo_numerator (numerators);
# weighted avg by sample_size for nps_trend_avg + capa_closure_rate.
_WEEKLY_AGG_SQL_SUM = """
SELECT
    dimension, dimension_value,
    SUM(metric_value)::numeric AS metric_value,
    COALESCE(SUM(sample_size), 0)::int AS sample_size
FROM voc_metrics.daily_rollup
WHERE metric_key = %s
  AND rollup_date >= %s AND rollup_date < %s
GROUP BY dimension, dimension_value
"""

_WEEKLY_AGG_SQL_WEIGHTED_AVG = """
SELECT
    dimension, dimension_value,
    CASE WHEN COALESCE(SUM(sample_size), 0) > 0
         THEN SUM(metric_value * sample_size)::numeric / SUM(sample_size)::numeric
         ELSE NULL END AS metric_value,
    COALESCE(SUM(sample_size), 0)::int AS sample_size
FROM voc_metrics.daily_rollup
WHERE metric_key = %s
  AND rollup_date >= %s AND rollup_date < %s
GROUP BY dimension, dimension_value
"""

# Metrics that use SUM vs weighted-avg.
_SUM_METRICS = {"volume", "volume_resolved", "dpmo_numerator"}
_WEIGHTED_AVG_METRICS = {"nps_trend_avg", "capa_closure_rate"}


def _compute_window_aggregate(
    conn,
    window_start: date,
    window_end_exclusive: date,
    metric_key: str,
    upsert_sql: str,
    target_col_value: date,
    dry_run: bool,
    log: logging.Logger,
) -> _MetricResult:
    """Aggregate daily_rollup into a single window row. window_end is exclusive."""
    result = _MetricResult(metric_key=metric_key)
    if metric_key in _SUM_METRICS:
        agg_sql = _WEEKLY_AGG_SQL_SUM
    elif metric_key in _WEIGHTED_AVG_METRICS:
        agg_sql = _WEEKLY_AGG_SQL_WEIGHTED_AVG
    else:
        result.error = f"unknown metric for aggregate: {metric_key}"
        return result

    try:
        with conn.cursor() as cur:
            cur.execute("SAVEPOINT win_sp")
            cur.execute(agg_sql, (metric_key, window_start, window_end_exclusive))
            rows = cur.fetchall()

            if not rows:
                cur.execute("RELEASE SAVEPOINT win_sp")
                result.rows_skipped += 1
                return result

            if dry_run:
                cur.execute("RELEASE SAVEPOINT win_sp")
                result.rows_written = len(rows)
                result.dimensions_covered = sorted({r[0] for r in rows})
                return result

            for dim, dim_value, mv, ss in rows:
                cur.execute(
                    upsert_sql,
                    (target_col_value, dim, dim_value, metric_key, mv, ss),
                )
                result.rows_written += 1
            cur.execute("RELEASE SAVEPOINT win_sp")
            result.dimensions_covered = sorted({r[0] for r in rows})
    except Exception as exc:  # noqa: BLE001
        try:
            with conn.cursor() as cur_rb:
                cur_rb.execute("ROLLBACK TO SAVEPOINT win_sp")
                cur_rb.execute("RELEASE SAVEPOINT win_sp")
        except Exception:  # pragma: no cover
            try:
                conn.rollback()
            except Exception:
                pass
        result.error = f"aggregate failed: {str(exc)[:200]}"
        _metric_inc(_M_ERRORS, "window", metric_key)
        log.error(
            "metric_aggregate_failed",
            extra={
                "metric_key": metric_key,
                "window_start": window_start.isoformat(),
                "reason": str(exc)[:200],
            },
        )
    return result


# ---------------------------------------------------------------------------
# Substrate-presence sentinel — skip cleanly when voc_complaints empty.
# ---------------------------------------------------------------------------


def _substrate_has_rows(conn, log: logging.Logger) -> bool:
    """Return True iff voc_complaints.case has at least one row.

    Used to skip the rollup gracefully on a brand-new env (G-guard
    sentinel-skip pattern — same as M16-G5 freshness sentinel).
    """
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM voc_complaints.case LIMIT 1")
            return cur.fetchone() is not None
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "substrate_check_failed",
            extra={"reason": str(exc)[:200]},
        )
        return False


# ---------------------------------------------------------------------------
# Typer CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="m28-rollup-compute",
    help=(
        "M28 voc_metrics rollup compute (v1-slim). Subcommands: "
        "compute-daily | compute-weekly | compute-monthly. Idempotent UPSERT."
    ),
    add_completion=False,
)


def _parse_date_str(s: Optional[str], default: date) -> date:
    if s is None or not s.strip():
        return default
    try:
        return date.fromisoformat(s.strip())
    except ValueError as exc:
        raise typer.BadParameter(f"invalid ISO date '{s}': {exc}")


@app.command("compute-daily")
def cli_compute_daily(
    date_str: Optional[str] = typer.Option(
        None,
        "--date",
        help="ISO date (YYYY-MM-DD). Default: today UTC.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Compute but do NOT UPSERT. Counts written-would-be in summary.",
    ),
) -> None:
    """Compute daily rollups for one date. Idempotent UPSERT."""
    log = setup_worker_logging("m28-rollup-compute")
    start = time.monotonic()

    target_date = _parse_date_str(date_str, default=datetime.now(timezone.utc).date())
    summary = M28RollupComputeSummary(
        mode="compute-daily",
        dry_run=dry_run,
        rollup_target=target_date.isoformat(),
    )

    conn = None
    try:
        try:
            conn = _get_pg_conn()
        except Exception as exc:  # noqa: BLE001
            summary.status = "error"
            summary.error = f"DB connect failed: {str(exc)[:200]}"
            log.error("db_connect_failed", extra={"reason": str(exc)[:200]})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

        if not _try_advisory_lock(conn):
            summary.status = "lock_not_acquired"
            summary.errors.append(f"advisory_lock({_ADVISORY_LOCK_KEY}) held")
            log.info("lock_not_acquired", extra={"lock": _ADVISORY_LOCK_KEY})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            if not _substrate_has_rows(conn, log):
                summary.status = "sentinel_skip"
                summary.errors.append("voc_complaints.case empty — rollup skipped (sentinel)")
                log.info(
                    "substrate_empty_skip",
                    extra={"target_date": target_date.isoformat()},
                )
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.OK)

            log.info(
                "compute_daily_start",
                extra={
                    "target_date": target_date.isoformat(),
                    "dry_run": dry_run,
                    "metrics": list(_METRIC_KEYS),
                },
            )

            had_error = False
            for mk in _METRIC_KEYS:
                res = _compute_one_metric_daily(
                    conn,
                    target_date,
                    mk,
                    dry_run=dry_run,
                    log=log,
                )
                summary.per_metric[mk] = {
                    "rows_written": res.rows_written,
                    "rows_skipped": res.rows_skipped,
                    "error": res.error,
                    "dimensions_covered": res.dimensions_covered,
                }
                summary.rows_written += res.rows_written
                summary.rows_skipped += res.rows_skipped
                if res.error:
                    had_error = True
                    summary.errors.append(f"{mk}: {res.error}")

            if not dry_run:
                try:
                    conn.commit()
                except Exception as exc:  # noqa: BLE001
                    try:
                        conn.rollback()
                    except Exception:  # pragma: no cover
                        pass
                    had_error = True
                    summary.errors.append(f"commit failed: {str(exc)[:200]}")
                    log.error(
                        "daily_commit_failed",
                        extra={"reason": str(exc)[:200]},
                    )

            if dry_run:
                summary.status = "dry_run"
            elif had_error and summary.rows_written == 0:
                summary.status = "error"
            elif had_error:
                summary.status = "partial"
            else:
                summary.status = "ok"
        finally:
            _release_advisory_lock(conn)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover
                pass

    summary.duration_seconds = time.monotonic() - start
    log.info(
        "compute_daily_done",
        extra={
            "status": summary.status,
            "rows_written": summary.rows_written,
            "rows_skipped": summary.rows_skipped,
            "target_date": target_date.isoformat(),
            "duration_s": summary.duration_seconds,
        },
    )
    emit_summary(summary)
    if summary.status == "error":
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


@app.command("compute-weekly")
def cli_compute_weekly(
    week_start_str: Optional[str] = typer.Option(
        None,
        "--week-start",
        help="ISO date of the Monday that starts the week. Default: last Monday UTC.",
    ),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Aggregate 7 days of daily_rollup → one row per (dim, metric) in weekly_rollup."""
    log = setup_worker_logging("m28-rollup-compute")
    start = time.monotonic()

    today = datetime.now(timezone.utc).date()
    # Default = Monday of last completed week (8-14 days ago).
    default_monday = today - timedelta(days=today.weekday() + 7)
    week_start = _parse_date_str(week_start_str, default=default_monday)
    if week_start.weekday() != 0:
        raise typer.BadParameter(f"--week-start must be a Monday (got {week_start} weekday={week_start.weekday()})")
    week_end = week_start + timedelta(days=7)  # exclusive

    summary = M28RollupComputeSummary(
        mode="compute-weekly",
        dry_run=dry_run,
        rollup_target=week_start.isoformat(),
    )

    conn = None
    try:
        try:
            conn = _get_pg_conn()
        except Exception as exc:  # noqa: BLE001
            summary.status = "error"
            summary.error = f"DB connect failed: {str(exc)[:200]}"
            log.error("db_connect_failed", extra={"reason": str(exc)[:200]})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

        if not _try_advisory_lock(conn):
            summary.status = "lock_not_acquired"
            summary.errors.append(f"advisory_lock({_ADVISORY_LOCK_KEY}) held")
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            log.info(
                "compute_weekly_start",
                extra={
                    "week_start": week_start.isoformat(),
                    "week_end_exclusive": week_end.isoformat(),
                    "dry_run": dry_run,
                },
            )

            had_error = False
            for mk in _METRIC_KEYS:
                res = _compute_window_aggregate(
                    conn,
                    window_start=week_start,
                    window_end_exclusive=week_end,
                    metric_key=mk,
                    upsert_sql=_WEEKLY_UPSERT_SQL,
                    target_col_value=week_start,
                    dry_run=dry_run,
                    log=log,
                )
                summary.per_metric[mk] = {
                    "rows_written": res.rows_written,
                    "rows_skipped": res.rows_skipped,
                    "error": res.error,
                    "dimensions_covered": res.dimensions_covered,
                }
                summary.rows_written += res.rows_written
                summary.rows_skipped += res.rows_skipped
                if res.error:
                    had_error = True
                    summary.errors.append(f"{mk}: {res.error}")

            if not dry_run:
                try:
                    conn.commit()
                except Exception as exc:  # noqa: BLE001
                    try:
                        conn.rollback()
                    except Exception:  # pragma: no cover
                        pass
                    had_error = True
                    summary.errors.append(f"commit failed: {str(exc)[:200]}")

            if dry_run:
                summary.status = "dry_run"
            elif had_error and summary.rows_written == 0:
                summary.status = "error"
            elif had_error:
                summary.status = "partial"
            else:
                summary.status = "ok"
        finally:
            _release_advisory_lock(conn)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover
                pass

    summary.duration_seconds = time.monotonic() - start
    log.info(
        "compute_weekly_done",
        extra={
            "status": summary.status,
            "rows_written": summary.rows_written,
            "week_start": week_start.isoformat(),
            "duration_s": summary.duration_seconds,
        },
    )
    emit_summary(summary)
    if summary.status == "error":
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


@app.command("compute-monthly")
def cli_compute_monthly(
    month_start_str: Optional[str] = typer.Option(
        None,
        "--month-start",
        help="ISO date — 1st of month. Default: 1st of last month UTC.",
    ),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Aggregate daily_rollup over month-start to next-month-start → monthly_rollup."""
    log = setup_worker_logging("m28-rollup-compute")
    start = time.monotonic()

    today = datetime.now(timezone.utc).date()
    # Default = first day of last month.
    if today.month == 1:
        default_month_start = date(today.year - 1, 12, 1)
    else:
        default_month_start = date(today.year, today.month - 1, 1)
    month_start = _parse_date_str(month_start_str, default=default_month_start)
    if month_start.day != 1:
        raise typer.BadParameter(f"--month-start must be the 1st of a month (got {month_start})")
    # Compute exclusive end = first day of next month.
    if month_start.month == 12:
        month_end_exclusive = date(month_start.year + 1, 1, 1)
    else:
        month_end_exclusive = date(month_start.year, month_start.month + 1, 1)

    summary = M28RollupComputeSummary(
        mode="compute-monthly",
        dry_run=dry_run,
        rollup_target=month_start.isoformat(),
    )

    conn = None
    try:
        try:
            conn = _get_pg_conn()
        except Exception as exc:  # noqa: BLE001
            summary.status = "error"
            summary.error = f"DB connect failed: {str(exc)[:200]}"
            log.error("db_connect_failed", extra={"reason": str(exc)[:200]})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

        if not _try_advisory_lock(conn):
            summary.status = "lock_not_acquired"
            summary.errors.append(f"advisory_lock({_ADVISORY_LOCK_KEY}) held")
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            log.info(
                "compute_monthly_start",
                extra={
                    "month_start": month_start.isoformat(),
                    "month_end_exclusive": month_end_exclusive.isoformat(),
                    "dry_run": dry_run,
                },
            )

            had_error = False
            for mk in _METRIC_KEYS:
                res = _compute_window_aggregate(
                    conn,
                    window_start=month_start,
                    window_end_exclusive=month_end_exclusive,
                    metric_key=mk,
                    upsert_sql=_MONTHLY_UPSERT_SQL,
                    target_col_value=month_start,
                    dry_run=dry_run,
                    log=log,
                )
                summary.per_metric[mk] = {
                    "rows_written": res.rows_written,
                    "rows_skipped": res.rows_skipped,
                    "error": res.error,
                    "dimensions_covered": res.dimensions_covered,
                }
                summary.rows_written += res.rows_written
                summary.rows_skipped += res.rows_skipped
                if res.error:
                    had_error = True
                    summary.errors.append(f"{mk}: {res.error}")

            if not dry_run:
                try:
                    conn.commit()
                except Exception as exc:  # noqa: BLE001
                    try:
                        conn.rollback()
                    except Exception:  # pragma: no cover
                        pass
                    had_error = True
                    summary.errors.append(f"commit failed: {str(exc)[:200]}")

            if dry_run:
                summary.status = "dry_run"
            elif had_error and summary.rows_written == 0:
                summary.status = "error"
            elif had_error:
                summary.status = "partial"
            else:
                summary.status = "ok"
        finally:
            _release_advisory_lock(conn)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover
                pass

    summary.duration_seconds = time.monotonic() - start
    log.info(
        "compute_monthly_done",
        extra={
            "status": summary.status,
            "rows_written": summary.rows_written,
            "month_start": month_start.isoformat(),
            "duration_s": summary.duration_seconds,
        },
    )
    emit_summary(summary)
    if summary.status == "error":
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
