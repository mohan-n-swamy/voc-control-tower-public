"""voc_metrics_orders_count_sync — M28 DPMO denominator worker (Phase 2, 2026-05-15).

Pulls daily order counts from Snowflake STAGING.PROD_ORDER_DB.ORDERS (STATUS=6 =
completed), buckets on IST date, and UPSERTs into voc_metrics.daily_rollup
with metric_key='orders_count'.

Sibling to src/workers/m28_rollup_compute.py:
  - m28_rollup_compute writes the NUMERATOR (dpmo_numerator + 4 other keys)
    from voc_complaints.case + nps.response.
  - THIS worker writes the DENOMINATOR (orders_count) from Snowflake ORDERS.

The two paths are intentionally separate (different sources, writers, cadence)
but both target the same wide-format table. Downstream API composes the DPMO
ratio: dpmo_numerator / (86 * orders_count) * 1,000,000.

Cadence: hourly *:30 UTC. Backfill on cold-start (--mode backfill --days 90).
Auth: SnowflakeClient PAT. Writer role: voc_metrics_writer (sole writer per
mig 086 single-writer canon).

Empty-day convention LOCKED 2026-05-15: every IST date in window emits a row,
even on 0-orders days (sample_size=0). Distinguishes "0 orders happened" from
"data hasn't synced yet" for downstream DPMO ratio.

Spec: docs/plans/voc_metrics-orders-count-sync-spec.md
Stress-test: .stress-test-temp/2026-05-15-orders-count-sync/iteration-1.md

Exit codes (src.workers._cli.ExitCode):
  0 = ok           | 1 = upstream-error (Snowflake)
  2 = data-error   | 3 = config-error (env / DB unreachable / role)
"""

from __future__ import annotations

import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import M28OrdersCountSyncSummary

try:  # pragma: no cover
    from prometheus_client import Counter
except ImportError:  # pragma: no cover
    Counter = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SOURCE = "snowflake:STAGING.PROD_ORDER_DB.ORDERS"

# Advisory-lock key — distinct from m28_rollup_compute (824).
# Sibling worker; both touch voc_metrics.daily_rollup but for different
# metric_keys, so they MAY run concurrently. Distinct keys = no false block.
_ADVISORY_LOCK_KEY = 825

# Sentinel for the 'overall' dimension; matches m28_rollup_compute._OVERALL_SENTINEL.
# mig 086 dimension_value column is NOT NULL.
_OVERALL_SENTINEL = "_overall_"

_METRIC_KEY = "orders_count"

# Default windows.
_DEFAULT_WINDOW_INCREMENTAL = 3  # last 3 IST days re-pulled hourly (catches late completions)
_DEFAULT_WINDOW_BACKFILL = 90  # cold-start bootstrap

# Pre-flight smoke test SQL (Q5 hardening — catches column/table drift fast).
_SMOKE_SQL = "SELECT 1 FROM STAGING.PROD_ORDER_DB.ORDERS WHERE STATUS = 6 LIMIT 1"

# Main bucketing query. Snowflake server-side IST conversion + DATE() truncation.
# IMPORTANT: COUNT(*) only — no PII columns selected. STATUS=6 universe matches M10.
# Parametrised window_days via Python str.format (Snowflake REST API has no
# named-parameter binding via PAT, mirrors customer_360_sync._SF_QUERY pattern).
_BUCKET_SQL_TEMPLATE = """
SELECT
    DATE(CONVERT_TIMEZONE('UTC','Asia/Kolkata', COMPLETED_ON)) AS BUCKET_DATE_IST,
    COUNT(*) AS ORDER_COUNT
FROM STAGING.PROD_ORDER_DB.ORDERS
WHERE COMPLETED_ON >= DATEADD('day', -{window_days}, CURRENT_TIMESTAMP())
  AND COMPLETED_ON IS NOT NULL
  AND STATUS = 6
GROUP BY bucket_date_ist
ORDER BY bucket_date_ist DESC
""".strip()

