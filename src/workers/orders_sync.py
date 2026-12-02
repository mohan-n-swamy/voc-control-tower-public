# guard:snowflake-alias ignore
# Justification: Lint-triggered line (162 `AS sync_updated_at`) is in a
# POSTGRES CTE against `specialist.scorecard` + `nps.callback_queue` —
# accessed via `row[0]` positional indexing (line 199). The Snowflake
# query path delegates to SnowflakeClient.feeds_at_home_orders() which
# uses dataclass mapping, not by-key dict access. Audited 2026-05-12
# (task #7).

"""
orders_sync — E4 worker: Snowflake SPECIALIST_SCORECARD → orders.b2c_demographics mirror.

OV3 resolved 2026-05-12: patient_age + patient_gender now sourced from
GOLD.LOGISTICS.SPECIALIST_SCORECARD (NOT GOLD.B2C.AT_HOME_ORDERS as previously
hypothesised — that table does not exist on the production role). See
src/lib/snowflake_client.py:feeds_at_home_orders() docstring for the audit.

This worker now upserts patient_age + patient_gender per row. patient_pincode
stays NULL (no PINCODE column on SPECIALIST_SCORECARD — future work).

Schedule: nightly 04:00 IST (before mat-view refresh at 04:30 IST).

Watermark strategy:
  Selects DISTINCT request_ids where scorecard task_status=3 AND either
  the demographics row does not yet exist OR snowflake_synced_at < scorecard
  sync_updated_at (stale).  Window controlled by --window-days (default 7
  for nightly, 90 for full_resync).

Two modes:
  nightly      default — incremental window (--window-days 7)
  full_resync  ops rebuild — wider window (--window-days 90 by default)

Exit codes (per LLD §Conventions):
  0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import OrdersSyncSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SOURCE = "snowflake:GOLD.LOGISTICS.SPECIALIST_SCORECARD"

_SCHEDULE_IST = "04:00"  # annotation only — plist enforces it

# Default window days per mode
_DEFAULT_WINDOW_NIGHTLY = 7
_DEFAULT_WINDOW_FULL_RESYNC = 90

_DEFAULT_BATCH_SIZE = 200

# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_orchestrator via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


def _insert_run(conn, mode: str) -> int:
    """INSERT a new orders.ingest_run row; return run_id."""
    now = datetime.now(tz=timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO orders.ingest_run (source, mode, started_at, status)
            VALUES (%s, %s, %s, 'running')
            RETURNING run_id
            """,
            (_SOURCE, mode, now),
        )
        run_id: int = cur.fetchone()[0]
    conn.commit()
    return run_id


