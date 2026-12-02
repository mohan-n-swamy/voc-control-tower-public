"""
cdr-import worker — LLD §5.

Ingests the VoC team's daily CDR CSV export from TelephonyProvider UI.
Each row → upsert nps.callback_queue + fetch mp3 from S3 → write TelephonyProvider.call_recording.
Idempotent: file-hash + row-hash dedup prevents double-processing.

Invocation (LLD §5.2):
    python -m src.workers.cdr_import --csv <PATH> [options]
    python -m src.workers.cdr_import --csv <PATH> --bulk [options]

Exit codes:
    0 = ok | 1 = upstream-error (S3 down) | 2 = data-error (CSV malformed) | 3 = config-error

Security contract (LLD §5.4):
    recording_url MUST match the S3 allowlist regex or row is failed (SSRF guard).

Bulk mode (--bulk):
    Iterates all rows in the CSV (respecting --limit), fetches each S3 mp3,
    persists to TelephonyProvider.call_recording, emits a per-row JSON summary array in output.
    Single-row contract (no --bulk) is preserved unchanged.

Phase 0 scaffold: upstream calls stubbed; exits 3 unless --dry-run.
"""

from __future__ import annotations

import csv as csv_module
import hashlib
import json as _json
import os
import re
from pathlib import Path
from typing import Optional

import typer

from src.lib.phone_e164 import normalize_to_e164
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import CdrImportSummary

# S3 allowlist pattern (LLD §5.4 — hardcoded here; G-5.2 lint enforces this location).
# Two known recording-host shapes — both TelephonyProvider/Kookoo:
#   - ap-south-1 / 3m-pu.TelephonyProvider.com         (legacy export endpoint)
#   - ap-southeast-1 / recordings.kookoo.in   (2026-05-19 CDR export endpoint)
# SSRF guard still holds — both are TelephonyProvider-owned recording buckets.
S3_URL_ALLOWLIST_PATTERN = (
    r"^https://s3\."
    r"(ap-south-1\.amazonaws\.com/3m-pu\.TelephonyProvider\.com"
    r"|ap-southeast-1\.amazonaws\.com/recordings\.kookoo\.in)"
    r"/NorthstarOps/.*\.mp3$"
)
_S3_URL_RE = re.compile(S3_URL_ALLOWLIST_PATTERN)

# Max CDR file size (LLD §5.6 V-gate). Bumped 2026-05-19 from 50→128 MB —
# full-year CDR export is 66 MB; leaves headroom for wider date ranges.
_MAX_FILE_BYTES = 128 * 1024 * 1024  # 128 MB

# CDR column mapping (lifted from tools/listen_call.py — canonical)
_CDR_COLUMN_MAP = {
    "UCID": "ucid",
    "Call ID": "call_id",
    "Call Type": "call_type",
    "Campaign": "campaign",
    "Skill": "skill",
    "Location": "location",
    "Caller No": "caller_no",
    "Caller_E164": "caller_e164",
    "Call Date": "call_date",
    "Queue Time": "queue_time",
    "Start Time": "start_time",
    "Pickup Time": "pickup_time",
    "Time to Answer": "time_to_answer",
    "Hold Time": "hold_time",
    "End Time": "end_time",
    "Talk Time": "talk_time",
    "Duration": "duration",
    "Call Event": "call_event",
    "Dialed Number": "dialed_number",
    "Agent": "agent_name",
    "Status": "status",
    "Dial Status": "dial_status",
    "Customer Dial Status": "customer_dial_status",
    "Agent Dial Status": "agent_dial_status",
    "Wrapup Start Time": "wrapup_start_time",
    "Wrapup End Time": "wrapup_end_time",
    "Disposition": "disposition",
    "DialOut Name": "dialout_name",
    "Transfer Type": "transfer_type",
    "Transferred To": "transferred_to",
    "Hangup By": "hangup_by",
    "UUI": "uui",
    "Comments": "comments",
    "Customer Ring Time": "customer_ring_time",
    "Recording URL": "recording_url",
    "Agent ID": "agent_id",
    "Ratings": "ratings",
    "Rating Comments": "rating_comments",
    "DynamicDid": "dynamic_did",
    "DID": "did",
    "Dial Count": "dial_count",
    "Dial DID": "dial_did",
}

