"""
specialist_wbr_difficult_vein_sync — MEA-5: Snowflake DV cancellations → specialist_wbr.difficult_vein_event.

Source:  STAGING.PROD_DISPATCH_API.TASKS, rows with
         CANCELLATION_REASON = 'Senior FieldSpecialist/Difficult Vein' AND IS_CANCELLED.
         Chosen over STAGING.ETS_LAB.SCHEDULER_EVENTS_FLATTENED after probe P2
         (2026-08-31): the events table stopped updating 2026-08-11 (upstream sync dead),
         while TASKS is current (MAX INSERT_TIMESTAMP 2026-08-30), carries a direct
         SPECIALIST_ID, an alnum OMS_REQUEST_ID (100% coverage), and its UPDATED_AT matches
         the cancellation event timestamp at p50 1s / p90 3s. 2026 signal: 2,865 DV
         tasks, 1,918 with an FieldSpecialist, 2,484 distinct requests, ongoing ~100-135/week.
Target:  specialist_wbr.difficult_vein_event (migration 207; entity 24, ENTITY-MODEL §24).
         APPEND-ONLY: this feed inserts; it never updates. Classification (2430) and
         supersession belong to the API role (C9b). Idempotency is an anti-join on
         source_natural_id (the Scheduler task ID) — NOT the natural key, because
         occurred_at = TASKS.UPDATED_AT can drift if the task row updates again, and a
         drifted re-sync would otherwise duplicate the event.
Rows:    only tasks WITH an FieldSpecialist (state 2420 Active). A DV cancellation with no
         assignment ever made (922 of the 947 null-FieldSpecialist rows on prod) has no FieldSpecialist
         who pushed the draw away — it is a known-DV-customer rebooking, not avoidance —
         and the table's specialist_id is NOT NULL, so 2410 'Provisional (FieldSpecialist unresolved)'
         is unusable as declared (contradiction flagged in .qa/wire-feeds-findings.md).
         Skipped rows are counted in the summary, never silently dropped.
Floor:   nothing before 2026-01-01 (prd.md R5).
Guards:  (a) staleness — MAX(INSERT_TIMESTAMP) of TASKS more than 10 days old → exit 1
         UPSTREAM, write nothing (never ingest from a feed that itself went dark);
         (b) row-count guard — the source's total 2026 DV count below the previous
         run's sync.state baseline → exit 2 DATA, write nothing (source truncation).
Watermark: sync.state (source 'specialist_wbr.difficult_vein_event') last_record_at holds
         MAX(UPDATED_AT) ingested; nightly pulls UPDATED_AT > watermark − 1h safety lap
         (penalty_sync_scheduler pattern). INSERT_TIMESTAMP is NOT the watermark: TASKS
         is a current-state snapshot, so a task created weeks ago and cancelled today
         moves UPDATED_AT, not INSERT_TIMESTAMP.
Fact wire: DELIBERATELY NOT DONE HERE. order_fact.is_dv_flagged / is_dv_reschedule share
         ONE dv_wire_state column; marking it 'live' with is_dv_reschedule NULL would
         turn V2-RAW's 503 needs_live_wire guard into empty 200s (pack V2-RAW risks.md).
         The fact wire ships after Mohan decides the wire-state split — findings §MEA-6.

Exit codes (src/workers/_cli.py): 0 ok | 1 upstream (Snowflake unreachable / source
stale) | 2 data (source shrank / Postgres write failed) | 3 config (relation or env
absent, bad args).

Invocation:
    python -m src.workers.specialist_wbr_difficult_vein_sync [--mode nightly|full_resync|dry_run]
"""

from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import typer

from src.lib.sync_db import sync_conn
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import SpecialistWbrDifficultVeinSyncSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SYNC_STATE_SOURCE = "specialist_wbr.difficult_vein_event"
_R5_FLOOR = "2026-01-01"  # prd.md R5 — nothing earlier is in scope
_STALE_DAYS = 10  # same tolerance as the hematoma wire
_WATERMARK_SAFETY = timedelta(hours=1)  # penalty_sync_scheduler safety lap
_RAW_REASON = "Senior FieldSpecialist/Difficult Vein"  # registry R-7: a cancellation, not a reschedule
_STATE_ACTIVE = 2420  # E24 Active; 2410 unusable (specialist_id NOT NULL)