def _finalize_run(
    conn,
    run_id: int,
    status: str,
    rows_read: int,
    rows_upserted: int,
    rows_skipped: int,
    error: Optional[str] = None,
) -> None:
    """UPDATE orders.ingest_run to final state."""
    now = datetime.now(tz=timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE orders.ingest_run
               SET finished_at   = %s,
                   status        = %s,
                   rows_read     = %s,
                   rows_upserted = %s,
                   rows_skipped  = %s,
                   error         = %s
             WHERE run_id = %s
            """,
            (now, status, rows_read, rows_upserted, rows_skipped, error, run_id),
        )
    conn.commit()


def _maybe_finalize_run(
    conn,
    run_id: Optional[int],
    status: str,
    rows_read: int,
    rows_upserted: int,
    rows_skipped: int,
    error: Optional[str] = None,
) -> None:
    if conn and run_id:
        try:
            _finalize_run(conn, run_id, status, rows_read, rows_upserted, rows_skipped, error)
        except Exception:
            pass


def _close(conn) -> None:
    if conn:
        try:
            conn.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Candidate request_id selection
# ---------------------------------------------------------------------------

_CANDIDATE_SQL = """
WITH scorecard_candidates AS (
    -- Primary source: specialist.scorecard (mirror of Snowflake SPECIALIST_SCORECARD).
    -- Stale-aware: re-syncs request_ids whose scorecard sync_updated_at > demographics snowflake_synced_at.
    SELECT s.request_id, s.sync_updated_at
    FROM specialist.scorecard s
    WHERE s.task_status = 3
      AND s.deleted_at_sf IS NULL
      AND s.created_at_sf >= NOW() - INTERVAL '{window} days'
),
nps_candidates AS (
    -- UNION fallback: NPS-hot request_ids (B6 unblock 2026-05-12).
    -- specialist.scorecard mirror is currently empty (parallel agent F2 is wiring it).
    -- nps.callback_queue holds the ~3,495 request_ids we care about most.
    -- No window filter (callback_queue is already curated to interesting rows).
    SELECT q.request_id, NULL::timestamptz AS sync_updated_at
    FROM nps.callback_queue q
    WHERE q.request_id IS NOT NULL
      AND q.request_id <> ''
),
all_candidates AS (
    SELECT request_id, sync_updated_at FROM scorecard_candidates
    UNION
    SELECT request_id, sync_updated_at FROM nps_candidates
)
SELECT DISTINCT c.request_id
FROM all_candidates c
LEFT JOIN orders.b2c_demographics o ON o.request_id = c.request_id
WHERE (
    o.request_id IS NULL
    -- Stale only meaningful when sync_updated_at known (scorecard path).
    -- snowflake_synced_at < s.sync_updated_at kept for scorecard semantics.
    OR (c.sync_updated_at IS NOT NULL AND o.snowflake_synced_at < c.sync_updated_at)
)
"""


def _fetch_candidate_ids(conn, window_days: int) -> list[str]:
    """Return request_ids that need a demographics sync.

    Two-source union:
      (1) specialist.scorecard task_status=3 rows within window — primary.
      (2) nps.callback_queue rows with non-empty request_id — fallback for the
          B6 unblock (2026-05-12): scorecard mirror is empty so the NPS-hot
          ~3,495 request_ids would otherwise never enrich.

    Both sources flow through a single LEFT JOIN against orders.b2c_demographics
    so missing-or-stale logic still excludes already-synced rows.
    """
    sql = _CANDIDATE_SQL.format(window=window_days)
    with conn.cursor() as cur:
        cur.execute(sql)
        return [row[0] for row in cur.fetchall() if row[0]]


# ---------------------------------------------------------------------------
# Snowflake client factory
# ---------------------------------------------------------------------------


def _build_snowflake_client():
    """Build SnowflakeClient from env vars. Raises ValueError on missing config."""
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
            ("SNOWFLAKE_ROLE", role),
        ]
        if not v
    ]
    if missing:
        raise ValueError(f"Missing Snowflake env vars: {', '.join(missing)}")

    return SnowflakeClient(account=account, pat=pat, warehouse=warehouse, role=role)


# ---------------------------------------------------------------------------
# Upsert
# ---------------------------------------------------------------------------


def _upsert_batch(conn, rows) -> tuple[int, int]:
    """Upsert a list of AtHomeOrderRow into orders.b2c_demographics.

    OV3 resolved 2026-05-12 — patient_age + patient_gender now sourced from
    GOLD.LOGISTICS.SPECIALIST_SCORECARD via feeds_at_home_orders(). patient_pincode
    stays NULL (no source column identified yet).

    Returns:
        (upserted, skipped) counts for this batch.
    """
    upserted = 0
    skipped = 0

    for row in rows:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO orders.b2c_demographics (
                        request_id,
                        patient_age,
                        patient_gender,
                        patient_pincode,
                        snowflake_synced_at
                    ) VALUES (
                        %s,
                        %s,
                        %s,
                        NULL,
                        NOW()
                    )
                    ON CONFLICT (request_id) DO UPDATE SET
                        patient_age         = EXCLUDED.patient_age,
                        patient_gender      = EXCLUDED.patient_gender,
                        snowflake_synced_at = EXCLUDED.snowflake_synced_at
                    """,
                    (
                        row.request_id,
                        getattr(row, "patient_age", None),
                        getattr(row, "patient_gender", None),
                    ),
                )
            conn.commit()
            upserted += 1
        except Exception:
            conn.rollback()
            skipped += 1

    return upserted, skipped


# ---------------------------------------------------------------------------
# Core run logic
# ---------------------------------------------------------------------------


