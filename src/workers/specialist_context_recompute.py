"""
specialist-context-recompute worker — M5d.

Materialises specialist.context_aggregate for all active FieldSpecialist.

Per specialist-context-percentiles.md §4 (locked 2026-05-08):
  Source:   GOLD.LOGISTICS.SPECIALIST_SCORECARD
  Target:   specialist.context_aggregate (one row per FieldSpecialist, UPSERT on specialist_id)
  Cadence:  daily at 03:00 IST (before the 04:00 scorecard sync so data is fresh)
  Budget:   ~3000 active FieldSpecialist × 1 Snowflake query each = 5-10 min total

Invocation:
    python -m src.workers.specialist_context_recompute [options]

Options:
    --specialist-id <id>   Single-FieldSpecialist smoke run (omit for all active FieldSpecialist)
    --days <int>       Lookback window in days (default 150 = 5 months)
    --dry-run          Compute but do not write to Postgres

Exit codes:
    0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import SpecialistContextRecomputeSummary

# Prometheus counters — lazy-imported so the worker starts without prometheus_client
# installed in test environments.
_COUNTER_TOTAL: Optional[object] = None
_COUNTER_ERRORS: Optional[object] = None
_HISTOGRAM_DURATION: Optional[object] = None


def _init_prometheus() -> None:
    """Initialise Prometheus metrics (idempotent)."""
    global _COUNTER_TOTAL, _COUNTER_ERRORS, _HISTOGRAM_DURATION
    try:
        from prometheus_client import Counter, Histogram  # type: ignore[import]

        if _COUNTER_TOTAL is None:
            _COUNTER_TOTAL = Counter(
                "specialist_context_recompute_total",
                "Total FieldSpecialist processed by context recompute worker",
            )
        if _COUNTER_ERRORS is None:
            _COUNTER_ERRORS = Counter(
                "specialist_context_recompute_errors",
                "Errors during context recompute per FieldSpecialist",
            )
        if _HISTOGRAM_DURATION is None:
            _HISTOGRAM_DURATION = Histogram(
                "specialist_context_recompute_duration_seconds",
                "Wall-clock seconds for one full recompute run",
            )
    except ImportError:
        pass  # prometheus_client optional — metrics silently dropped


def _inc_total() -> None:
    if _COUNTER_TOTAL is not None:
        _COUNTER_TOTAL.inc()  # type: ignore[union-attr]


def _inc_errors() -> None:
    if _COUNTER_ERRORS is not None:
        _COUNTER_ERRORS.inc()  # type: ignore[union-attr]


def _observe_duration(seconds: float) -> None:
    if _HISTOGRAM_DURATION is not None:
        _HISTOGRAM_DURATION.observe(seconds)  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# Postgres helpers (psycopg sync — matches specialist_sync.py style)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_specialist_sync via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_specialist_sync", autocommit=False)


def _fetch_active_specialist_ids(conn) -> list[int]:
    """Active FieldSpecialist: status = 'active' AND is_deleted = FALSE.

    Per specialist.master schema (db/migrations/002_specialist_schema.sql:46) status
    enum is `active / probation / abscond / leaver / derostered`. Active-only
    filter excludes leavers/abscond/derostered but is_rostered is NOT in the
    filter — temp-leave FieldSpecialist still have history worth recomputing context
    over. See feedback_active_specialist_definition.md.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT specialist_id FROM specialist.master "
            "WHERE status = 'active' AND is_deleted = FALSE "
            "ORDER BY specialist_id"
        )
        return [row[0] for row in cur.fetchall()]