_CITY_PREFIX_RE = re.compile(r"^([A-Za-z]+)")

# Registry R-7 / METRIC-REGISTRY §R10/R13: the signal is the exact reason string.
_SF_DV_FILTER = (
    "CANCELLATION_REASON = 'Senior FieldSpecialist/Difficult Vein' "
    "AND IS_CANCELLED AND NOT COALESCE(IS_DELETED, FALSE) "
    "AND IS_DROP_OFF_TASK = FALSE "
    f"AND TO_TIMESTAMP(UPDATED_AT) >= '{_R5_FLOOR}'"
)

_SF_FETCH_SQL_BASE = f"""
SELECT ID, OMS_REQUEST_ID, SPECIALIST_ID, HUB_ID, UPDATED_AT
FROM STAGING.PROD_DISPATCH_API.TASKS
WHERE {_SF_DV_FILTER}
"""

_SF_COUNT_SQL = f"""
SELECT COUNT(*) FROM STAGING.PROD_DISPATCH_API.TASKS WHERE {_SF_DV_FILTER}
"""

_SF_FRESHNESS_SQL = "SELECT MAX(INSERT_TIMESTAMP) FROM STAGING.PROD_DISPATCH_API.TASKS"

# Append-only + idempotent: anti-join on source_natural_id (task ID) so a re-sync —
# even one where UPDATED_AT has drifted — can never duplicate an event. The natural-key
# ON CONFLICT is a second rail for a hand-inserted row with no source_natural_id.
_INSERT_SQL = """
INSERT INTO specialist_wbr.difficult_vein_event
  (request_id, specialist_id, occurred_at, hub_id, city_code, raw_reason, source_natural_id, state_code)
SELECT %(request_id)s, %(specialist_id)s, %(occurred_at)s, %(hub_id)s, %(city_code)s,
       %(raw_reason)s, %(source_natural_id)s, %(state_code)s
WHERE NOT EXISTS (
  SELECT 1 FROM specialist_wbr.difficult_vein_event
  WHERE source_natural_id = %(source_natural_id)s
)
ON CONFLICT (request_id, specialist_id, occurred_at) DO NOTHING
"""


# ---------------------------------------------------------------------------
# Pure functions (unit-tested without Snowflake or Postgres)
# ---------------------------------------------------------------------------


def city_from_request_id(request_id: Optional[str]) -> Optional[str]:
    """Pure: leading alpha prefix of an alnum request id ('BLR1004672' → 'BLR').

    Raw prefix, uppercased — no remapping (the DEL→GGN collapse is a metric-layer
    rule, not an event-table rewrite).
    """
    if not request_id:
        return None
    m = _CITY_PREFIX_RE.match(request_id)
    return m.group(1).upper() if m else None


def parse_task_row(row: tuple) -> Optional[dict[str, Any]]:
    """Pure: one Snowflake TASKS row → insert params, or None to skip.

    Skips rows with no SPECIALIST_ID: a never-assigned DV cancellation has no FieldSpecialist who
    pushed it away, and the table forbids NULL. Values arrive as strings from the
    Snowflake REST API; epochs are seconds.
    """
    task_id, request_id, specialist_id, hub_id, updated_at = row
    if specialist_id is None or str(specialist_id).strip() == "":
        return None
    if not request_id:
        return None
    occurred_at = datetime.fromtimestamp(float(updated_at), tz=timezone.utc)
    return {
        "request_id": str(request_id),
        "specialist_id": int(float(specialist_id)),
        "occurred_at": occurred_at,
        "hub_id": int(float(hub_id)) if hub_id is not None and str(hub_id).strip() != "" else None,
        "city_code": city_from_request_id(str(request_id)),
        "raw_reason": _RAW_REASON,
        "source_natural_id": str(task_id),
        "state_code": _STATE_ACTIVE,
    }


