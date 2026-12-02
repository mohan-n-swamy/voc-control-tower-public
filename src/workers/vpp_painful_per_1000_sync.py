# guard:snowflake-alias ignore
# Justification: Snowflake query results consumed via POSITIONAL tuple
# indexing — `row[0]` (specialist_id), `row[1]` (painful), `row[2]` (completed)
# at lines 342-344. The lowercase aliases `painful_count` and
# `orders_completed` (lines 156-157) are documentation that match the
# Postgres column names used downstream in _upsert_rows. Audited
# 2026-05-12 (task #7).

"""
vpp_painful_per_1000_sync — nightly safety-metric refresh worker.

Source:  Snowflake GOLD.LOGISTICS.SPECIALIST_SCORECARD (one GROUP BY SPECIALIST_ID query).
Target:  Postgres specialist.vpp_painful_per_1000_90d (table, not mat view —
         see migration 036 for the rationale).

Metric definition (locked Mohan 2026-05-12 18:43):

    VPP_painful_per_1000 =
       ( count(VPP responses where vpp_text in {HurtsWorst, HurtsWholeLot, HurtsEvenMore})
       / count(orders completed)
       ) × 1000

  "Painful" = inverted scores 1+2+3 (most painful tier of the 5-level Wong-Baker
  scale, where VPP scoring is INVERTED so 1 = HurtsWorst → 5 = HurtsALittle to
  match the NPS direction post-67f7a25).

  Both numerator and denominator come from the SAME source (SCORECARD) so the
  ratio is internally consistent. We do NOT use nps.callback_queue for the
  numerator because the denominator must be total completed orders (TASK_STATUS=3),
  not "orders that got an NPS response" — and callback_queue only carries the
  flagged-for-callback subset (NPS≤3 OR VPP-pain OR grooming-fail).

Schedule: nightly 22:40 UTC (= 04:10 IST), between orders-sync (04:00) and
  specialist-360 mat-view refresh (04:35). The output feeds the SpecialistProfile
  surfaced on GET /v1/specialist/{id}.

Exit codes (per LLD §Conventions):
  0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error
"""

from __future__ import annotations

import logging
import os
import time
from typing import Optional

import typer

from src.lib.wbr_queries import painful_draws_by_specialist
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import VppPainfulPer1000Summary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SOURCE = "snowflake:GOLD.LOGISTICS.SPECIALIST_SCORECARD"

# Painful tier (worst-3 Wong-Baker) + the VPP query now live in
# src/lib/wbr_queries.py (single source of truth — imported above as
# painful_draws_by_specialist). No local tier list / SQL here anymore.

# Default rolling window. Mohan chose 90d 2026-05-12 — same window as
# specialist.distribution_90d for consistency on the profile page.
_DEFAULT_WINDOW_DAYS = 90

# Snowflake query timeout. Single GROUP-BY scan over ~3 months of SCORECARD;
# observed runs ~5-15s in similar workers (penalty_sync_scheduler). Lifetime
# scans the full table so we double it.
_SF_TIMEOUT_S = 60
_SF_TIMEOUT_LIFETIME_S = 120

# Window targets. 30d + 60d added 2026-06-23 (concentration page needs the
# 30d-vs-60d trajectory for worsening/improving classification; the profile
# page surfaces all windows). Each entry: (window-key, target-table,
# painful-col, orders-col).
_WINDOW_TARGETS: dict[str, tuple[str, str, str]] = {
    "30d": (
        "specialist.vpp_painful_per_1000_30d",
        "painful_count_30d",
        "orders_completed_30d",
    ),
    "60d": (
        "specialist.vpp_painful_per_1000_60d",
        "painful_count_60d",
        "orders_completed_60d",
    ),
    "90d": (
        "specialist.vpp_painful_per_1000_90d",
        "painful_count_90d",
        "orders_completed_90d",
    ),
    "lifetime": (
        "specialist.vpp_painful_per_1000_lifetime",
        "painful_count_lifetime",
        "orders_completed_lifetime",
    ),
}

# "lifetime" lower bound. NPS Wong-Baker painful data is only valid from
# ~mid-2025 (pre-2025 used Yes/No, no tier scale) — per
# docs/wbr-metric-definitions.md known-issues #4. Start at the Wong-Baker era.
_LIFETIME_LO = "2025-01-01"