_UPSERT_SQL = """
INSERT INTO specialist.context_aggregate (
    specialist_id,
    computed_at,
    window_days,
    nps_n,
    nps_p25,
    nps_p50,
    nps_p75,
    nps_count_5,
    nps_pct_5,
    nps_count_low,
    nps_pct_low,
    nps_last_3,
    nps_last_3_low_count,
    nps_p50_age_gte_65,
    nps_n_age_gte_65,
    nps_p50_age_lt_65,
    prick_count_distribution,
    prick_pct_more_than_two,
    prick_pct_single,
    prick_experience_distribution,
    prick_pct_high_pain,
    prick_last_3,
    arrival_late_count,
    arrival_late_p50_min,
    arrival_late_p75_min,
    arrival_late_p95_min,
    reschedule_count,
    tasks_in_window,
    nps_p50_trend_30d_vs_prior,
    pain_pct_trend_30d_vs_prior,
    source_db,
    payload
)
VALUES (
    %(specialist_id)s,
    %(computed_at)s,
    %(window_days)s,
    %(nps_n)s,
    %(nps_p25)s,
    %(nps_p50)s,
    %(nps_p75)s,
    %(nps_count_5)s,
    %(nps_pct_5)s,
    %(nps_count_low)s,
    %(nps_pct_low)s,
    %(nps_last_3)s,
    %(nps_last_3_low_count)s,
    %(nps_p50_age_gte_65)s,
    %(nps_n_age_gte_65)s,
    %(nps_p50_age_lt_65)s,
    %(prick_count_distribution)s,
    %(prick_pct_more_than_two)s,
    %(prick_pct_single)s,
    %(prick_experience_distribution)s,
    %(prick_pct_high_pain)s,
    %(prick_last_3)s,
    %(arrival_late_count)s,
    %(arrival_late_p50_min)s,
    %(arrival_late_p75_min)s,
    %(arrival_late_p95_min)s,
    %(reschedule_count)s,
    %(tasks_in_window)s,
    %(nps_p50_trend_30d_vs_prior)s,
    %(pain_pct_trend_30d_vs_prior)s,
    %(source_db)s,
    %(payload)s
)
ON CONFLICT (specialist_id) DO UPDATE SET
    computed_at                  = EXCLUDED.computed_at,
    window_days                  = EXCLUDED.window_days,
    nps_n                        = EXCLUDED.nps_n,
    nps_p25                      = EXCLUDED.nps_p25,
    nps_p50                      = EXCLUDED.nps_p50,
    nps_p75                      = EXCLUDED.nps_p75,
    nps_count_5                  = EXCLUDED.nps_count_5,
    nps_pct_5                    = EXCLUDED.nps_pct_5,
    nps_count_low                = EXCLUDED.nps_count_low,
    nps_pct_low                  = EXCLUDED.nps_pct_low,
    nps_last_3                   = EXCLUDED.nps_last_3,
    nps_last_3_low_count         = EXCLUDED.nps_last_3_low_count,
    nps_p50_age_gte_65           = EXCLUDED.nps_p50_age_gte_65,
    nps_n_age_gte_65             = EXCLUDED.nps_n_age_gte_65,
    nps_p50_age_lt_65            = EXCLUDED.nps_p50_age_lt_65,
    prick_count_distribution     = EXCLUDED.prick_count_distribution,
    prick_pct_more_than_two      = EXCLUDED.prick_pct_more_than_two,
    prick_pct_single             = EXCLUDED.prick_pct_single,
    prick_experience_distribution = EXCLUDED.prick_experience_distribution,
    prick_pct_high_pain          = EXCLUDED.prick_pct_high_pain,
    prick_last_3                 = EXCLUDED.prick_last_3,
    arrival_late_count           = EXCLUDED.arrival_late_count,
    arrival_late_p50_min         = EXCLUDED.arrival_late_p50_min,
    arrival_late_p75_min         = EXCLUDED.arrival_late_p75_min,
    arrival_late_p95_min         = EXCLUDED.arrival_late_p95_min,
    reschedule_count             = EXCLUDED.reschedule_count,
    tasks_in_window              = EXCLUDED.tasks_in_window,
    nps_p50_trend_30d_vs_prior   = EXCLUDED.nps_p50_trend_30d_vs_prior,
    pain_pct_trend_30d_vs_prior  = EXCLUDED.pain_pct_trend_30d_vs_prior,
    source_db                    = EXCLUDED.source_db,
    payload                      = EXCLUDED.payload
"""