def watermark_clause(watermark: Optional[datetime]) -> str:
    """Pure: incremental filter — UPDATED_AT > watermark − 1h; empty for a full pull.

    The watermark is a trusted timestamp from our own sync.state, formatted to the
    second — no user input reaches this string.
    """
    if watermark is None:
        return ""
    lo = (watermark - _WATERMARK_SAFETY).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return f" AND TO_TIMESTAMP(UPDATED_AT) > '{lo}'"


def source_is_stale(source_max: Optional[datetime], now: datetime, stale_days: int = _STALE_DAYS) -> bool:
    """Pure: True when TASKS itself has stopped receiving rows."""
    if source_max is None:
        return True
    return (now - source_max) > timedelta(days=stale_days)


def row_count_shrank(previous: Optional[int], current: int) -> bool:
    """Pure: source truncation guard — the 2026 DV population can only grow."""
    return previous is not None and current < previous


def _regclass(cur: Any, name: str) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL", (name,))
    return bool(cur.fetchone()[0])


def _make_sf_client() -> Any:
    from src.lib.snowflake_client import SnowflakeClient

    return SnowflakeClient(
        account=os.environ["SNOWFLAKE_ACCOUNT"],
        pat=os.environ["SNOWFLAKE_PAT"],
        warehouse=os.environ.get("SNOWFLAKE_WAREHOUSE", "PRD_REPORTING_WH"),
        role=os.environ.get("SNOWFLAKE_ROLE", "SYSADMIN"),
    )


def _epoch_to_dt(value: Any) -> Optional[datetime]:
    if value is None or str(value).strip() == "":
        return None
    return datetime.fromtimestamp(float(value), tz=timezone.utc)


app = typer.Typer(add_completion=False, help=__doc__)