# Test-account name patterns (fallback — no is_test column on specialist.master
# verified 2026-05-12). Probe confirmed 231 test rows in master, 67 of them
# polluting vpp_painful_per_1000_90d (incl. TestAccountA - Testing 9901 +
# TestAccountB - Testing 9902 — top-2 worst rates pre-filter).
# "%frontdesk%" excludes the 5 per-city "Frontdesk Medic <city>" system
# catch-all pseudo-FieldSpecialist (BLR one holds ~45k draws — would swamp VPP/
# concentration). Not real phlebotomists. Added 2026-06-23.
_TEST_NAME_PATTERNS = ("%test%", "%dummy%", "%frontdesk%")

app = typer.Typer(add_completion=False, help=__doc__)


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_orchestrator via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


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
# Core logic
# ---------------------------------------------------------------------------


def _fetch_test_specialist_ids(conn, log: logging.Logger) -> set[int]:
    """Pre-fetch specialist_ids that look like test/dummy accounts.

    Fallback strategy (no is_test column on specialist.master — verified
    2026-05-12 against the schema): name-pattern match. Defensive: returns
    empty set on any error so the worker proceeds without filter.
    """
    pattern_sql = " OR ".join("name_canonical ILIKE %s" for _ in _TEST_NAME_PATTERNS)
    sql = f"""
        SELECT specialist_id
        FROM specialist.master
        WHERE {pattern_sql}
    """
    try:
        with conn.cursor() as cur:
            cur.execute(sql, _TEST_NAME_PATTERNS)
            ids = {int(row[0]) for row in cur.fetchall()}
    except Exception as exc:
        log.warning(
            "test_specialist_fetch_failed",
            extra={"reason": f"{type(exc).__name__}: {exc}"},
        )
        return set()
    if not ids:
        log.warning(
            "test_specialist_filter_empty",
            extra={"patterns": list(_TEST_NAME_PATTERNS)},
        )
    return ids


def _upsert_rows(
    conn,
    rows: list[tuple[int, int, int]],
    target_table: str,
    painful_col: str,
    orders_col: str,
    log: logging.Logger,
) -> tuple[int, int]:
    """Upsert (specialist_id, painful_count, orders_completed) rows into target_table.

    FK to specialist.master(specialist_id) will REJECT rows for FieldSpecialist not in master
    (e.g. SF scorecard rows pointing at a stale/synthetic specialist_id). We count
    them as skipped and continue.

    target_table + column names are parameterised so the same upsert path
    serves both vpp_painful_per_1000_90d and vpp_painful_per_1000_lifetime.

    Returns (rows_upserted, rows_skipped).
    """
    rows_upserted = 0
    rows_skipped = 0

    # Table + column names are trusted internal constants from _WINDOW_TARGETS
    # (not user input) — safe to f-string into SQL.
    upsert_sql = f"""
        INSERT INTO {target_table}
            (specialist_id, {painful_col}, {orders_col}, refreshed_at)
        VALUES (%s, %s, %s, NOW())
        ON CONFLICT (specialist_id) DO UPDATE
        SET {painful_col} = EXCLUDED.{painful_col},
            {orders_col}  = EXCLUDED.{orders_col},
            refreshed_at  = NOW()
    """  # noqa: S608 — trusted constants

    with conn.cursor() as cur:
        for specialist_id, painful, completed in rows:
            try:
                cur.execute(upsert_sql, (specialist_id, painful, completed))
                rows_upserted += 1
            except Exception as exc:  # FK violation, type-cast error, etc.
                conn.rollback()
                log.warning(
                    "row_upsert_skipped",
                    extra={
                        "specialist_id": specialist_id,
                        "reason": f"{type(exc).__name__}: {exc}",
                    },
                )
                rows_skipped += 1
                # Start a fresh sub-transaction for the next row.
                continue
            else:
                # Commit per-row to ensure FK rejections don't poison the batch.
                # Volume is ~500-700 rows; the per-row commit cost is negligible
                # and the isolation makes the worker idempotent + restartable.
                conn.commit()

    return rows_upserted, rows_skipped


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