# Postgres upsert into voc_metrics.daily_rollup.
# PK = (rollup_date, dimension, dimension_value, metric_key); full UPSERT on conflict.
_UPSERT_SQL = """
INSERT INTO voc_metrics.daily_rollup (
    rollup_date, dimension, dimension_value, metric_key,
    metric_value, sample_size, computed_at
)
VALUES (%s::date, 'overall', %s, %s, %s::numeric, %s::int, NOW())
ON CONFLICT (rollup_date, dimension, dimension_value, metric_key)
DO UPDATE SET
    metric_value = EXCLUDED.metric_value,
    sample_size  = EXCLUDED.sample_size,
    computed_at  = NOW()
""".strip()


# ---------------------------------------------------------------------------
# Prometheus counters (best-effort)
# ---------------------------------------------------------------------------


if Counter is not None:  # pragma: no cover
    _M_ROWS_WRITTEN = Counter(
        "voc_metrics_orders_count_rows_written_total",
        "voc_metrics orders_count rows written",
    )
    _M_ERRORS = Counter(
        "voc_metrics_orders_count_errors_total",
        "voc_metrics orders_count errors by kind",
        ["kind"],
    )
else:  # pragma: no cover
    _M_ROWS_WRITTEN = _M_ERRORS = None


def _metric_inc(metric, labels: Optional[dict] = None, n: int = 1) -> None:
    """Best-effort metric increment; never raises."""
    if metric is None or n == 0:
        return
    try:
        if labels:
            metric.labels(**labels).inc(n)
        else:
            metric.inc(n)
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# DB connection — voc_metrics_writer (sole writer on voc_metrics.*)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_metrics_writer via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved (patch this function, not the lib).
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
# Snowflake client + queries
# ---------------------------------------------------------------------------


def _build_snowflake_client():
    """Build SnowflakeClient from env vars. Raises ValueError on missing config.

    Mirrors src.workers.orders_sync._build_snowflake_client(); same env keys.
    """
    from src.lib.snowflake_client import SnowflakeClient

    account = os.environ.get("SNOWFLAKE_ACCOUNT", "")
    pat = os.environ.get("SNOWFLAKE_PAT", "")
    warehouse = os.environ.get("SNOWFLAKE_WAREHOUSE", "PRD_REPORTING_WH")
    role = os.environ.get("SNOWFLAKE_ROLE", "SYSADMIN")

    missing = [
        k
        for k, v in [
            ("SNOWFLAKE_ACCOUNT", account),
            ("SNOWFLAKE_PAT", pat),
        ]
        if not v
    ]
    if missing:
        raise ValueError(f"Missing Snowflake env vars: {', '.join(missing)}")

    return SnowflakeClient(account=account, pat=pat, warehouse=warehouse, role=role)


def _snowflake_smoke_test(sfc, log: logging.Logger) -> None:
    """Pre-flight: run a cheap probe against STAGING.PROD_ORDER_DB.ORDERS.

    Fast-fail when STATUS column / COMPLETED_ON column / table name has
    drifted upstream. Raises on failure; caller maps to exit 2 (data-error).
    """
    log.info("smoke_test_start", extra={"sql": _SMOKE_SQL})
    # nocache=True — smoke must hit the live table; we don't want a 5-min-old
    # cached "ok" to mask a fresh schema drift.
    sfc.query(_SMOKE_SQL, timeout_s=20, nocache=True)
    log.info("smoke_test_ok")