def _upsert_context(conn, specialist_id: int, ctx: dict, computed_at: datetime) -> None:
    """UPSERT one FieldSpecialist's context into specialist.context_aggregate.

    Idempotent: ON CONFLICT DO UPDATE ensures safe re-runs.
    JSONB columns serialised to JSON strings so psycopg passes them correctly.
    """
    import json as _json

    def _jsonb(v):
        return _json.dumps(v) if v is not None else None

    params = {
        "specialist_id": specialist_id,
        "computed_at": computed_at,
        **ctx,
        # Override JSONB fields with serialised strings
        "nps_last_3": _jsonb(ctx.get("nps_last_3")),
        "prick_count_distribution": _jsonb(ctx.get("prick_count_distribution")),
        "prick_experience_distribution": _jsonb(ctx.get("prick_experience_distribution")),
        "prick_last_3": _jsonb(ctx.get("prick_last_3")),
        "payload": _jsonb(ctx.get("payload")),
    }
    with conn.cursor() as cur:
        cur.execute(_UPSERT_SQL, params)
    conn.commit()


# ---------------------------------------------------------------------------
# Snowflake client builder
# ---------------------------------------------------------------------------


def _build_snowflake_client():
    """Build SnowflakeClient from env. Raises ValueError on missing config."""
    from src.lib.snowflake_client import SnowflakeClient

    account = os.environ.get("SNOWFLAKE_ACCOUNT", "")
    pat = os.environ.get("SNOWFLAKE_PAT", "")
    warehouse = os.environ.get("SNOWFLAKE_WAREHOUSE", "PRD_REPORTING_WH")
    role = os.environ.get("SNOWFLAKE_ROLE", "")

    missing = [
        k
        for k, v in [
            ("SNOWFLAKE_ACCOUNT", account),
            ("SNOWFLAKE_PAT", pat),
            ("SNOWFLAKE_WAREHOUSE", warehouse),
            ("SNOWFLAKE_ROLE", role),
        ]
        if not v
    ]

    if missing:
        raise ValueError(f"Missing Snowflake env vars: {', '.join(missing)}")

    return SnowflakeClient(account=account, pat=pat, warehouse=warehouse, role=role)


# ---------------------------------------------------------------------------
# Core recompute loop
# ---------------------------------------------------------------------------


