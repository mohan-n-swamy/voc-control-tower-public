"""
specialist_wbr_dv_flag_wire — MEA-5 fact wire: order_fact.is_dv_flagged from difficult_vein_event.

Source:  specialist_wbr.difficult_vein_event (populated by specialist_wbr_difficult_vein_sync from
         Scheduler TASKS; 1,922 events on prod at build time). States 2420 (Active) AND
         2430 (legitimate clinical refusal) both mark the ORDER as a difficult draw — 2430
         only reclassifies the FieldSpecialist's culpability, not the order's nature — matching the
         V2-specialist marker query precedent (specialist_record.py: state_code IN (2420, 2430)).
Target:  specialist_wbr.order_fact.is_dv_flagged + dv_wire_state (MEA-5 side of the migration
         222 split). This wire owns exactly those two columns. It NEVER touches
         is_dv_reschedule / dv_resch_wire_state (MEA-6 — dead source, stays
         needs_live_wire) or the hematoma columns (MEA-4's wire owns those).
Grain:   request-level, the voc_case_id / is_hematoma precedent: a request with any DV
         event gets TRUE on all its fact rows; per-FieldSpecialist attribution stays with
         consumers via denominator_specialist_id and the event table itself.
Window:  [max(--since, 2026-01-01), min(--until, today IST, DV-sync last success date)].
         'live' is never stamped past the day the DV sync last ran green — a period the
         feed has not covered can never render as zero. Within the window: matched rows →
         TRUE + 'live'; unmatched → FALSE + 'live' (honest zero). Change-only predicates
         keep the nightly UPDATE small; a late-synced event flips FALSE → TRUE next run.
Guards:  (a) migration 222 must be applied (dv_resch_wire_state exists) — without the
         split, marking dv_wire_state 'live' would open V2-RAW's dv_reschedules guard
         into empty 200s; this wire REFUSES to run on the shared-state schema (exit 3).
         (b) the DV sync's sync.state row must be status 'ok' and at most 10 days old —
         otherwise exit 1 and stamp nothing (never extend 'live' on a dark feed).
Order:   nightly AFTER specialist_wbr_difficult_vein_sync and specialist_wbr_fact_build
         (self-healing on ordering slips — rows inserted needs_live_wire are covered the
         next night).

Exit codes (src/workers/_cli.py): 0 ok | 1 upstream (DV sync stale/missing) |
2 data (Postgres write failed) | 3 config (migration 222 not applied, relation absent).

Invocation:
    python -m src.workers.specialist_wbr_dv_flag_wire [--mode apply|dry_run] [--since YYYY-MM-DD] [--until YYYY-MM-DD]
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import typer

from src.lib.sync_db import sync_conn
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import SpecialistWbrDvFlagWireSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SYNC_STATE_SOURCE = "specialist_wbr.dv_flag_wire"
_DV_SYNC_SOURCE = "specialist_wbr.difficult_vein_event"  # the feed this wire depends on
_R5_FLOOR = date(2026, 1, 1)  # prd.md R5 — nothing earlier is in scope
_STALE_DAYS = 10  # same tolerance as the hematoma wire / DV sync

# 2420 Active + 2430 clinical refusal: both are genuine DV draws on the ORDER.
_EVENT_PREDICATE = "d.state_code IN (2420, 2430)"

_SET_TRUE_SQL = f"""
UPDATE specialist_wbr.order_fact f
   SET is_dv_flagged = TRUE, dv_wire_state = 'live'
 WHERE f.e_date BETWEEN %(since)s::date AND %(cap)s::date
   AND EXISTS (SELECT 1 FROM specialist_wbr.difficult_vein_event d
                WHERE d.request_id = f.request_id AND {_EVENT_PREDICATE})
   AND (f.is_dv_flagged IS DISTINCT FROM TRUE OR f.dv_wire_state <> 'live')
"""

_SET_FALSE_SQL = f"""
UPDATE specialist_wbr.order_fact f
   SET is_dv_flagged = FALSE, dv_wire_state = 'live'
 WHERE f.e_date BETWEEN %(since)s::date AND %(cap)s::date
   AND NOT EXISTS (SELECT 1 FROM specialist_wbr.difficult_vein_event d
                    WHERE d.request_id = f.request_id AND {_EVENT_PREDICATE})
   AND (f.is_dv_flagged IS DISTINCT FROM FALSE OR f.dv_wire_state <> 'live')