def _run(
    mode: str,
    window_days: int,
    batch_size: int,
    dry_run: bool,
    log: logging.Logger,
) -> OrdersSyncSummary:
    """Core sync logic. Returns an OrdersSyncSummary."""

    rows_read = 0
    rows_upserted = 0
    rows_skipped = 0
    run_id: Optional[int] = None
    conn = None

    # --- DB connection ---
    if not dry_run:
        try:
            conn = _get_pg_conn()
        except Exception as exc:
            log.error("db_connect_failed", extra={"reason": str(exc)})
            return OrdersSyncSummary(
                mode=mode,
                status="error",
                error=f"DB connect failed: {exc}",
            )

        try:
            run_id = _insert_run(conn, mode)
            log.info("run_started", extra={"run_id": run_id, "mode": mode, "window_days": window_days})
        except Exception as exc:
            log.warning("run_insert_failed", extra={"reason": str(exc)})
            run_id = None
    else:
        log.info("dry_run_mode", extra={"mode": mode, "window_days": window_days})

    # --- Fetch candidate request_ids from Postgres ---
    try:
        if not dry_run:
            candidate_ids = _fetch_candidate_ids(conn, window_days)
        else:
            # In dry-run we still need a DB conn to count candidates;
            # open a read-only connection for the SELECT.
            try:
                dry_conn = _get_pg_conn()
                candidate_ids = _fetch_candidate_ids(dry_conn, window_days)
                _close(dry_conn)
            except Exception:
                candidate_ids = []
    except Exception as exc:
        log.error("candidate_fetch_failed", extra={"reason": str(exc)})
        _maybe_finalize_run(conn, run_id, "error", 0, 0, 0, str(exc))
        _close(conn)
        return OrdersSyncSummary(
            mode=mode,
            status="error",
            error=f"Candidate fetch failed: {exc}",
        )

    total_candidates = len(candidate_ids)
    log.info("candidates_selected", extra={"count": total_candidates, "window_days": window_days})

    if total_candidates == 0:
        log.info("no_candidates_found", extra={"mode": mode})
        if not dry_run:
            _maybe_finalize_run(conn, run_id, "ok", 0, 0, 0)
        _close(conn)
        return OrdersSyncSummary(
            mode=mode,
            status="ok" if not dry_run else "dry_run",
            run_id=run_id,
            rows_read=0,
            rows_upserted=0,
            rows_skipped=0,
        )

    if dry_run:
        log.info(
            "dry_run_complete",
            extra={"candidates": total_candidates, "mode": mode},
        )
        _close(conn)
        return OrdersSyncSummary(
            mode=mode,
            status="dry_run",
            rows_read=total_candidates,
            rows_upserted=0,
            rows_skipped=0,
        )

    # --- Build Snowflake client ---
    from src.lib.snowflake_client import SnowflakeClientError  # type: ignore[import]

    try:
        sf_client = _build_snowflake_client()
    except ValueError as exc:
        log.error("snowflake_config_missing", extra={"reason": str(exc)})
        _maybe_finalize_run(conn, run_id, "error", 0, 0, 0, str(exc))
        _close(conn)
        return OrdersSyncSummary(
            mode=mode,
            status="error",
            error=f"Snowflake config: {exc}",
        )

    # --- Process in batches ---
    for batch_start in range(0, total_candidates, batch_size):
        batch = candidate_ids[batch_start : batch_start + batch_size]
        batch_num = batch_start // batch_size + 1
        log.info(
            "batch_start",
            extra={"batch": batch_num, "size": len(batch)},
        )

        try:
            sf_rows = sf_client.feeds_at_home_orders(batch)
        except SnowflakeClientError as exc:
            log.error(
                "snowflake_batch_failed",
                extra={"batch": batch_num, "reason": str(exc)},
            )
            _maybe_finalize_run(conn, run_id, "error", rows_read, rows_upserted, rows_skipped, str(exc))
            _close(conn)
            return OrdersSyncSummary(
                mode=mode,
                status="error",
                run_id=run_id,
                rows_read=rows_read,
                rows_upserted=rows_upserted,
                rows_skipped=rows_skipped,
                error=f"Snowflake batch {batch_num} failed: {exc}",
            )
        except Exception as exc:
            log.error(
                "snowflake_unexpected_error",
                extra={"batch": batch_num, "reason": str(exc)},
            )
            _maybe_finalize_run(conn, run_id, "error", rows_read, rows_upserted, rows_skipped, str(exc))
            _close(conn)
            return OrdersSyncSummary(
                mode=mode,
                status="error",
                run_id=run_id,
                rows_read=rows_read,
                rows_upserted=rows_upserted,
                rows_skipped=rows_skipped,
                error=f"Unexpected Snowflake error in batch {batch_num}: {exc}",
            )

        rows_read += len(sf_rows)

        batch_upserted, batch_skipped = _upsert_batch(conn, sf_rows)
        rows_upserted += batch_upserted
        rows_skipped += batch_skipped

        log.info(
            "batch_complete",
            extra={
                "batch": batch_num,
                "sf_rows": len(sf_rows),
                "upserted": batch_upserted,
                "skipped": batch_skipped,
            },
        )

    # --- Finalize ---
    final_status = "ok" if rows_skipped == 0 else "partial"
    _maybe_finalize_run(conn, run_id, final_status, rows_read, rows_upserted, rows_skipped)
    _close(conn)

    log.info(
        "run_completed",
        extra={
            "mode": mode,
            "status": final_status,
            "candidates": total_candidates,
            "rows_read": rows_read,
            "rows_upserted": rows_upserted,
            "rows_skipped": rows_skipped,
        },
    )

    return OrdersSyncSummary(
        mode=mode,
        status=final_status,
        run_id=run_id,
        rows_read=rows_read,
        rows_upserted=rows_upserted,
        rows_skipped=rows_skipped,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

app = typer.Typer(
    name="orders-sync",
    help=(
        "Nightly worker: Snowflake GOLD.LOGISTICS.SPECIALIST_SCORECARD → orders.b2c_demographics mirror. "
        "Plan E4. OV3 resolved 2026-05-12: patient_age + patient_gender sourced from SPECIALIST_SCORECARD."
    ),
    add_completion=False,
)


@app.command()
def main(
    mode: str = typer.Option(
        "nightly",
        help="nightly | full_resync",
    ),
    window_days: Optional[int] = typer.Option(
        None,
        "--window-days",
        help=(
            "Lookback window in days. "
            f"Defaults: nightly={_DEFAULT_WINDOW_NIGHTLY}, full_resync={_DEFAULT_WINDOW_FULL_RESYNC}."
        ),
    ),
    batch_size: int = typer.Option(
        _DEFAULT_BATCH_SIZE,
        "--batch-size",
        help="Number of request_ids per Snowflake fetch call.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Count candidates only; no DB writes or Snowflake fetches. Always exits 0.",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        help="Logging level: DEBUG | INFO | WARNING | ERROR",
    ),
) -> None:
    """Nightly B2C demographics sync for orders.b2c_demographics (plan E4)."""
    log = setup_worker_logging("orders-sync")

    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    valid_modes = {"nightly", "full_resync"}
    if mode not in valid_modes:
        log.error("config_error", extra={"reason": f"invalid mode: {mode!r}"})
        summary = OrdersSyncSummary(
            mode=mode,
            status="error",
            error=f"Invalid --mode '{mode}'. Must be one of: {', '.join(sorted(valid_modes))}",
        )
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # Resolve default window per mode when not supplied
    effective_window = (
        window_days
        if window_days is not None
        else (_DEFAULT_WINDOW_NIGHTLY if mode == "nightly" else _DEFAULT_WINDOW_FULL_RESYNC)
    )

    log.info(
        "orders_sync_start",
        extra={"mode": mode, "window_days": effective_window, "batch_size": batch_size, "dry_run": dry_run},
    )

    summary = _run(
        mode=mode,
        window_days=effective_window,
        batch_size=batch_size,
        dry_run=dry_run,
        log=log,
    )

    if summary.status == "error":
        log.error("orders_sync_failed", extra={"error": summary.error})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)

    log.info(
        "orders_sync_ok",
        extra={"status": summary.status, "rows_upserted": summary.rows_upserted},
    )
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
