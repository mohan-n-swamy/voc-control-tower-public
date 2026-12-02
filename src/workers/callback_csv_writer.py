"""
callback-csv-writer — emits an TelephonyProvider "Push Data Campaign" CSV for the
VoC team to upload manually via the TelephonyProvider admin UI.

Per HLD §200-203 + LLD §823: the TelephonyProvider API client was explicitly dropped
from the architecture. Outbound dial workflow is:

  1. THIS WORKER reads nps.callback_queue rows where status='pending'
     (and scheduled_at <= now)
  2. Writes data/outputs/TelephonyProvider-callbacks-YYYY-MM-DD.csv
  3. Marks each emitted row status='queued' + writes nps.queue_state_log
     entry with by_actor='callback-csv-writer'
  4. VoC team manually uploads the CSV to TelephonyProvider UI
  5. TelephonyProvider dials, records to S3
  6. cdr_import worker picks up the CDR export
  7. stt_worker transcribes the recording
  8. llm_extract_worker classifies

CSV format (column order, header row):
  queue_id,customer_phone,nps,is_vpp,scheduled_at,specialist_id,feedback_uuid

phone format: +91-prefixed if not already (E.164). 10-digit input → +91 prepend.

Invocation:
  python -m src.workers.callback_csv_writer --output-dir data/outputs/
  python -m src.workers.callback_csv_writer --output-dir data/outputs/ --dry-run
  python -m src.workers.callback_csv_writer --output-dir data/outputs/ --max-rows 200

Exit codes:
  0 = ok | 1 = upstream-error (DB) | 2 = data-error (no rows / invalid phone)
  3 = config-error
"""

from __future__ import annotations

import csv
import logging
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import SyncSummary

_DEFAULT_MAX_ROWS = 500


# 2026-05-20 (Ax2 P1-1): consolidated into src/lib/phone_e164.normalize_to_e164
# which now subsumes the dash/space-strip behavior + adds all-same-digit
# rejection + 0091 prefix handling. Keep thunk for backward-compat with any
# external monkeypatching; new callers should import directly from the lib.
from src.lib.phone_e164 import normalize_to_e164 as _normalize_phone


def _output_filename(out_dir: Path, today: Optional[date] = None) -> Path:
    today = today or datetime.now(tz=timezone.utc).date()
    return out_dir / f"TelephonyProvider-callbacks-{today.isoformat()}.csv"


# ---------------------------------------------------------------------------
# DB I/O — psycopg, deferred-import for --dry-run + tests without psycopg.
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_orchestrator via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


def _fetch_pending(conn, max_rows: int) -> list[dict]:
    """SELECT pending callback_queue rows whose scheduled_at <= now()."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT queue_id, feedback_uuid, request_id, specialist_id,
                   customer_phone, nps, is_vpp, scheduled_at
            FROM nps.callback_queue
            WHERE status = 'pending'
              AND (scheduled_at IS NULL OR scheduled_at <= NOW())
            ORDER BY scheduled_at NULLS LAST, queue_id
            LIMIT %s
            """,
            (max_rows,),
        )
        cols = (
            "queue_id",
            "feedback_uuid",
            "request_id",
            "specialist_id",
            "customer_phone",
            "nps",
            "is_vpp",
            "scheduled_at",
        )
        return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]


def _log_pii_export(conn, *, filename: str, row_count: int) -> None:
    """Best-effort INSERT into audit.pii_access recording the CSV export event.

    Uses a direct INSERT (no SECURITY DEFINER helper needed — worker owns the
    voc_orchestrator role which has INSERT on audit.pii_access per mig 029/057).

    Failures are silently swallowed so that audit-log unavailability never
    blocks CSV generation for the VoC team.
    """
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO audit.pii_access
                    (field, accessor, accessor_role, request_id_context, reason, accessed_at)
                VALUES (%s, %s, %s, %s, %s, NOW())
                """,
                (
                    "customer_phone",
                    "callback_csv_writer",  # actor (system worker, not human)
                    "system_worker",
                    f"file:{filename}:row_count:{row_count}",  # composite target key
                    f"TelephonyProvider push-data CSV export; {row_count} phone(s); source=nps.callback_queue",
                ),
            )
            # Commit is handled by the caller's existing conn.commit() after _mark_queued.
    except Exception as exc:  # noqa: BLE001
        # Note: "filename" is a reserved LogRecord attr; use "csv_filename" to avoid KeyError.
        logging.getLogger("callback-csv-writer").warning(
            "audit_pii_export_failed",
            extra={"reason": str(exc), "csv_filename": filename},
        )


def _log_file_metadata(log: logging.Logger, out_path: Path, row_count: int) -> None:
    """Emit structured INFO log with file metadata for journalctl."""
    try:
        stat = out_path.stat()
        # Note: "filename" is a reserved LogRecord attr; use "csv_filename" to avoid KeyError.
        log.info(
            "csv_file_metadata",
            extra={
                "csv_filename": out_path.name,
                "row_count": row_count,
                "mtime": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                "size_bytes": stat.st_size,
            },
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("csv_file_metadata_failed", extra={"reason": str(exc)})


def _mark_queued(conn, queue_ids: list[int], reason: str = "callback-csv-writer") -> None:
    """status='pending' → 'queued' + write state-log entry per row."""
    if not queue_ids:
        return
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE nps.callback_queue
               SET status = 'queued',
                   updated_at = NOW()
             WHERE queue_id = ANY(%s)
               AND status = 'pending'
            """,
            (queue_ids,),
        )
        # state-log: one row per queue_id
        cur.executemany(
            """
            INSERT INTO nps.queue_state_log
                (queue_id, from_status, to_status, by_actor, reason)
            VALUES (%s, 'pending', 'queued', 'callback-csv-writer', %s)
            """,
            [(qid, reason) for qid in queue_ids],
        )


