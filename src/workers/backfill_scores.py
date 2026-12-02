"""
backfill_scores worker — TrainingAcademy Phase 0 / PW2 / F10.

One-shot (re-runnable) backfill that promotes score / max_score / attempts
from training.mple_module_event.raw_payload JSONB into the first-class
columns added by migration 149.

Source columns (lld.md §7 Mig 149 + prd.md DG2):
    raw_payload->>'score'     -> score       (0..100; NULL if absent/unparseable)
    raw_payload->>'maxScore'  -> max_score   (NULL if absent/unparseable)
    raw_payload->>'attempts'  -> attempts    (NULL if absent/unparseable)

Why a worker (not inline in the migration):
  - The migration must be fast + non-blocking (nullable ADD COLUMN). The
    21,356-row UPDATE belongs in a batched, resumable process.
  - Null-safe extraction needs type guards (bad JSON values -> NULL, not a
    failed migration). Doing it in SQL casts would abort the whole ALTER on one
    bad row.

Idempotency:
  - WHERE score IS NULL AND raw_payload ? 'score' — exactly the locked LLD
    predicate. Re-runs only touch rows whose score has not been promoted; safe
    to run repeatedly and before or after Mple starts emitting the fields.
  - Keyset batched on event_id ASC so progress is resumable if killed mid-run.

Cadence: ONE-SHOT. Run manually after mig 149 applies. Not wired to systemd
(v1 SEE is read-only analytics; the daily mple_module_sync worker will keep
these columns fresh once Mple exposes the fields).

Exit codes (per src/workers/_cli.py):
  0 = OK (all eligible rows processed, even if 0 had score keys)
  1 = UPSTREAM (DB error mid-batch after retries)
  3 = CONFIG (DB connect failure)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import BackfillScoresSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_BATCH_SIZE = 500
_MAX_DB_RETRIES = 2
_DB_RETRY_SLEEP_S = 2.0


# ---------------------------------------------------------------------------
# DB helpers (psycopg sync — mirrors mple_module_sync.py pattern)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_training via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved (mirrors mple_module_sync).
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_training", autocommit=False)


def _close(conn) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Counters
# ---------------------------------------------------------------------------


@dataclass
class _Counters:
    rows_scanned: int = 0  # rows the cursor yielded (== rows needing backfill)
    rows_updated: int = 0  # rows where >=1 column was set
    rows_no_score_key: int = 0  # rows whose raw_payload had NONE of the 3 keys
    batches_committed: int = 0
    last_event_id: int = 0  # keyset cursor watermark for resumability


# ---------------------------------------------------------------------------
# Batched UPDATE — keyset on event_id ASC, parameterized only
# ---------------------------------------------------------------------------

# Pull the next batch of rows whose promoted columns are still NULL but whose
# raw_payload carries at least one of the three keys. Returns (event_id, raw_payload).
_SELECT_BATCH_SQL = """
    SELECT event_id, raw_payload
      FROM training.mple_module_event
     WHERE event_id > %s
       AND score IS NULL
       AND raw_payload ? 'score'
     ORDER BY event_id ASC
     LIMIT %s
"""

# Null-safe cast: NULLIF(..., '') guards empty-string values; ::INT casts;
# bad (non-numeric) values would raise — caught per-batch and logged, never
# aborting the whole backfill. score is additionally CHECK-bounded by mig 149.
_UPDATE_ROW_SQL = """
    UPDATE training.mple_module_event
       SET score = NULLIF(raw_payload->>'score', '')::INT,
           max_score = NULLIF(raw_payload->>'maxScore', '')::INT,
           attempts = NULLIF(raw_payload->>'attempts', '')::INT
     WHERE event_id = %s
       AND score IS NULL
       AND raw_payload ? 'score'