"""

_SOURCE_COUNT_SQL = f"SELECT COUNT(*) FROM specialist_wbr.difficult_vein_event d WHERE {_EVENT_PREDICATE}"
_LIVE_TOTAL_SQL = "SELECT COUNT(*) FROM specialist_wbr.order_fact WHERE dv_wire_state = 'live'"


# ---------------------------------------------------------------------------
# Pure functions (unit-tested without a database)
# ---------------------------------------------------------------------------


def _today_ist() -> date:
    # IST = UTC+05:30, no DST — a fixed offset is exact here.
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()


def compute_window(since: Optional[date], until: Optional[date], feed_ok_date: date, today: date) -> tuple[date, date]:
    """Pure: the [lo, cap] e_date window this run may stamp 'live'.

    Floored at R5; capped at the DV sync's last green run — 'live' is never claimed
    for a day the feed has not covered.
    """
    lo = max(since or _R5_FLOOR, _R5_FLOOR)
    cap = min(until or today, today, feed_ok_date)
    if cap < lo:
        raise ValueError(f"window cap {cap} before start {lo}")
    return lo, cap


def feed_is_stale(feed_ok_date: Optional[date], today: date, stale_days: int = _STALE_DAYS) -> bool:
    """Pure: True when the DV sync has not run green recently enough to trust."""
    if feed_ok_date is None:
        return True
    return (today - feed_ok_date).days > stale_days


def _regclass(cur: Any, name: str) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL", (name,))
    return bool(cur.fetchone()[0])


def _has_column(cur: Any, schema: str, table: str, column: str) -> bool:
    cur.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_schema=%s AND table_name=%s AND column_name=%s",
        (schema, table, column),
    )
    return cur.fetchone() is not None


app = typer.Typer(add_completion=False, help=__doc__)


@app.command()
def main(
    mode: str = typer.Option("apply", help="'apply' (default) | 'dry_run' (report counts, rollback)."),
    since: Optional[str] = typer.Option(None, help="Override window start YYYY-MM-DD (floored at 2026-01-01)."),
    until: Optional[str] = typer.Option(None, help="Override window end YYYY-MM-DD (capped at feed coverage)."),
) -> None:
    log = setup_worker_logging("specialist_wbr_dv_flag_wire")
    start = time.monotonic()
    summary = SpecialistWbrDvFlagWireSummary(mode=mode, status="running")

    if mode not in ("apply", "dry_run"):
        summary.status, summary.error = "error", f"unknown mode: {mode!r}"
        log.error("invalid_mode", extra={"mode": mode})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    since_d = date.fromisoformat(since) if since else None
    until_d = date.fromisoformat(until) if until else None
    today = _today_ist()

    with sync_conn("voc_orchestrator", autocommit=False) as conn:
        try:
            with conn.cursor() as cur:
                for rel in ("specialist_wbr.order_fact", "specialist_wbr.difficult_vein_event"):
                    if not _regclass(cur, rel):
                        summary.status, summary.error = "error", f"relation absent: {rel}"
                        log.error("relation_missing", extra={"relation": rel})
                        emit_summary(summary)
                        raise typer.Exit(code=ExitCode.CONFIG)

                # Ban-the-shape: on the pre-222 shared-state schema, marking dv_wire_state
                # 'live' silently opens the MEA-6 consumers. Refuse, never work around.
                if not _has_column(cur, "specialist_wbr", "order_fact", "dv_resch_wire_state"):
                    summary.status, summary.error = (
                        "error",
                        "dv_resch_wire_state absent — apply migration 222 (dv wire-state split) before wiring MEA-5",
                    )
                    log.error("split_migration_missing")
                    emit_summary(summary)
                    raise typer.Exit(code=ExitCode.CONFIG)

                cur.execute(
                    "SELECT status, last_synced_at FROM sync.state WHERE source = %s",
                    (_DV_SYNC_SOURCE,),
                )
                row = cur.fetchone()
                feed_ok_date = row[1].date() if row and row[0] == "ok" and row[1] else None
                if feed_is_stale(feed_ok_date, today):
                    summary.status, summary.error = (
                        "error",
                        f"DV sync not green within {_STALE_DAYS} days (sync.state {_DV_SYNC_SOURCE}: "
                        f"{row[0] if row else 'absent'}, last ok {feed_ok_date}) — wire refuses to extend 'live'",
                    )
                    log.error("dv_sync_stale", extra={"feed_ok_date": str(feed_ok_date)})
                    emit_summary(summary)
                    raise typer.Exit(code=ExitCode.UPSTREAM)

                cur.execute(_SOURCE_COUNT_SQL)
                summary.source_events = int(cur.fetchone()[0])

                lo, cap = compute_window(since_d, until_d, feed_ok_date, today)
                summary.window_start, summary.window_end = lo.isoformat(), cap.isoformat()
                params = {"since": lo, "cap": cap}

                cur.execute(_SET_TRUE_SQL, params)
                summary.rows_set_true = cur.rowcount
                cur.execute(_SET_FALSE_SQL, params)
                summary.rows_set_false = cur.rowcount
                cur.execute(_LIVE_TOTAL_SQL)
                summary.rows_live_total = int(cur.fetchone()[0])

                if mode == "dry_run":
                    conn.rollback()
                    summary.status = "dry_run"
                    log.info(
                        "dry_run_rolled_back",
                        extra={
                            "would_set_true": summary.rows_set_true,
                            "would_set_false": summary.rows_set_false,
                        },
                    )
                else:
                    cur.execute(
                        "INSERT INTO sync.state (source, last_synced_at, last_record_at, finished_at, status, records_synced) "
                        "VALUES (%s, now(), %s, now(), 'ok', %s) "
                        "ON CONFLICT (source) DO UPDATE SET last_synced_at = EXCLUDED.last_synced_at, "
                        "last_record_at = EXCLUDED.last_record_at, finished_at = EXCLUDED.finished_at, "
                        "status = 'ok', error = NULL, records_synced = EXCLUDED.records_synced, updated_at = now()",
                        (
                            _SYNC_STATE_SOURCE,
                            datetime.combine(cap, datetime.min.time(), tzinfo=timezone.utc),
                            summary.rows_live_total,
                        ),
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
            log.error("dv_flag_wire_failed", extra={"error": str(exc)[:500]})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.DATA)

    summary.duration_seconds = round(time.monotonic() - start, 2)
    log.info(
        "dv_flag_wire_done",
        extra={
            "set_true": summary.rows_set_true,
            "set_false": summary.rows_set_false,
            "live_total": summary.rows_live_total,
            "window": [summary.window_start, summary.window_end],
        },
    )
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