def _recompute(
    specialist_ids: list[int],
    days: int,
    dry_run: bool,
    log: logging.Logger,
    pg_conn=None,
    sf_client=None,
) -> SpecialistContextRecomputeSummary:
    """Recompute context for a list of FieldSpecialist IDs.

    Args:
        specialist_ids:  FieldSpecialist IDs to process.
        days:        Lookback window days.
        dry_run:     If True, compute but skip DB writes.
        log:         Logger instance.
        pg_conn:     Open psycopg connection (or None for dry_run / injection).
        sf_client:   SnowflakeClient instance (or None → built from env).

    Returns:
        SpecialistContextRecomputeSummary.
    """
    from src.lib.snowflake_client import SnowflakeClientError

    if sf_client is None:
        sf_client = _build_snowflake_client()

    errors: list[str] = []
    succeeded = 0
    failed = 0
    small_sample = 0
    computed_at = datetime.now(tz=timezone.utc)

    for idx, emid in enumerate(specialist_ids):
        _inc_total()
        try:
            ctx = sf_client.compute_specialist_context(specialist_id=emid, days=days)

            # Track small-sample
            if ctx.get("nps_n", 0) < 5:
                small_sample += 1

            if not dry_run and pg_conn is not None:
                _upsert_context(pg_conn, emid, ctx, computed_at)

            succeeded += 1

        except (SnowflakeClientError, Exception) as exc:  # noqa: BLE001
            _inc_errors()
            failed += 1
            err_msg = f"specialist_id={emid}: {exc}"
            errors.append(err_msg)
            log.error(
                "specialist_context_recompute_error",
                extra={"specialist_id": emid, "error": str(exc)},
            )
            # Continue — partial failure must not abort the run

        # Progress log every 100 FieldSpecialist
        if (idx + 1) % 100 == 0:
            log.info(
                "specialist_context_recompute_progress",
                extra={
                    "processed": idx + 1,
                    "total": len(specialist_ids),
                    "succeeded": succeeded,
                    "failed": failed,
                },
            )

    return SpecialistContextRecomputeSummary(
        specialists_attempted=len(specialist_ids),
        specialists_succeeded=succeeded,
        specialists_failed=failed,
        specialists_small_sample=small_sample,
        errors=errors,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

app = typer.Typer(
    name="specialist-context-recompute",
    help="Materialise specialist.context_aggregate from GOLD.LOGISTICS.SPECIALIST_SCORECARD. See M5d.",
    add_completion=False,
)


@app.command()
def main(
    specialist_id: Optional[int] = typer.Option(
        None,
        "--specialist-id",
        help="Single FieldSpecialist ID for smoke run. Omit for all active FieldSpecialist.",
    ),
    days: int = typer.Option(
        150,
        "--days",
        help="Lookback window in days (default 150 = 5 months).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Compute Snowflake metrics but skip Postgres writes.",
    ),
) -> None:
    """Recompute specialist.context_aggregate for all (or one) active FieldSpecialist."""
    _init_prometheus()
    log = setup_worker_logging("specialist-context-recompute")

    log.info(
        "specialist_context_recompute_start",
        extra={"specialist_id": specialist_id, "days": days, "dry_run": dry_run},
    )

    run_start = time.monotonic()

    # -------------------------------------------------------------------------
    # Build Snowflake client — config-error fast-exit
    # -------------------------------------------------------------------------
    try:
        sf_client = _build_snowflake_client()
    except ValueError as exc:
        summary = SpecialistContextRecomputeSummary(
            errors=[f"Snowflake config error: {exc}"],
        )
        log.error("specialist_context_recompute_config_error", extra={"error": str(exc)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # -------------------------------------------------------------------------
    # Determine FieldSpecialist ID list
    # -------------------------------------------------------------------------
    if specialist_id is not None:
        specialist_ids = [specialist_id]
    else:
        if dry_run:
            # In dry-run without a single ID, skip DB lookup — return empty list note
            log.info("specialist_context_recompute_dry_run_no_db")
            summary = SpecialistContextRecomputeSummary(
                errors=["dry_run=True + no --specialist-id: skipped DB lookup for FieldSpecialist list"],
            )
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        # Live path: fetch active IDs from Postgres
        try:
            pg_conn = _get_pg_conn()
        except Exception as exc:
            summary = SpecialistContextRecomputeSummary(
                errors=[f"Postgres connection failed: {exc}"],
            )
            log.error("specialist_context_recompute_db_error", extra={"error": str(exc)})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.UPSTREAM)

        try:
            specialist_ids = _fetch_active_specialist_ids(pg_conn)
        except Exception as exc:
            summary = SpecialistContextRecomputeSummary(
                errors=[f"Failed to fetch active FieldSpecialist IDs: {exc}"],
            )
            log.error("specialist_context_recompute_db_error", extra={"error": str(exc)})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.UPSTREAM)

    log.info(
        "specialist_context_recompute_ids_loaded",
        extra={"count": len(specialist_ids), "days": days},
    )

    # -------------------------------------------------------------------------
    # Recompute loop
    # -------------------------------------------------------------------------
    pg_conn_for_upsert = None
    if not dry_run and specialist_id is not None:
        # Single-FieldSpecialist path also needs a DB connection for writes
        try:
            pg_conn_for_upsert = _get_pg_conn()
        except Exception as exc:
            summary = SpecialistContextRecomputeSummary(
                errors=[f"Postgres connection failed: {exc}"],
            )
            log.error("specialist_context_recompute_db_error", extra={"error": str(exc)})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.UPSTREAM)
    elif not dry_run:
        # All-specialist live path: pg_conn already open from ID fetch above
        pg_conn_for_upsert = pg_conn  # type: ignore[assignment]

    try:
        summary = _recompute(
            specialist_ids=specialist_ids,
            days=days,
            dry_run=dry_run,
            log=log,
            pg_conn=pg_conn_for_upsert,
            sf_client=sf_client,
        )
    finally:
        if pg_conn_for_upsert is not None:
            try:
                pg_conn_for_upsert.close()
            except Exception:
                pass

    elapsed = time.monotonic() - run_start
    summary.duration_seconds = round(elapsed, 2)
    _observe_duration(elapsed)

    log.info(
        "specialist_context_recompute_done",
        extra={
            "attempted": summary.specialists_attempted,
            "succeeded": summary.specialists_succeeded,
            "failed": summary.specialists_failed,
            "small_sample": summary.specialists_small_sample,
            "duration_s": summary.duration_seconds,
        },
    )

    emit_summary(summary)

    if summary.specialists_failed > 0:
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
