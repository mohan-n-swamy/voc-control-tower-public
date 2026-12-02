"""
specialist_wbr_hematoma_wire — MEA-4: wire order_fact.is_hematoma from the landed Customer VOC sheet.

Source:  voc.complaint — the Postgres mirror of the Customer VOC Google Sheet (loaded by the
         manual voc.db lift; voc_sheet_sync is PG→Sheet only, per its own docstring). Probed on
         prod 2026-08-31: 529 rows with Issue Identified = 'Hematoma' (single exact value, zero
         in 'Not A Complaint'), all with request_id; 239 order_fact rows match.
Rule:    METRIC-REGISTRY §hematoma-per-1000, verbatim semantics — lower(trim(issue_identified))
         = 'hematoma' AND VOC Category (voc.complaint.category) <> 'Not A Complaint'.
Target:  specialist_wbr.order_fact.is_hematoma + hematoma_wire_state (migration 201). This feed OWNS
         those two columns (fact_build's ON CONFLICT list deliberately excludes them). The dv_*
         columns are NEVER touched here — MEA-5/6 own those.
Grain:   request-level: every fact row of a matched request gets TRUE (same precedent as
         voc_case_id; per-FieldSpecialist attribution stays with consumers via denominator_specialist_id).
Window:  [max(--since, 2026-01-01), min(--until, today IST, MAX(voc.complaint.date))].
         'live' is never stamped past the source's own coverage — a row the sheet cannot yet
         speak for keeps needs_live_wire, so an unwired period can never render as zero.
         Within the window: matched rows → TRUE + 'live'; unmatched → FALSE + 'live' (an honest
         zero). Change-only predicates keep the nightly UPDATE small after the first sweep, and
         a complaint that lands late flips FALSE → TRUE on the next run.
Guards:  (a) staleness — voc.complaint freshness is bounded by the manual lift; if MAX(date) is
         more than 10 days old (the ops/data-quality-check.sh tolerance) this worker exits
         UPSTREAM and stamps nothing. (b) row-count guard (FLOWS MEA-4) — if the source holds
         fewer rows than the previous run recorded in sync.state, exit DATA and stamp nothing.
Order:   run nightly AFTER specialist_wbr_fact_build — the build inserts new rows as
         needs_live_wire; this wire then covers them (self-healing on any ordering slip).

Exit codes (src/workers/_cli.py): 0 ok | 1 upstream (source stale/unreadable) |
2 data (source row count shrank) | 3 config (target/source relation absent, bad args).

Invocation:
    python -m src.workers.specialist_wbr_hematoma_wire [--mode apply|dry_run] [--since YYYY-MM-DD] [--until YYYY-MM-DD]
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import typer

from src.lib.sync_db import sync_conn
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import SpecialistWbrHematomaWireSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SYNC_STATE_SOURCE = "specialist_wbr.hematoma_wire"
_R5_FLOOR = date(2026, 1, 1)  # prd.md R5 — nothing earlier is in scope
_STALE_DAYS = 10  # ops/data-quality-check.sh tolerates voc.complaint ≤ 10 days stale

# Registry §hematoma-per-1000 predicate — exact match, 'Not A Complaint' excluded.
_MATCH_PREDICATE = (
    "lower(btrim(c.issue_identified)) = 'hematoma' " "AND lower(COALESCE(btrim(c.category), '')) <> 'not a complaint'"
)

_SET_TRUE_SQL = f"""
UPDATE specialist_wbr.order_fact f
   SET is_hematoma = TRUE, hematoma_wire_state = 'live'
 WHERE f.e_date BETWEEN %(since)s::date AND %(cap)s::date
   AND EXISTS (SELECT 1 FROM voc.complaint c
                WHERE c.request_id = f.request_id AND {_MATCH_PREDICATE})
   AND (f.is_hematoma IS DISTINCT FROM TRUE OR f.hematoma_wire_state <> 'live')
"""

_SET_FALSE_SQL = f"""
UPDATE specialist_wbr.order_fact f
   SET is_hematoma = FALSE, hematoma_wire_state = 'live'
 WHERE f.e_date BETWEEN %(since)s::date AND %(cap)s::date
   AND NOT EXISTS (SELECT 1 FROM voc.complaint c
                    WHERE c.request_id = f.request_id AND {_MATCH_PREDICATE})
   AND (f.is_hematoma IS DISTINCT FROM FALSE OR f.hematoma_wire_state <> 'live')