# ---------------------------------------------------------------------------
# CSV writer
# ---------------------------------------------------------------------------


def _write_csv(out_path: Path, rows: list[dict]) -> tuple[int, list[int]]:
    """Write rows to out_path. Returns (written_count, skipped_queue_ids).

    Phone normalization: rows with un-normalisable phone are SKIPPED (not written
    + not marked queued). Caller logs them.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    skipped: list[int] = []
    written: list[dict] = []
    for r in rows:
        phone = _normalize_phone(r.get("customer_phone"))
        if not phone:
            skipped.append(int(r["queue_id"]))
            continue
        written.append(
            {
                "queue_id": r["queue_id"],
                "customer_phone": phone,
                "nps": r["nps"] if r["nps"] is not None else "",
                "is_vpp": "1" if r.get("is_vpp") else "0",
                "scheduled_at": (r["scheduled_at"].isoformat() if r.get("scheduled_at") else ""),
                "specialist_id": r.get("specialist_id") or "",
                "feedback_uuid": r["feedback_uuid"],
            }
        )

    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "queue_id",
                "customer_phone",
                "nps",
                "is_vpp",
                "scheduled_at",
                "specialist_id",
                "feedback_uuid",
            ],
        )
        writer.writeheader()
        for row in written:
            writer.writerow(row)
    return len(written), skipped


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="callback-csv-writer",
    help="Emit TelephonyProvider push-data CSV for VoC team manual upload.",
    add_completion=False,
)


@app.command()
def main(
    output_dir: str = typer.Option(
        "data/outputs",
        "--output-dir",
        help="Directory to write TelephonyProvider-callbacks-YYYY-MM-DD.csv into.",
    ),
    max_rows: int = typer.Option(
        _DEFAULT_MAX_ROWS,
        "--max-rows",
        help="Cap rows per CSV. Default 500 to avoid bulk-upload limits.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Read-only — count pending rows; no CSV written, no DB updates.",
    ),
) -> None:
    """Read pending callbacks → write CSV → mark queued."""
    log = setup_worker_logging("callback-csv-writer")
    out_dir = Path(output_dir)

    if dry_run:
        try:
            conn = _get_pg_conn()
        except Exception as exc:
            summary = SyncSummary(
                rows_seen=0,
                rows_upserted=0,
                new_records=0,
                history_rows_added=0,
                errors=[f"dry_run: DB unreachable ({exc}); no count available"],
            )
            log.warning("dry_run_db_unavailable", extra={"reason": str(exc)})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)
        try:
            rows = _fetch_pending(conn, max_rows)
            log.info("dry_run_pending_count", extra={"count": len(rows)})
            summary = SyncSummary(
                rows_seen=len(rows),
                rows_upserted=0,
                new_records=0,
                history_rows_added=0,
                errors=[f"dry_run=True; would write {len(rows)} rows to " f"{_output_filename(out_dir).name}"],
            )
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)
        finally:
            conn.close()

    # Live path.
    try:
        conn = _get_pg_conn()
    except Exception as exc:
        summary = SyncSummary(
            rows_seen=0,
            rows_upserted=0,
            new_records=0,
            history_rows_added=0,
            errors=[f"DB connection failed: {exc}"],
        )
        log.error("db_unreachable", extra={"reason": str(exc)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)

    try:
        rows = _fetch_pending(conn, max_rows)
        if not rows:
            log.info("no_pending_callbacks")
            summary = SyncSummary(
                rows_seen=0,
                rows_upserted=0,
                new_records=0,
                history_rows_added=0,
                errors=[],
            )
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        out_path = _output_filename(out_dir)
        written, skipped = _write_csv(out_path, rows)

        # Only mark queued the queue_ids that were actually written.
        written_ids = [int(r["queue_id"]) for r in rows if int(r["queue_id"]) not in skipped]
        _mark_queued(conn, written_ids, reason=f"csv:{out_path.name}")

        # Best-effort audit log — inside same TX as _mark_queued; committed below.
        _log_pii_export(conn, filename=out_path.name, row_count=written)

        conn.commit()

        # File metadata to journalctl — after commit so stat reflects the final file.
        _log_file_metadata(log, out_path, written)

        log.info(
            "csv_written",
            extra={
                "path": str(out_path),
                "written": written,
                "skipped_count": len(skipped),
                "skipped_queue_ids": skipped,
            },
        )

        errors = []
        if skipped:
            errors.append(f"{len(skipped)} rows skipped (un-normalisable phone): " f"queue_ids={skipped}")

        summary = SyncSummary(
            rows_seen=len(rows),
            rows_upserted=written,
            new_records=written,
            history_rows_added=len(written_ids),  # state-log rows
            errors=errors,
        )
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)
    except typer.Exit:
        raise
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        summary = SyncSummary(
            rows_seen=0,
            rows_upserted=0,
            new_records=0,
            history_rows_added=0,
            errors=[f"writer failed: {exc}"],
        )
        log.error("writer_failed", extra={"reason": str(exc)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)
    finally:
        try:
            conn.close()
        except Exception:
            pass


if __name__ == "__main__":
    app()