@app.command()
def main(
    mode: str = typer.Option(
        "nightly",
        help="'nightly' (default, incremental from watermark) | 'full_resync' (no watermark; "
        "anti-join keeps it idempotent) | 'dry_run' (fetch + parse, rollback, no writes).",
    ),
) -> None:
    log = setup_worker_logging("specialist_wbr_difficult_vein_sync")
    start = time.monotonic()
    summary = SpecialistWbrDifficultVeinSyncSummary(mode=mode, status="running")

    if mode not in ("nightly", "full_resync", "dry_run"):
        summary.status, summary.error = "error", f"unknown mode: {mode!r}"
        log.error("invalid_mode", extra={"mode": mode})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    try:
        sf = _make_sf_client()
    except KeyError as exc:
        summary.status, summary.error = "error", f"missing Snowflake env var: {exc}"
        log.error("sf_env_missing", extra={"var": str(exc)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    now = datetime.now(timezone.utc)

    # --- Snowflake reads first: guards fail BEFORE any Postgres write ---
    try:
        source_max = _epoch_to_dt(sf.query(_SF_FRESHNESS_SQL, timeout_s=120, nocache=True).rows[0][0])
        summary.source_max_insert_at = source_max.isoformat() if source_max else None
        source_count = int(sf.query(_SF_COUNT_SQL, timeout_s=120, nocache=True).rows[0][0])
        summary.source_rows = source_count
    except Exception as exc:
        summary.status, summary.error = "error", f"Snowflake read failed: {str(exc)[:500]}"
        log.error("sf_read_failed", extra={"error": str(exc)[:500]})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)

    if source_is_stale(source_max, now):
        summary.status, summary.error = (
            "error",
            f"TASKS stale: MAX(INSERT_TIMESTAMP)={summary.source_max_insert_at} > {_STALE_DAYS} days old",
        )
        log.error("source_stale", extra={"source_max": summary.source_max_insert_at})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)

    with sync_conn("voc_orchestrator", autocommit=False) as conn:
        try:
            with conn.cursor() as cur:
                if not _regclass(cur, "specialist_wbr.difficult_vein_event"):
                    summary.status, summary.error = (
                        "error",
                        "relation absent: specialist_wbr.difficult_vein_event (apply migrations 207/219 first)",
                    )
                    log.error("relation_missing", extra={"relation": "specialist_wbr.difficult_vein_event"})
                    emit_summary(summary)
                    raise typer.Exit(code=ExitCode.CONFIG)

                cur.execute(
                    "SELECT last_record_at, records_synced FROM sync.state WHERE source = %s",
                    (_SYNC_STATE_SOURCE,),
                )
                row = cur.fetchone()
                watermark = row[0] if row else None
                previous_count = int(row[1]) if row and row[1] is not None else None

                if row_count_shrank(previous_count, source_count):
                    summary.status, summary.error = (
                        "error",
                        f"row-count guard: source has {source_count} DV tasks, previous run saw {previous_count}",
                    )
                    log.error("row_count_shrank", extra={"previous": previous_count, "current": source_count})
                    emit_summary(summary)
                    raise typer.Exit(code=ExitCode.DATA)

                effective_watermark = watermark if mode == "nightly" else None
                summary.watermark = effective_watermark.isoformat() if effective_watermark else None

                fetch_sql = _SF_FETCH_SQL_BASE + watermark_clause(effective_watermark)
                sf_rows = sf.query(fetch_sql, timeout_s=300, nocache=True).rows
                summary.rows_fetched = len(sf_rows)

                inserted = 0
                skipped_unassigned = 0
                max_updated: Optional[datetime] = None
                for raw in sf_rows:
                    params = parse_task_row(tuple(raw))
                    if params is None:
                        skipped_unassigned += 1
                        continue
                    cur.execute(_INSERT_SQL, params)
                    inserted += cur.rowcount
                    if max_updated is None or params["occurred_at"] > max_updated:
                        max_updated = params["occurred_at"]
                summary.rows_inserted = inserted
                summary.rows_skipped_unassigned = skipped_unassigned
                summary.rows_already_present = summary.rows_fetched - skipped_unassigned - inserted

                if mode == "dry_run":
                    conn.rollback()
                    summary.status = "dry_run"
                    log.info("dry_run_rolled_back", extra={"would_insert": inserted})
                else:
                    new_watermark = max_updated or watermark or now
                    cur.execute(
                        "INSERT INTO sync.state (source, last_synced_at, last_record_at, finished_at, status, records_synced) "
                        "VALUES (%s, now(), %s, now(), 'ok', %s) "
                        "ON CONFLICT (source) DO UPDATE SET last_synced_at = EXCLUDED.last_synced_at, "
                        "last_record_at = EXCLUDED.last_record_at, finished_at = EXCLUDED.finished_at, "
                        "status = 'ok', error = NULL, records_synced = EXCLUDED.records_synced, updated_at = now()",
                        (_SYNC_STATE_SOURCE, new_watermark, source_count),
                    )
                    conn.commit()
                    summary.status = "ok"
        except typer.Exit:
            conn.rollback()
            raise
        except Exception as exc:
            conn.rollback()
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO sync.state (source, status, error) VALUES (%s, 'error', %s) "
                    "ON CONFLICT (source) DO UPDATE SET status = 'error', error = EXCLUDED.error, updated_at = now()",
                    (_SYNC_STATE_SOURCE, str(exc)[:2000]),
                )
                conn.commit()
            summary.status, summary.error = "error", str(exc)[:2000]
            summary.duration_seconds = round(time.monotonic() - start, 2)
            log.error("dv_sync_failed", extra={"error": str(exc)[:500]})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.DATA)

    summary.duration_seconds = round(time.monotonic() - start, 2)
    log.info(
        "dv_sync_done",
        extra={
            "fetched": summary.rows_fetched,
            "inserted": summary.rows_inserted,
            "skipped_unassigned": summary.rows_skipped_unassigned,
        },
    )
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