app = typer.Typer(
    name="cdr-import",
    help="Ingest TelephonyProvider CDR CSV export → nps.callback_queue + TelephonyProvider.call_recording. See LLD §5.",
    add_completion=False,
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_row(row: dict) -> str:
    """Deterministic hash of key CDR row fields for row-level dedup."""
    key = "|".join(
        [
            row.get("ucid", ""),
            row.get("call_id", ""),
            row.get("recording_url", ""),
            row.get("call_date", ""),
        ]
    )
    return hashlib.sha256(key.encode()).hexdigest()


_AGENT_EMAIL_MAP: dict[str, str] = {
    "support agent a": "staff2@ops.example.org",
    "supportagenta": "staff2@ops.example.org",
    "SupportLead voc": "staff3@ops.example.org",
    "supportlead": "staff3@ops.example.org",
    "support agent b voc": "staff4@ops.example.org",
    "agent2571": "staff4@ops.example.org",
    "support agent c voc": "staff5@ops.example.org",
    "supportagentc": "staff5@ops.example.org",
    "supportagentd": "staff6@ops.example.org",
}


def _normalize_row(raw: dict) -> dict:
    return {dest: raw.get(src, "") for src, dest in _CDR_COLUMN_MAP.items()}


def _normalize_caller_no(raw: str) -> str | None:
    """Normalize raw Caller No to E.164 (+91XXXXXXXXXX) or return None if blank.

    Idempotent: already-E.164 values pass through unchanged.
    Single source of truth for caller_no normalization across both the
    single-row (default) and bulk paths.
    """
    stripped = raw.strip()
    if not stripped:
        return None
    return normalize_to_e164(stripped)


def _parse_call_started_at(call_date: str, start_time: str):
    """'01-03-2026' + '19:50:37' → timezone-aware datetime (IST)."""
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        dt = datetime.strptime(f"{call_date} {start_time}", "%d-%m-%Y %H:%M:%S")
        return dt.replace(tzinfo=ZoneInfo("Asia/Kolkata"))
    except Exception:
        return None


def _parse_talk_time_s(talk_time: str) -> int:
    """'00:14:03' → 843 seconds. Returns 0 on parse error."""
    try:
        parts = talk_time.split(":")
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
        return 0
    except Exception:
        return 0


def _validate_s3_url(url: str) -> bool:
    """SSRF guard: True iff url matches S3_URL_ALLOWLIST_PATTERN."""
    return bool(_S3_URL_RE.match(url.strip()))


def _fetch_recording_to_dir(url: str, dest_dir: Path) -> tuple[Path, str]:
    """Download mp3, sha256-dedup, return (path, sha256)."""
    import requests

    tmp_path = dest_dir / f".tmp.{os.getpid()}.mp3"
    with requests.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(tmp_path, "wb") as fh:
            for chunk in r.iter_content(chunk_size=1 << 20):
                if chunk:
                    fh.write(chunk)
    file_hash = _sha256_file(tmp_path)
    final = dest_dir / f"{file_hash}.mp3"
    if final.exists():
        tmp_path.unlink()
    else:
        tmp_path.rename(final)
    return final, file_hash


# ---------------------------------------------------------------------------
# CLI command
# ---------------------------------------------------------------------------


def _process_single_row_bulk(
    i: int,
    raw: dict,
    file_id: int,
    cur,
    recordings_dir: Path,
    no_fetch_recordings: bool,
) -> dict:
    """Process one CDR row in bulk mode.

    Returns a per-row summary dict with: row_index, ucid, call_id,
    status ('imported'|'skipped_dup'|'failed'), recording_fetched, error.
    """
    result: dict = {
        "row_index": i,
        "ucid": "",
        "call_id": "",
        "status": "failed",
        "recording_fetched": False,
        "error": None,
    }
    try:
        norm = _normalize_row(raw)
        row_sha256 = _sha256_row(norm)
        ucid = norm.get("ucid", "").strip()
        recording_url = norm.get("recording_url", "").strip()
        call_id = norm.get("call_id", "").strip()

        result["ucid"] = ucid
        result["call_id"] = call_id

        caller_no_raw = norm.get("caller_no", "").strip()
        caller_no = _normalize_caller_no(caller_no_raw)
        call_status = norm.get("status", "").strip() or None  # Answered / Unanswered / Unknown
        talk_time_s = _parse_talk_time_s(norm.get("talk_time", ""))
        started_at = _parse_call_started_at(norm.get("call_date", ""), norm.get("start_time", ""))
        agent_name_v = norm.get("agent_name", "").strip() or None
        agent_email = _AGENT_EMAIL_MAP.get((agent_name_v or "").lower()) if agent_name_v else None

        # Row-level dedup. Explicit ::text casts on text columns so psycopg3
        # has zero ambiguity on parameter types (2026-05-19 — repeated
        # IndeterminateDatatype on $4 cdr_call_id with implicit type
        # inference; defeated by ::text casts on text columns).
        cur.execute(
            "INSERT INTO cdr.import_row "
            "(file_id, row_num, row_sha256, cdr_call_id, customer_phone, recording_url, "
            "call_status, call_started_at, talk_time_s, agent_name, agent_email, status) "
            "VALUES (%s, %s, %s::text, %s::text, %s::text, %s::text, %s::text, %s, %s, %s::text, %s::text, %s::text) "
            "ON CONFLICT (row_sha256) DO NOTHING RETURNING import_row_id",
            (
                file_id,
                i,
                row_sha256,
                call_id,
                caller_no,
                recording_url,
                call_status,
                started_at,
                talk_time_s,
                agent_name_v,
                agent_email,
                "imported",
            ),
        )
        if not cur.fetchone():
            result["status"] = "skipped_dup"
            return result

        # Resolve nps.callback_queue — cdr_call_id > recording_url > phone
        # Only answered calls with talk_time update the s3_recording_url
        cur.execute(
            "SELECT queue_id, status FROM nps.callback_queue "
            "WHERE cdr_call_id = %s OR (s3_recording_url = %s AND s3_recording_url != '') "
            "OR (customer_phone = %s AND customer_phone IS NOT NULL AND %s IS NOT NULL) "
            "ORDER BY scheduled_at DESC NULLS LAST, queue_id DESC "
            "LIMIT 1",
            (call_id, recording_url, caller_no, caller_no),
        )
        queue_row = cur.fetchone()

        # Only advance queue with ANSWERED calls that have actual talk time
        is_answered = (call_status == "Answered") and (talk_time_s > 0)
        if queue_row:
            qid, qstatus = queue_row
            if qstatus in ("pending", "queued", "dialed", "no_answer") and is_answered:
                cur.execute(
                    "UPDATE nps.callback_queue SET status = 'recording_received', "
                    "updated_at = NOW(), s3_recording_url = %s, cdr_call_id = %s "
                    "WHERE queue_id = %s",
                    (recording_url, call_id, qid),
                )
        else:
            # Create new queue entry for calls outside the NPS flow
            # Only answered calls create queue entries (unanswered = no conversation)
            if (ucid or call_id) and is_answered:
                cur.execute(
                    """
                    INSERT INTO nps.callback_queue
                        (feedback_uuid, cdr_call_id, s3_recording_url, status)
                    VALUES (%s, %s, %s, 'recording_received')
                    ON CONFLICT (feedback_uuid) DO NOTHING
                    RETURNING queue_id
                    """,
                    (ucid or call_id, call_id, recording_url),
                )
                cur.fetchone()

        # Fetch S3 recording → persist to TelephonyProvider.call_recording
        if not no_fetch_recordings and recording_url:
            if not _validate_s3_url(recording_url):
                result["error"] = f"SSRF blocked: {recording_url[:80]}"
                result["status"] = "failed"
                return result

            # Get queue_id for FK
            cur.execute(
                "SELECT queue_id FROM nps.callback_queue WHERE cdr_call_id = %s LIMIT 1",
                (call_id,),
            )
            qid_row = cur.fetchone()
            qid_for_rec = qid_row[0] if qid_row else None

            url_hash = hashlib.sha256(recording_url.encode()).hexdigest()
            cur.execute(
                "SELECT recording_id FROM TelephonyProvider.call_recording WHERE s3_url_hash = %s LIMIT 1",
                (url_hash,),
            )
            if not cur.fetchone():
                rec_path, file_hash = _fetch_recording_to_dir(recording_url, recordings_dir)
                rec_path.stat()  # raises if download failed — guard before DB insert
                cur.execute(
                    """
                    INSERT INTO TelephonyProvider.call_recording
                        (queue_id, file_path, file_hash, recording_url_source,
                         s3_url_hash, purge_at)
                    VALUES (%s, %s, %s, %s, %s, NOW() + INTERVAL '90 days')
                    ON CONFLICT (file_hash) DO NOTHING
                    """,
                    (qid_for_rec, str(rec_path), file_hash, recording_url, url_hash),
                )
                result["recording_fetched"] = True

        result["status"] = "imported"
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
        result["status"] = "failed"

    return result


@app.command()
def main(
    csv: str = typer.Option(
        ...,
        "--csv",
        help="Path to the TelephonyProvider CDR CSV file.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Parse + validate only; no DB or S3 calls.",
    ),
    no_fetch_recordings: bool = typer.Option(
        False,
        "--no-fetch-recordings",
        help="Skip S3 mp3 download; only upsert queue rows.",
    ),
    limit: Optional[int] = typer.Option(
        None,
        "--limit",
        help="Cap rows processed (smoke-test aid).",
    ),
    bulk: bool = typer.Option(
        False,
        "--bulk",
        help=(
            "Process all rows in CSV (not just the first). "
            "Iterates rows, fetches each S3 mp3, persists to TelephonyProvider.call_recording. "
            "Emits per-row JSON summary array alongside the aggregate CdrImportSummary. "
            "Single-row contract (no --bulk) is preserved unchanged."
        ),
    ),
) -> None:
    """Ingest TelephonyProvider CDR CSV export. See LLD §5."""
    log = setup_worker_logging("cdr-import")

    log.info(
        "cdr_import_start",
        extra={"csv": csv, "dry_run": dry_run, "no_fetch": no_fetch_recordings},
    )

    if dry_run:
        # Parse the file if it exists; otherwise return a zeroed summary.
        csv_path = Path(csv)
        rows_seen = 0
        rows_failed = 0
        errors: list[str] = []

        if csv_path.exists():
            try:
                nbytes = csv_path.stat().st_size
                if nbytes > _MAX_FILE_BYTES:
                    errors.append(f"file too large: {nbytes} bytes > {_MAX_FILE_BYTES}")
                else:
                    file_sha256 = _sha256_file(csv_path)
                    with open(csv_path, encoding="utf-8", errors="replace", newline="") as fh:
                        for i, raw in enumerate(csv_module.DictReader(fh)):
                            if limit is not None and i >= limit:
                                break
                            rows_seen += 1
                            norm = _normalize_row(raw)
                            url = norm.get("recording_url", "").strip()
                            if url and not _validate_s3_url(url):
                                errors.append(f"row {i}: SSRF blocked url: {url[:80]}")
                                rows_failed += 1
            except Exception as e:
                errors.append(f"CSV parse error: {type(e).__name__}: {e}")
        else:
            file_sha256 = "dry_run_no_hash"
            errors.append("dry_run=True, no upstream calls made")

        summary = CdrImportSummary(
            file_id=0,
            file_sha256=file_sha256 if csv_path.exists() and not errors else "dry_run_no_hash",
            rows_seen=rows_seen,
            rows_imported=0,
            rows_skipped_dup=0,
            rows_failed=rows_failed,
            queue_rows_created=0,
            queue_rows_advanced=0,
            recordings_fetched=0,
            errors=errors or ["dry_run=True, no upstream calls made"],
        )
        log.info("cdr_import_dry_run_ok")
        emit_summary(summary)  # MUST be the very last stdout line
        raise typer.Exit(code=ExitCode.OK)

    # -------------------------------------------------------------------------
    # Phase 1: full CDR import pipeline.
    # -------------------------------------------------------------------------
    csv_path = Path(csv)

    # Guard: file must exist and be readable
    if not csv_path.exists():
        summary = CdrImportSummary(
            file_id=0,
            file_sha256="",
            rows_seen=0,
            rows_imported=0,
            rows_skipped_dup=0,
            rows_failed=0,
            queue_rows_created=0,
            queue_rows_advanced=0,
            recordings_fetched=0,
            errors=[f"CSV file not found: {csv}"],
        )
        log.error("data_error", extra={"reason": f"CSV not found: {csv}"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.DATA)

    # Guard: file size
    nbytes = csv_path.stat().st_size
    if nbytes > _MAX_FILE_BYTES:
        summary = CdrImportSummary(
            file_id=0,
            file_sha256="",
            rows_seen=0,
            rows_imported=0,
            rows_skipped_dup=0,
            rows_failed=0,
            queue_rows_created=0,
            queue_rows_advanced=0,
            recordings_fetched=0,
            errors=[f"file too large: {nbytes} bytes > {_MAX_FILE_BYTES}"],
        )
        log.error("data_error", extra={"reason": "file too large"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.DATA)

    file_sha256 = _sha256_file(csv_path)

    # DB connection
    try:
        import psycopg  # noqa: F401 — availability-probe import
    except ImportError:
        summary = CdrImportSummary(
            file_id=0,
            file_sha256=file_sha256,
            rows_seen=0,
            rows_imported=0,
            rows_skipped_dup=0,
            rows_failed=0,
            queue_rows_created=0,
            queue_rows_advanced=0,
            recordings_fetched=0,
            errors=["psycopg not available"],
        )
        log.error("config_error", extra={"reason": "psycopg not available"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # Substrate move 2026-05-16: route through src.lib.sync_db.
    try:
        from src.lib.sync_db import get_sync_conn

        conn = get_sync_conn("voc_cdr_import")
    except Exception as e:
        summary = CdrImportSummary(
            file_id=0,
            file_sha256=file_sha256,
            rows_seen=0,
            rows_imported=0,
            rows_skipped_dup=0,
            rows_failed=0,
            queue_rows_created=0,
            queue_rows_advanced=0,
            recordings_fetched=0,
            errors=[f"DB connection failed: {e}"],
        )
        log.error("config_error", extra={"reason": str(e)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    recordings_dir = Path(os.environ.get("RECORDINGS_DIR", "data/recordings"))
    recordings_dir.mkdir(parents=True, exist_ok=True)

    rows_seen = rows_imported = rows_skipped_dup = rows_failed = 0
    queue_rows_created = queue_rows_advanced = recordings_fetched = 0
    errors_list: list[str] = []
    file_id = 0

    with conn:
        with conn.cursor() as cur:
            # File-level dedup (LLD §5.4)
            cur.execute(
                """
                INSERT INTO cdr.import_file (file_path, file_sha256, status)
                VALUES (%s, %s, 'processing')
                ON CONFLICT (file_sha256) DO NOTHING
                RETURNING file_id
                """,
                (str(csv_path), file_sha256),
            )
            result = cur.fetchone()
            if not result:
                # File already processed
                cur.execute(
                    "SELECT file_id FROM cdr.import_file WHERE file_sha256 = %s",
                    (file_sha256,),
                )
                existing = cur.fetchone()
                file_id = existing[0] if existing else 0
                summary = CdrImportSummary(
                    file_id=file_id,
                    file_sha256=file_sha256,
                    rows_seen=0,
                    rows_imported=0,
                    rows_skipped_dup=0,
                    rows_failed=0,
                    queue_rows_created=0,
                    queue_rows_advanced=0,
                    recordings_fetched=0,
                    errors=["file already imported (file-level dedup)"],
                )
                log.info("cdr_import_file_dedup", extra={"file_sha256": file_sha256})
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.OK)

            file_id = result[0]

            # ----------------------------------------------------------------
            # Stream rows — bulk mode or single-row mode
            # ----------------------------------------------------------------
            bulk_row_results: list[dict] = []

            with open(csv_path, encoding="utf-8", errors="replace", newline="") as fh:
                for i, raw in enumerate(csv_module.DictReader(fh)):
                    if limit is not None and i >= limit:
                        break
                    rows_seen += 1

                    if bulk:
                        # --bulk: delegate to helper; accumulate per-row summaries
                        row_result = _process_single_row_bulk(i, raw, file_id, cur, recordings_dir, no_fetch_recordings)
                        bulk_row_results.append(row_result)
                        if row_result["status"] == "imported":
                            rows_imported += 1
                            if row_result.get("recording_fetched"):
                                recordings_fetched += 1
                        elif row_result["status"] == "skipped_dup":
                            rows_skipped_dup += 1
                        else:
                            rows_failed += 1
                            if row_result.get("error"):
                                errors_list.append(f"row {i}: {row_result['error']}")

                        # Batched commit every 500 rows. Without this, a
                        # single big-txn ingest of 163K rows + per-row
                        # SAVEPOINTs blows out PG's shared-memory pool
                        # (max_locks_per_transaction). 500 keeps the active
                        # SAVEPOINT churn bounded between commits; commits
                        # also make partial progress durable on crash.
                        if (rows_seen % 500) == 0:
                            conn.commit()
                    else:
                        # Single-row (legacy) path — SAVEPOINT per row so one
                        # bad row can't abort the whole tx (found 2026-07-22:
                        # a row error cascaded into InFailedSqlTransaction for
                        # every later row AND the finalize UPDATE).
                        try:
                            cur.execute("SAVEPOINT row_sp")
                            norm = _normalize_row(raw)
                            row_sha256 = _sha256_row(norm)
                            ucid = norm.get("ucid", "").strip()
                            recording_url = norm.get("recording_url", "").strip()
                            call_id = norm.get("call_id", "").strip()

                            caller_no = _normalize_caller_no(norm.get("caller_no", ""))
                            call_status = norm.get("status", "").strip() or None
                            talk_time_s = _parse_talk_time_s(norm.get("talk_time", ""))
                            started_at = _parse_call_started_at(norm.get("call_date", ""), norm.get("start_time", ""))
                            agent_name_v = norm.get("agent_name", "").strip() or None
                            agent_email = _AGENT_EMAIL_MAP.get((agent_name_v or "").lower()) if agent_name_v else None

                            # Row-level dedup. status as %s param (not literal)
                            # so psycopg3's type inference doesn't choke on $4.
                            cur.execute(
                                """
                                INSERT INTO cdr.import_row
                                  (file_id, row_num, row_sha256, cdr_call_id, customer_phone,
                                   recording_url, call_status, call_started_at, talk_time_s,
                                   agent_name, agent_email, status)
                                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                                ON CONFLICT (row_sha256) DO NOTHING
                                RETURNING import_row_id
                                """,
                                (
                                    file_id,
                                    i,
                                    row_sha256,
                                    call_id,
                                    caller_no,
                                    recording_url,
                                    call_status,
                                    started_at,
                                    talk_time_s,
                                    agent_name_v,
                                    agent_email,
                                    "imported",
                                ),
                            )
                            if not cur.fetchone():
                                cur.execute("RELEASE SAVEPOINT row_sp")
                                rows_skipped_dup += 1
                                continue

                            rows_imported += 1

                            # Resolve nps.callback_queue by cdr_call_id, recording_url, or phone
                            cur.execute(
                                "SELECT queue_id, status FROM nps.callback_queue "
                                "WHERE cdr_call_id = %s OR (s3_recording_url = %s AND s3_recording_url != '') "
                                "OR (customer_phone = %s AND customer_phone IS NOT NULL AND %s != '') "
                                "ORDER BY scheduled_at DESC NULLS LAST, queue_id DESC "
                                "LIMIT 1",
                                (call_id, recording_url, caller_no, caller_no),
                            )
                            queue_row = cur.fetchone()

                            if queue_row:
                                qid, qstatus = queue_row
                                if qstatus in ("pending", "queued", "dialed", "no_answer"):
                                    cur.execute(
                                        "UPDATE nps.callback_queue SET status = 'recording_received', "
                                        "updated_at = NOW(), s3_recording_url = %s, cdr_call_id = %s "
                                        "WHERE queue_id = %s",
                                        (recording_url, call_id, qid),
                                    )
                                    queue_rows_advanced += 1
                            else:
                                # Create a new queue row (call came in outside of NPS flow)
                                if ucid or call_id:
                                    cur.execute(
                                        """
                                        INSERT INTO nps.callback_queue
                                            (feedback_uuid, cdr_call_id, s3_recording_url, status)
                                        VALUES (%s, %s, %s, 'recording_received')
                                        ON CONFLICT (feedback_uuid) DO NOTHING
                                        RETURNING queue_id
                                        """,
                                        (ucid or call_id, call_id, recording_url),
                                    )
                                    if cur.fetchone():
                                        queue_rows_created += 1

                            # Fetch recording from S3
                            if not no_fetch_recordings and recording_url:
                                if not _validate_s3_url(recording_url):
                                    errors_list.append(f"SSRF blocked row {i}: {recording_url[:80]}")
                                    rows_failed += 1
                                    cur.execute("RELEASE SAVEPOINT row_sp")
                                    continue

                                # Get queue_id for recording FK
                                cur.execute(
                                    "SELECT queue_id FROM nps.callback_queue WHERE cdr_call_id = %s LIMIT 1",
                                    (call_id,),
                                )
                                qid_row = cur.fetchone()
                                qid_for_rec = qid_row[0] if qid_row else None

                                url_hash = hashlib.sha256(recording_url.encode()).hexdigest()
                                cur.execute(
                                    "SELECT recording_id FROM TelephonyProvider.call_recording WHERE s3_url_hash = %s LIMIT 1",
                                    (url_hash,),
                                )
                                if not cur.fetchone():
                                    try:
                                        rec_path, file_hash = _fetch_recording_to_dir(recording_url, recordings_dir)
                                        rec_path.stat()  # raises if download failed — guard before DB insert
                                        cur.execute(
                                            """
                                            INSERT INTO TelephonyProvider.call_recording
                                                (queue_id, file_path, file_hash, recording_url_source,
                                                 s3_url_hash, purge_at)
                                            VALUES (%s, %s, %s, %s, %s, NOW() + INTERVAL '90 days')
                                            ON CONFLICT (file_hash) DO NOTHING
                                            """,
                                            (qid_for_rec, str(rec_path), file_hash, recording_url, url_hash),
                                        )
                                        recordings_fetched += 1
                                    except Exception as e:
                                        errors_list.append(f"S3 fetch row {i}: {type(e).__name__}: {e}")

                            cur.execute("RELEASE SAVEPOINT row_sp")
                        except Exception as e:
                            cur.execute("ROLLBACK TO SAVEPOINT row_sp")
                            rows_failed += 1
                            errors_list.append(f"row {i}: {type(e).__name__}: {e}")

            # Finalize file record
            cur.execute(
                "UPDATE cdr.import_file SET status = 'done', rows_seen = %s, "
                "rows_imported = %s, rows_skipped = %s, rows_failed = %s, "
                "finished_at = NOW() WHERE file_id = %s",
                (rows_seen, rows_imported, rows_skipped_dup, rows_failed, file_id),
            )

    summary = CdrImportSummary(
        file_id=file_id,
        file_sha256=file_sha256,
        rows_seen=rows_seen,
        rows_imported=rows_imported,
        rows_skipped_dup=rows_skipped_dup,
        rows_failed=rows_failed,
        queue_rows_created=queue_rows_created,
        queue_rows_advanced=queue_rows_advanced,
        recordings_fetched=recordings_fetched,
        errors=errors_list,
    )
    log.info(
        "cdr_import_done",
        extra={
            "rows_seen": rows_seen,
            "rows_imported": rows_imported,
            "bulk": bulk,
        },
    )
    # In bulk mode: emit per-row results first (one JSON line), then the aggregate summary last.
    if bulk and bulk_row_results:
        print(_json.dumps({"bulk_rows": bulk_row_results}), flush=True)
    emit_summary(summary)  # MUST be the very last stdout line
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