def _pull_snowflake_buckets(sfc, window_days: int, log: logging.Logger) -> list[tuple[date, int]]:
    """Run the IST-bucketed COUNT(*) query and return [(bucket_date, count), ...].

    Uses nocache=True — steady-state hourly pull must not be masked by the
    5-min in-memory cache (Snowflake server-side cache is the floor we accept).
    """
    sql = _BUCKET_SQL_TEMPLATE.format(window_days=window_days)
    log.info("snowflake_pull_start", extra={"window_days": window_days})

    result = sfc.query(sql, timeout_s=120, nocache=True)
    raw_rows = result.rows

    log.info(
        "snowflake_pull_done",
        extra={"rows": len(raw_rows), "elapsed_ms": result.elapsed_ms},
    )

    buckets: list[tuple[date, int]] = []
    for r in raw_rows:
        bucket_raw, count_raw = r[0], r[1]
        if bucket_raw is None:
            # Defensive: WHERE clause filters NULL COMPLETED_ON but
            # belt+braces — drop any NULL bucket_date_ist that slips past.
            log.warning("null_bucket_row_dropped")
            continue
        # Snowflake REST API serializes DATE inconsistently depending on driver
        # path: native python connector returns datetime.date; REST path returns
        # epoch-day-int-string ("20508" = days since 1970-01-01). M7 roster_sync
        # has the same gotcha (roster_sync.py:86-88). Try ISO first, fall back
        # to epoch-day, then drop the row.
        bucket_d: Optional[date] = None
        if isinstance(bucket_raw, date):
            bucket_d = bucket_raw
        else:
            raw_s = str(bucket_raw).strip()
            try:
                bucket_d = date.fromisoformat(raw_s)
            except (ValueError, TypeError):
                try:
                    bucket_d = date(1970, 1, 1) + timedelta(days=int(raw_s))
                except (ValueError, TypeError) as exc:
                    log.warning(
                        "bad_bucket_format_dropped",
                        extra={"raw": raw_s[:50], "reason": str(exc)},
                    )
                    continue
        try:
            count_int = int(count_raw)
        except (ValueError, TypeError):
            log.warning("bad_count_format_dropped", extra={"raw": str(count_raw)[:50]})
            continue
        buckets.append((bucket_d, count_int))

    return buckets


# ---------------------------------------------------------------------------
# IST window helpers
# ---------------------------------------------------------------------------


def _ist_today() -> date:
    """Today's date in IST (Asia/Kolkata is fixed UTC+05:30 — no DST)."""
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()


def _window_dates(today_ist: date, window_days: int) -> list[date]:
    """Return ordered list of IST dates in [today - window_days + 1, today].

    These are the dates we EXPECT to find buckets for. Any date in this
    range without a Snowflake match is zero-filled per empty-day convention.
    """
    if window_days <= 0:
        return []
    return [today_ist - timedelta(days=i) for i in range(window_days - 1, -1, -1)]


# ---------------------------------------------------------------------------
# UPSERT
# ---------------------------------------------------------------------------


def _upsert_buckets(
    conn,
    buckets_by_date: dict[date, int],
    expected_dates: list[date],
    bucket_filter: Optional[date],
    log: logging.Logger,
) -> tuple[int, int]:
    """UPSERT one row per expected_date.

    Args:
      buckets_by_date: {bucket_date: count} from Snowflake (only dates with orders).
      expected_dates: full IST window — every date here gets a row.
      bucket_filter: if set, only upsert this single date (surgical re-pull).

    Returns:
      (rows_written, rows_zero_filled)
    """
    rows_written = 0
    rows_zero_filled = 0
    target_dates = (
        [d for d in expected_dates if d == bucket_filter] if bucket_filter is not None else list(expected_dates)
    )

    with conn.cursor() as cur:
        for target_date in target_dates:
            count = buckets_by_date.get(target_date, 0)
            is_zero_fill = target_date not in buckets_by_date
            try:
                cur.execute(
                    _UPSERT_SQL,
                    (target_date, _OVERALL_SENTINEL, _METRIC_KEY, count, count),
                )
            except Exception as exc:
                log.error(
                    "upsert_failed",
                    extra={
                        "bucket_date": target_date.isoformat(),
                        "reason": str(exc)[:200],
                    },
                )
                raise
            rows_written += 1
            if is_zero_fill:
                rows_zero_filled += 1

    # Note: any Snowflake buckets that fell OUTSIDE expected_dates (rare:
    # Snowflake reported a date older than window_days because of clock skew)
    # are intentionally ignored. The expected_dates window is the source of
    # truth for what gets persisted.
    return rows_written, rows_zero_filled


# ---------------------------------------------------------------------------
# Typer CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="voc-metrics-orders-count-sync",
    help=(
        "M28 voc_metrics DPMO denominator worker. Pulls daily order counts "
        "from Snowflake STAGING.PROD_ORDER_DB.ORDERS (STATUS=6, IST-bucketed) and "
        "UPSERTs into voc_metrics.daily_rollup metric_key='orders_count'."
    ),
    add_completion=False,
)


def _parse_bucket(s: Optional[str]) -> Optional[date]:
    if s is None or not s.strip():
        return None
    try:
        return date.fromisoformat(s.strip())
    except ValueError as exc:
        raise typer.BadParameter(f"invalid ISO date '{s}': {exc}")