@app.command()
def main(
    mode: str = typer.Option(
        "nightly",
        help="'nightly' (default) or 'dry_run' (compute + log, no DB writes).",
    ),
    window: str = typer.Option(
        "90d",
        help="Target window: '90d' (rolling, default) or 'lifetime' (full scan).",
    ),
    window_days: int = typer.Option(
        _DEFAULT_WINDOW_DAYS,
        help="Rolling-window length in days when window='90d'. Default 90.",
    ),
    exclude_tests: bool = typer.Option(
        True,
        "--exclude-tests/--include-tests",
        help="Filter out test/dummy FieldSpecialist accounts before upsert. Default exclude.",
    ),
) -> None:
    """vpp_painful_per_1000_sync worker entry point."""
    log = setup_worker_logging("vpp_painful_per_1000_sync")
    start = time.monotonic()

    if mode not in ("nightly", "dry_run"):
        log.error("invalid_mode", extra={"mode": mode})
        emit_summary(
            VppPainfulPer1000Summary(
                mode=mode,
                status="error",
                window=window,
                window_days=window_days,
                error=f"unknown mode: {mode!r}",
            )
        )
        raise typer.Exit(code=ExitCode.CONFIG)

    if window not in _WINDOW_TARGETS:
        log.error("invalid_window", extra={"window": window})
        emit_summary(
            VppPainfulPer1000Summary(
                mode=mode,
                status="error",
                window=window,
                window_days=window_days,
                error=f"unknown window: {window!r} (allowed: {list(_WINDOW_TARGETS)})",
            )
        )
        raise typer.Exit(code=ExitCode.CONFIG)

    target_table, painful_col, orders_col = _WINDOW_TARGETS[window]
    # TODO: not yet wired — painful_draws_by_specialist() takes no timeout param.
    # Kept to document intent (lifetime scans need the longer budget) until the
    # query helper grows a timeout arg. noqa suppresses the unused-var lint.
    sf_timeout = _SF_TIMEOUT_LIFETIME_S if window == "lifetime" else _SF_TIMEOUT_S  # noqa: F841

    # Derive the rolling-window length FROM the window key so '30d'/'60d'/'90d'
    # can never misalign with --window-days (a stress-test footgun). The explicit
    # --window-days flag still overrides for non-standard windows, but the
    # canonical keys self-describe their length.
    _WINDOW_DAYS_BY_KEY = {"30d": 30, "60d": 60, "90d": 90}
    if window in _WINDOW_DAYS_BY_KEY:
        window_days = _WINDOW_DAYS_BY_KEY[window]

    # -- Snowflake fetch ---------------------------------------------------
    try:
        sf = _build_snowflake_client()
    except ValueError as exc:
        log.error("snowflake_config_missing", extra={"reason": str(exc)})
        emit_summary(
            VppPainfulPer1000Summary(
                mode=mode,
                status="error",
                window=window,
                window_days=window_days,
                error=str(exc),
            )
        )
        raise typer.Exit(code=ExitCode.CONFIG)

    # Canonical WBR window bounds (IST date strings). Painful uses SCORECARD.CREATED_AT
    # (survey-creation time — switched from E_DATE 2026-07-01, matches Central Ops'
    # own FieldSpecialist-feedback dashboard; see memory/feedback_wbr_created_at_bucket_and_nps_null_gate.md),
    # draws use transaction_logs.completion_date — both bounded by [lo, hi] in the
    # shared lib so the mat-view rate == the WBR sheet rate. NOT the old
    # SCORECARD-SCHEDULED_AT + SCORECARD-COUNT denominator (that drifted, see
    # memory/feedback_specialist360_vpp_must_match_wbr.md).
    from datetime import datetime, timedelta, timezone

    _IST = timezone(timedelta(hours=5, minutes=30))
    hi = datetime.now(_IST).date().isoformat()
    if window == "lifetime":
        lo = _LIFETIME_LO
    else:
        lo = (datetime.now(_IST).date() - timedelta(days=window_days)).isoformat()

    log.info(
        "snowflake_query_start",
        extra={"window": window, "lo": lo, "hi": hi, "mode": mode, "target_table": target_table},
    )
    q_start = time.monotonic()
    try:
        # Single source of truth — combined draws (transaction_logs→TASKS) +
        # painful (SCORECARD worst-3), FULL OUTER JOIN. See src/lib/wbr_queries.py.
        pd_map = painful_draws_by_specialist(sf, lo, hi)
    except Exception as exc:
        log.error(
            "snowflake_query_failed",
            extra={"reason": f"{type(exc).__name__}: {exc}"},
        )
        emit_summary(
            VppPainfulPer1000Summary(
                mode=mode,
                status="error",
                window=window,
                window_days=window_days,
                error=f"snowflake: {type(exc).__name__}: {exc}",
            )
        )
        raise typer.Exit(code=ExitCode.UPSTREAM)

    rows: list[tuple[int, int, int]] = []
    painful_total = 0
    orders_total = 0
    for eid_str, pd in pd_map.items():
        try:
            specialist_id = int(eid_str)
            painful = int(pd["painful"] or 0)
            completed = int(pd["draws"] or 0)
        except (TypeError, ValueError):
            continue
        rows.append((specialist_id, painful, completed))
        painful_total += painful
        orders_total += completed

    log.info(
        "snowflake_query_done",
        extra={
            "window": window,
            "rows_read": len(rows),
            "painful_total": painful_total,
            "orders_total": orders_total,
            "elapsed_ms": round((time.monotonic() - q_start) * 1000, 1),
        },
    )

    # -- Postgres connect (also needed for test-account filter) -----------
    try:
        conn = _get_pg_conn()
    except Exception as exc:
        log.error("db_connect_failed", extra={"reason": str(exc)})
        emit_summary(
            VppPainfulPer1000Summary(
                mode=mode,
                status="error",
                window=window,
                window_days=window_days,
                rows_read=len(rows),
                painful_total=painful_total,
                orders_total=orders_total,
                error=f"db connect: {type(exc).__name__}: {exc}",
            )
        )
        raise typer.Exit(code=ExitCode.CONFIG)

    # -- Test-account filter (post-query, in-memory) -----------------------
    # Two-step: (1) drop test FieldSpecialist from the rows we're about to upsert,
    # (2) DELETE any stale test rows that were upserted by a previous worker
    # run (back when --exclude-tests didn't exist). Step 2 makes the filter
    # idempotent — a single nightly run is enough to keep the table clean
    # if a new test account lands in specialist.master tomorrow.
    test_ids: set[int] = set()
    rows_excluded_tests = 0
    rows_deleted_stale_tests = 0
    if exclude_tests:
        test_ids = _fetch_test_specialist_ids(conn, log)
        if test_ids:
            before = len(rows)
            rows = [r for r in rows if r[0] not in test_ids]
            rows_excluded_tests = before - len(rows)
            log.info(
                "test_specialists_excluded",
                extra={
                    "test_ids_in_master": len(test_ids),
                    "rows_excluded": rows_excluded_tests,
                    "rows_remaining": len(rows),
                },
            )
            # Step 2 — purge stale test rows from the target table. Idempotent
            # cleanup; runs in its own committed sub-tx so failure doesn't
            # poison the upsert path. Skip in dry_run (we don't write at all).
            if mode != "dry_run":
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            f"DELETE FROM {target_table} "  # noqa: S608 — trusted constant
                            f"WHERE specialist_id = ANY(%s)",
                            (list(test_ids),),
                        )
                        rows_deleted_stale_tests = cur.rowcount or 0
                    conn.commit()
                    if rows_deleted_stale_tests:
                        log.info(
                            "stale_test_rows_deleted",
                            extra={
                                "table": target_table,
                                "rows_deleted": rows_deleted_stale_tests,
                            },
                        )
                except Exception as exc:
                    conn.rollback()
                    log.warning(
                        "stale_test_delete_failed",
                        extra={"reason": f"{type(exc).__name__}: {exc}"},
                    )

    # -- Dry run short-circuit --------------------------------------------
    if mode == "dry_run":
        try:
            conn.close()
        except Exception:
            pass
        emit_summary(
            VppPainfulPer1000Summary(
                mode=mode,
                status="dry_run",
                window=window,
                window_days=window_days,
                rows_read=len(rows) + rows_excluded_tests,
                rows_upserted=0,
                rows_skipped=0,
                rows_excluded_tests=rows_excluded_tests,
                painful_total=painful_total,
                orders_total=orders_total,
                duration_seconds=round(time.monotonic() - start, 2),
            )
        )
        raise typer.Exit(code=ExitCode.OK)

    # -- Postgres upsert --------------------------------------------------
    rows_upserted = 0
    rows_skipped = 0
    error: Optional[str] = None
    try:
        rows_upserted, rows_skipped = _upsert_rows(conn, rows, target_table, painful_col, orders_col, log)
    except Exception as exc:
        conn.rollback()
        error = f"upsert: {type(exc).__name__}: {exc}"
        log.error("upsert_batch_failed", extra={"reason": error})
    finally:
        try:
            conn.close()
        except Exception:
            pass

    status = "ok"
    if error:
        status = "error"
    elif rows_skipped > 0:
        status = "partial"

    summary = VppPainfulPer1000Summary(
        mode=mode,
        status=status,
        window=window,
        window_days=window_days,
        rows_read=len(rows) + rows_excluded_tests,
        rows_upserted=rows_upserted,
        rows_skipped=rows_skipped,
        rows_excluded_tests=rows_excluded_tests,
        rows_deleted_stale_tests=rows_deleted_stale_tests,
        painful_total=painful_total,
        orders_total=orders_total,
        duration_seconds=round(time.monotonic() - start, 2),
        error=error,
    )
    log.info("vpp_painful_per_1000_sync_done", extra=summary.model_dump())
    emit_summary(summary)

    if status == "error":
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