"""

_SOURCE_STATS_SQL = "SELECT COUNT(*), MAX(date) FROM voc.complaint"
_LIVE_TOTAL_SQL = "SELECT COUNT(*) FROM specialist_wbr.order_fact WHERE hematoma_wire_state = 'live'"


# ---------------------------------------------------------------------------
# Pure functions (unit-tested without a database)
# ---------------------------------------------------------------------------


def _today_ist() -> date:
    # IST = UTC+05:30, no DST — a fixed offset is exact here.
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()


def compute_window(
    since: Optional[date], until: Optional[date], source_max_date: date, today: date
) -> tuple[date, date]:
    """Pure: the [lo, cap] e_date window this run may stamp 'live'.

    Floored at R5; capped at the source's own coverage so 'live' is never claimed
    for a period the sheet cannot yet speak for.
    """
    lo = max(since or _R5_FLOOR, _R5_FLOOR)
    cap = min(until or today, today, source_max_date)
    if cap < lo:
        raise ValueError(f"window cap {cap} before start {lo}")
    return lo, cap


def source_is_stale(source_max_date: Optional[date], today: date, stale_days: int = _STALE_DAYS) -> bool:
    """Pure: True when the sheet mirror is too old to stamp anything 'live'."""
    if source_max_date is None:
        return True
    return (today - source_max_date).days > stale_days


def row_count_shrank(previous: Optional[int], current: int) -> bool:
    """Pure: FLOWS MEA-4 row-count guard — a shrinking source means sheet truncation."""
    return previous is not None and current < previous


def _regclass(cur: Any, name: str) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL", (name,))
    return bool(cur.fetchone()[0])


app = typer.Typer(add_completion=False, help=__doc__)


@app.command()
def main(
    mode: str = typer.Option("apply", help="'apply' (default) | 'dry_run' (report counts, rollback)."),
    since: Optional[str] = typer.Option(None, help="Override window start YYYY-MM-DD (floored at 2026-01-01)."),
    until: Optional[str] = typer.Option(None, help="Override window end YYYY-MM-DD (capped at source coverage)."),
) -> None:
    log = setup_worker_logging("specialist_wbr_hematoma_wire")
    start = time.monotonic()
    summary = SpecialistWbrHematomaWireSummary(mode=mode, status="running")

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
                for rel in ("specialist_wbr.order_fact", "voc.complaint"):
                    if not _regclass(cur, rel):
                        summary.status, summary.error = "error", f"relation absent: {rel}"
                        log.error("relation_missing", extra={"relation": rel})
                        emit_summary(summary)
                        raise typer.Exit(code=ExitCode.CONFIG)

                cur.execute(_SOURCE_STATS_SQL)
                source_rows, source_max = cur.fetchone()
                summary.source_rows = int(source_rows)
                summary.source_max_date = source_max.isoformat() if source_max else None

                if source_is_stale(source_max, today):
                    summary.status, summary.error = (
                        "error",
                        f"voc.complaint stale: MAX(date)={source_max} > {_STALE_DAYS} days old — "
                        "run the sheet lift (tools/lift_voc_complaints.py) before wiring",
                    )
                    log.error("source_stale", extra={"source_max_date": summary.source_max_date})
                    emit_summary(summary)
                    raise typer.Exit(code=ExitCode.UPSTREAM)

                cur.execute("SELECT records_synced FROM sync.state WHERE source = %s", (_SYNC_STATE_SOURCE,))
                row = cur.fetchone()
                previous_rows = int(row[0]) if row and row[0] is not None else None
                if row_count_shrank(previous_rows, int(source_rows)):
                    summary.status, summary.error = (
                        "error",
                        f"row-count guard: voc.complaint has {source_rows} rows, previous run saw {previous_rows}",
                    )
                    log.error("row_count_shrank", extra={"previous": previous_rows, "current": int(source_rows)})
                    emit_summary(summary)
                    raise typer.Exit(code=ExitCode.DATA)

                lo, cap = compute_window(since_d, until_d, source_max, today)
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
                            int(source_rows),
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
            log.error("hematoma_wire_failed", extra={"error": str(exc)[:500]})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.UPSTREAM)

    summary.duration_seconds = round(time.monotonic() - start, 2)
    log.info(
        "hematoma_wire_done",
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