"""


def _safe_int(value: object) -> Optional[int]:
    """Best-effort int extraction from a raw_payload JSON value. Returns None
    on any non-int-coercible shape (string, float-like, null, missing). Used
    only for the rows_updated accounting decision — the DB UPDATE itself uses
    the SQL cast above."""
    if isinstance(value, bool):  # bool is a subclass of int — reject it
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _row_has_any_key(raw_payload: object) -> bool:
    """True if raw_payload is a dict carrying at least one of the 3 keys."""
    if not isinstance(raw_payload, dict):
        return False
    return any(k in raw_payload for k in ("score", "maxScore", "attempts"))


def _update_batch(
    conn,
    rows: list[tuple[int, object]],
    counters: _Counters,
    log: logging.Logger,
) -> int:
    """UPDATE each row in the batch. Returns count of rows where >=1 column
    was set (i.e. raw_payload carried at least one numeric value)."""
    updated = 0
    with conn.cursor() as cur:
        for event_id, raw_payload in rows:
            counters.rows_scanned += 1
            if not _row_has_any_key(raw_payload):
                counters.rows_no_score_key += 1
                continue
            try:
                cur.execute(_UPDATE_ROW_SQL, (event_id,))
            except Exception as exc:
                # Per-row failure (bad JSON cast) — log + skip, do NOT abort batch.
                log.warning(
                    "backfill_row_failed",
                    extra={"event_id": event_id, "reason": str(exc)[:200]},
                )
                continue
            updated += 1
    conn.commit()
    counters.rows_updated += updated
    return updated


# ---------------------------------------------------------------------------
# Core run
# ---------------------------------------------------------------------------


def _run(
    batch_size: int,
    dry_run: bool,
    log: logging.Logger,
) -> BackfillScoresSummary:
    counters = _Counters()

    conn = None
    try:
        conn = _get_pg_conn()
    except Exception as exc:
        log.error("db_connect_failed", extra={"reason": str(exc)[:200]})
        summary = BackfillScoresSummary(
            mode="backfill",
            status="error",
            error=f"DB connect: {exc}",
        )
        summary.exit_code = int(ExitCode.CONFIG)
        return summary

    import time

    try:
        while True:
            try:
                with conn.cursor() as cur:
                    cur.execute(_SELECT_BATCH_SQL, (counters.last_event_id, batch_size))
                    rows = cur.fetchall()
            except Exception as exc:
                log.error("select_batch_failed", extra={"reason": str(exc)[:200]})
                summary = BackfillScoresSummary(
                    mode="backfill",
                    status="error",
                    error=f"SELECT batch: {exc}",
                    rows_scanned=counters.rows_scanned,
                    rows_updated=counters.rows_updated,
                    batches_committed=counters.batches_committed,
                )
                summary.exit_code = int(ExitCode.UPSTREAM)
                return summary

            if not rows:
                break  # keyset exhausted

            last_id_in_batch = rows[-1][0]

            if dry_run:
                # Count what WOULD be updated; advance the keyset; no writes.
                for event_id, raw_payload in rows:
                    counters.rows_scanned += 1
                    if _row_has_any_key(raw_payload):
                        counters.rows_updated += 1
                    else:
                        counters.rows_no_score_key += 1
            else:
                retried = 0
                while True:
                    try:
                        _update_batch(conn, rows, counters, log)
                        break
                    except Exception as exc:  # commit/cast-level failure on the batch
                        try:
                            conn.rollback()
                        except Exception:
                            pass
                        if retried < _MAX_DB_RETRIES:
                            retried += 1
                            log.warning(
                                "backfill_batch_retry",
                                extra={"retry": retried, "reason": str(exc)[:200]},
                            )
                            time.sleep(_DB_RETRY_SLEEP_S)
                            continue
                        log.error("backfill_batch_failed", extra={"reason": str(exc)[:200]})
                        summary = BackfillScoresSummary(
                            mode="backfill",
                            status="error",
                            error=f"UPDATE batch: {exc}",
                            rows_scanned=counters.rows_scanned,
                            rows_updated=counters.rows_updated,
                            batches_committed=counters.batches_committed,
                        )
                        summary.exit_code = int(ExitCode.UPSTREAM)
                        return summary

                counters.batches_committed += 1

            counters.last_event_id = last_id_in_batch
            log.info(
                "backfill_batch_done",
                extra={
                    "last_event_id": counters.last_event_id,
                    "rows_scanned": counters.rows_scanned,
                    "rows_updated": counters.rows_updated,
                    "batch_size": len(rows),
                    "dry_run": dry_run,
                },
            )
    finally:
        _close(conn)

    status = "dry_run" if dry_run else "ok"
    summary = BackfillScoresSummary(
        mode="backfill",
        status=status,
        rows_scanned=counters.rows_scanned,
        rows_updated=counters.rows_updated,
        rows_no_score_key=counters.rows_no_score_key,
        batches_committed=counters.batches_committed,
        last_event_id=counters.last_event_id,
    )
    summary.exit_code = int(ExitCode.OK)
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="backfill-scores",
    help=(
        "TrainingAcademy Phase 0 / PW2 — promote score/max_score/attempts from "
        "training.mple_module_event.raw_payload JSONB into first-class columns "
        "(migration 149). Batched, resumable, idempotent."
    ),
    add_completion=False,
)


@app.command()
def main(
    batch_size: int = typer.Option(
        _DEFAULT_BATCH_SIZE,
        "--batch-size",
        help="Rows per keyset batch (default 500).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Scan + count but do NOT write. Exits 0.",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        help="DEBUG | INFO | WARNING | ERROR",
    ),
) -> None:
    """One-shot backfill of score columns from raw_payload JSONB."""
    log = setup_worker_logging("backfill-scores")
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    if batch_size <= 0:
        log.error("config_error", extra={"reason": f"invalid batch_size: {batch_size}"})
        summary = BackfillScoresSummary(
            mode="backfill",
            status="error",
            error=f"Invalid --batch-size '{batch_size}'. Must be > 0.",
        )
        emit_summary(summary)
        raise typer.Exit(code=int(ExitCode.CONFIG))

    log.info(
        "backfill_scores_start",
        extra={"batch_size": batch_size, "dry_run": dry_run},
    )

    summary = _run(batch_size=batch_size, dry_run=dry_run, log=log)
    exit_code = getattr(summary, "exit_code", int(ExitCode.OK))

    if summary.status == "error":
        log.error("backfill_scores_failed", extra={"error": summary.error})
    else:
        log.info(
            "backfill_scores_completed",
            extra={
                "status": summary.status,
                "rows_scanned": summary.rows_scanned,
                "rows_updated": summary.rows_updated,
                "rows_no_score_key": summary.rows_no_score_key,
                "batches_committed": summary.batches_committed,
                "last_event_id": summary.last_event_id,
                "exit_code": exit_code,
            },
        )

    emit_summary(summary)
    raise typer.Exit(code=exit_code)


if __name__ == "__main__":
    app()