@app.command()
def main(
    mode: str = typer.Option(
        "incremental",
        "--mode",
        help="incremental (default; --days 3 default) or backfill (--days 90 default).",
    ),
    days: Optional[int] = typer.Option(
        None,
        "--days",
        help=(
            f"Snowflake lookback in days. "
            f"Defaults: incremental={_DEFAULT_WINDOW_INCREMENTAL}, "
            f"backfill={_DEFAULT_WINDOW_BACKFILL}."
        ),
    ),
    bucket: Optional[str] = typer.Option(
        None,
        "--bucket",
        help="ISO date (YYYY-MM-DD) to upsert. Filters the pulled set to one date.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Pull from Snowflake + log; no Postgres UPSERT.",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        help="DEBUG | INFO | WARNING | ERROR",
    ),
) -> None:
    """voc-metrics-orders-count-sync entry point.

    Steady-state: run with no args (incremental, --days 3).
    Cold-start: --mode backfill --days 90.
    """
    log = setup_worker_logging("voc-metrics-orders-count-sync")
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    start = time.monotonic()

    if mode not in {"incremental", "backfill"}:
        log.error("config_error", extra={"reason": f"invalid mode: {mode!r}"})
        summary = M28OrdersCountSyncSummary(
            mode="incremental",  # type: ignore[arg-type]
            status="error",
            error=f"Invalid --mode '{mode}'. Must be 'incremental' or 'backfill'.",
        )
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    window_days = (
        days
        if days is not None and days > 0
        else (_DEFAULT_WINDOW_INCREMENTAL if mode == "incremental" else _DEFAULT_WINDOW_BACKFILL)
    )

    bucket_filter = _parse_bucket(bucket)

    summary = M28OrdersCountSyncSummary(
        mode=mode,  # type: ignore[arg-type]
        dry_run=dry_run,
        window_days=window_days,
        bucket_filter=bucket_filter.isoformat() if bucket_filter else None,
    )

    log.info(
        "start",
        extra={
            "mode": mode,
            "window_days": window_days,
            "bucket_filter": summary.bucket_filter,
            "dry_run": dry_run,
        },
    )

    # ---------------------------------------------------------------------
    # 1. DB connect (voc_metrics_writer)
    # ---------------------------------------------------------------------
    conn = None
    try:
        try:
            conn = _get_pg_conn()
        except Exception as exc:  # noqa: BLE001
            summary.status = "error"
            summary.error = f"DB connect failed: {str(exc)[:200]}"
            log.error("db_connect_failed", extra={"reason": str(exc)[:200]})
            _metric_inc(_M_ERRORS, {"kind": "config"})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

        # ---------------------------------------------------------------------
        # 2. Advisory lock (race-safe)
        # ---------------------------------------------------------------------
        if not _try_advisory_lock(conn):
            summary.status = "lock_not_acquired"
            summary.errors.append(f"advisory_lock({_ADVISORY_LOCK_KEY}) held")
            log.info("lock_not_acquired", extra={"lock_key": _ADVISORY_LOCK_KEY})
            summary.duration_seconds = time.monotonic() - start
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            # -----------------------------------------------------------------
            # 3. Snowflake client + smoke test + bucketing pull
            # -----------------------------------------------------------------
            from src.lib.snowflake_client import (
                SnowflakeAuthError,
                SnowflakeClientError,
                SnowflakeConnectionError,
                SnowflakePermissionError,
            )

            try:
                sfc = _build_snowflake_client()
            except ValueError as exc:
                summary.status = "error"
                summary.error = f"Snowflake config: {str(exc)[:200]}"
                log.error("snowflake_config_missing", extra={"reason": str(exc)[:200]})
                _metric_inc(_M_ERRORS, {"kind": "config"})
                summary.duration_seconds = time.monotonic() - start
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.CONFIG)

            # Pre-flight smoke (catches schema drift fast)
            try:
                _snowflake_smoke_test(sfc, log)
            except (SnowflakeAuthError, SnowflakePermissionError, SnowflakeConnectionError) as exc:
                summary.status = "error"
                summary.error = f"Snowflake smoke failed (auth/network): {str(exc)[:200]}"
                log.error("snowflake_smoke_failed", extra={"reason": str(exc)[:200]})
                _metric_inc(_M_ERRORS, {"kind": "snowflake"})
                summary.duration_seconds = time.monotonic() - start
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.UPSTREAM)
            except SnowflakeClientError as exc:
                # Includes column/table not found — definitively a data-error.
                summary.status = "error"
                summary.error = f"Snowflake smoke failed (schema drift): {str(exc)[:200]}"
                log.error("snowflake_smoke_schema_drift", extra={"reason": str(exc)[:200]})
                _metric_inc(_M_ERRORS, {"kind": "snowflake"})
                summary.duration_seconds = time.monotonic() - start
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.DATA)

            # Real bucket pull
            try:
                snowflake_rows = _pull_snowflake_buckets(sfc, window_days, log)
            except (SnowflakeAuthError, SnowflakePermissionError, SnowflakeConnectionError) as exc:
                summary.status = "error"
                summary.error = f"Snowflake pull failed: {str(exc)[:200]}"
                log.error("snowflake_pull_failed", extra={"reason": str(exc)[:200]})
                _metric_inc(_M_ERRORS, {"kind": "snowflake"})
                summary.duration_seconds = time.monotonic() - start
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.UPSTREAM)
            except SnowflakeClientError as exc:
                summary.status = "error"
                summary.error = f"Snowflake error: {str(exc)[:200]}"
                log.error("snowflake_pull_error", extra={"reason": str(exc)[:200]})
                _metric_inc(_M_ERRORS, {"kind": "snowflake"})
                summary.duration_seconds = time.monotonic() - start
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.UPSTREAM)

            summary.snowflake_rows_returned = len(snowflake_rows)
            buckets_by_date = {d: c for d, c in snowflake_rows}

            # -----------------------------------------------------------------
            # 4. Build expected IST date window + UPSERT
            # -----------------------------------------------------------------
            today_ist = _ist_today()
            expected_dates = _window_dates(today_ist, window_days)
            log.info(
                "expected_dates",
                extra={
                    "first": expected_dates[0].isoformat() if expected_dates else None,
                    "last": expected_dates[-1].isoformat() if expected_dates else None,
                    "count": len(expected_dates),
                },
            )

            if dry_run:
                # Count what we WOULD write without doing the UPSERT.
                target = [d for d in expected_dates if d == bucket_filter] if bucket_filter else list(expected_dates)
                summary.rows_written = len(target)
                summary.rows_zero_filled = sum(1 for d in target if d not in buckets_by_date)
                summary.status = "dry_run"
                log.info(
                    "dry_run_done",
                    extra={
                        "would_write": summary.rows_written,
                        "would_zero_fill": summary.rows_zero_filled,
                    },
                )
            else:
                try:
                    rows_written, rows_zero_filled = _upsert_buckets(
                        conn,
                        buckets_by_date=buckets_by_date,
                        expected_dates=expected_dates,
                        bucket_filter=bucket_filter,
                        log=log,
                    )
                    conn.commit()
                except Exception as exc:  # noqa: BLE001
                    try:
                        conn.rollback()
                    except Exception:  # pragma: no cover
                        pass
                    summary.status = "error"
                    summary.error = f"UPSERT failed: {str(exc)[:200]}"
                    log.error("upsert_batch_failed", extra={"reason": str(exc)[:200]})
                    _metric_inc(_M_ERRORS, {"kind": "postgres"})
                    summary.duration_seconds = time.monotonic() - start
                    emit_summary(summary)
                    raise typer.Exit(code=ExitCode.DATA)

                summary.rows_written = rows_written
                summary.rows_zero_filled = rows_zero_filled
                summary.status = "ok"
                _metric_inc(_M_ROWS_WRITTEN, n=rows_written)
                log.info(
                    "upsert_batch_done",
                    extra={
                        "rows_written": rows_written,
                        "rows_zero_filled": rows_zero_filled,
                    },
                )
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
        "done",
        extra={
            "status": summary.status,
            "rows_written": summary.rows_written,
            "rows_zero_filled": summary.rows_zero_filled,
            "duration_s": summary.duration_seconds,
        },
    )
    emit_summary(summary)
    if summary.status == "error":
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
