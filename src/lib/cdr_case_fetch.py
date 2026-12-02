"""On-demand per-case CDR fetch chain (mig 173, locked design 2026-07-23).

Fully ON-DEMAND transcription — no bulk/batch STT anywhere. One chain, two
triggers:

  1. voc_complaints_api POST /v1/voc/case/{id}/fetch-calls (agent presses
     "Fetch calls" on the case page; async 202 + BackgroundTasks).
  2. src/workers/cdr_case_watch.py (5-min timer) auto-fires after a workbench
     click-to-call so the fresh recording lands without a manual click.

Chain stages (job.stage advances through these):
  resolving → scanning (per TelephonyProvider day, 31s API pacing) → importing
  (subprocess cdr_import — dedup on row_sha256 + nps.callback_queue
  advancement preserved) → transcribing (single-row STT path from
  cdr_stt_llm_backfill) → summarizing (single-row LLM path) → case_summary
  (re-fire voc_summary_bridge per-case synthesize+PATCH so the case page
  reflects the new calls) → done.

Matching is by phone (E.164-normalised, last-10-digit key) and/or the UUI
request_id — NEVER by the dial audit's UCID, which is PII-scrubbed.

Job state lives in voc_complaints.fetch_call_job; both callers write it
through update_job(). All DB work connects as voc_orchestrator (the
complaints-api service role; the cdr_stt_llm_backfill systemd unit proves it
holds INSERT on cdr.call_transcript / cdr.call_summary_llm).
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from src.lib.ozonetel_client import TelephonyProviderError, fetch_cdr_day
from src.lib.phone_e164 import normalize_to_e164
from src.workers.cdr_api_pull import _api_row_to_dest, _write_csv

logger = logging.getLogger("cdr_case_fetch")

_IST = ZoneInfo("Asia/Kolkata")

# A 'running' job older than this is stale (service restarted mid-chain) and
# must not block a new fetch (409 guard) or the watcher.
STALE_RUNNING_MINUTES = 30

# TelephonyProvider CDR API serves only the last 15 days (verified 2026-07-13).
MAX_DAYS = 15

# stages — the UI maps these to human labels.
STAGE_QUEUED = "queued"
STAGE_RESOLVING = "resolving"
STAGE_SCANNING = "scanning"
STAGE_IMPORTING = "importing"
STAGE_TRANSCRIBING = "transcribing"
STAGE_SUMMARIZING = "summarizing"
STAGE_CASE_SUMMARY = "case_summary"
STAGE_DONE = "done"

_EMPTY_COUNTS: dict[str, int] = {
    "days_scanned": 0,
    "rows_matched": 0,
    "rows_imported": 0,
    "transcribed": 0,
    "summarized": 0,
    "failed": 0,
    "case_summary_refired": 0,
}


class FetchChainError(RuntimeError):
    """Terminal chain failure — job is marked failed with this message."""


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _connect():
    """Sync psycopg conn as voc_orchestrator (service + watcher share the role).

    Prefer DATABASE_URL when set: inside the complaints-api / watcher containers
    it points at voc-ct-db:5432, while the role-password compose path would
    build 127.0.0.1:5434 from the host-style .env — unreachable in-container
    (found live 2026-07-23: every fetch-calls job died at connect, stuck
    'running/queued' forever).
    """
    import os

    from src.lib.sync_db import get_sync_conn

    dsn = os.environ.get("DATABASE_URL", "").strip()
    if dsn:
        return get_sync_conn("voc_orchestrator", dsn_override=dsn)
    return get_sync_conn("voc_orchestrator")


def update_job(
    conn,
    job_id: int,
    *,
    stage: Optional[str] = None,
    counts: Optional[dict[str, Any]] = None,
    status: Optional[str] = None,
    error: Optional[str] = None,
) -> None:
    """Advance the job row. Caller commits (per-step durability)."""
    sets: list[str] = ["updated_at = NOW()"]
    params: list[Any] = []
    if stage is not None:
        sets.append("stage = %s")
        params.append(stage)
    if counts is not None:
        import json

        sets.append("counts = %s::jsonb")
        params.append(json.dumps(counts, default=str))
    if status is not None:
        sets.append("status = %s")
        params.append(status)
        if status in ("done", "failed"):
            sets.append("finished_at = NOW()")
    if error is not None:
        sets.append("error = %s")
        params.append(error[:500])
    params.append(job_id)
    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE voc_complaints.fetch_call_job SET {', '.join(sets)} WHERE job_id = %s",
            params,
        )
    conn.commit()


# ---------------------------------------------------------------------------
# Case resolution + row matching
# ---------------------------------------------------------------------------


def resolve_case_contact(cur, voc_case_id: int) -> dict[str, Any]:
    """Resolve case → (request_id, customer phone E.164, last_human_edit_at).

    Phone lookup mirrors routes_mutations.case_click_to_call (nps.callback_queue
    by request_id, newest first), with a customer_360 fallback for cases whose
    request_id has no callback-queue row.
    """
    cur.execute(
        "SELECT voc_case_id, request_id, customer_id, last_human_edit_at "
        "FROM voc_complaints.case WHERE voc_case_id = %s",
        (voc_case_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise FetchChainError(f"voc_case_id {voc_case_id} not found")
    _, request_id, customer_id, last_human_edit_at = row

    phone: Optional[str] = None
    if request_id:
        cur.execute(
            """
            SELECT customer_phone
              FROM nps.callback_queue
             WHERE request_id = %s
               AND customer_phone IS NOT NULL
          ORDER BY inserted_at DESC, queue_id DESC
             LIMIT 1
            """,
            (request_id,),
        )
        r = cur.fetchone()
        if r and r[0]:
            phone = str(r[0])
    if phone is None and customer_id is not None:
        cur.execute(
            "SELECT customer_mobile_e164 FROM customer_360.customer WHERE customer_id = %s",
            (customer_id,),
        )
        r = cur.fetchone()
        if r and r[0]:
            phone = str(r[0])

    return {
        "voc_case_id": voc_case_id,
        "request_id": request_id,
        "customer_id": customer_id,
        "phone": phone,
        "last_human_edit_at": last_human_edit_at,
    }


def _phone_key(raw: Any) -> Optional[str]:
    """Last-10-digit match key — tolerant of +91/91/0091/raw-10-digit shapes."""
    e164 = normalize_to_e164(str(raw)) if raw else None
    return e164[-10:] if e164 else None


def _row_matches(row: dict[str, Any], phone_key: Optional[str], request_id: Optional[str]) -> bool:
    """Phone (CallerID / E164) OR UUI-carried request_id. Never UCID."""
    if phone_key:
        for field in ("E164", "CallerID"):
            if _phone_key(row.get(field)) == phone_key:
                return True
    if request_id and str(row.get("UUI") or "").strip() == str(request_id):
        return True
    return False


def _import_row_ids_by_ucid(cur, ucids: list[str]) -> dict[str, int]:
    if not ucids:
        return {}
    cur.execute(
        "SELECT cdr_call_id, import_row_id FROM cdr.import_row WHERE cdr_call_id = ANY(%s::text[])",
        (ucids,),
    )
    return {str(r[0]): int(r[1]) for r in cur.fetchall()}


# ---------------------------------------------------------------------------
# Import step — subprocess cdr_import (dedup + queue advancement preserved)
# ---------------------------------------------------------------------------


def _run_cdr_import(csv_path: str, log: logging.Logger) -> int:
    """Invoke cdr_import in a subprocess (same pattern as cdr_api_pull._run_import).

    cdr_import connects as the voc_cdr_import role (mig 171 grants); calling it
    in-process would force the service role into tables it doesn't own. The
    subprocess keeps the locked single-writer canon.
    """
    proc = subprocess.run(
        [sys.executable, "-m", "src.workers.cdr_import", "--csv", csv_path],
        capture_output=True,
        text=True,
        timeout=1800,
        check=False,
    )
    if proc.stdout:
        log.info("cdr_import_stdout", extra={"tail": proc.stdout[-1000:]})
    if proc.returncode != 0 and proc.stderr:
        log.warning("cdr_import_stderr", extra={"tail": proc.stderr[-1000:]})
    return proc.returncode


# ---------------------------------------------------------------------------
# STT + LLM steps — single-row paths from cdr_stt_llm_backfill
# ---------------------------------------------------------------------------


def _stt_llm_for_new_rows(
    conn,
    import_row_ids: list[int],
    counts: dict[str, int],
    log: logging.Logger,
) -> None:
    """Transcribe + summarize each newly imported answered row (single-row path).

    Reuses cdr_stt_llm_backfill's per-row functions verbatim — same idempotency
    guards (ON CONFLICT, cdr_call_id dedup, stt dead-letter) as the manual
    backfill. Per-row commits so progress survives a mid-chain crash.
    """
    from src.workers.cdr_stt_llm_backfill import (
        _fetch_rows_needing_llm,
        _fetch_rows_needing_stt,
        _run_llm_for_row,
        _run_stt_for_row,
    )

    tmp_dir = Path(tempfile.mkdtemp(prefix="cdr_case_fetch_"))
    client: Any = None
    try:
        for import_row_id in import_row_ids:
            # ── STT ──────────────────────────────────────────────────────
            try:
                with conn.cursor() as cur:
                    rows = _fetch_rows_needing_stt(cur, 1, import_row_id)
                    tid = _run_stt_for_row(cur, rows[0], tmp_dir, log, False) if rows else 0
                conn.commit()
            except Exception as exc:  # noqa: BLE001 — one bad row must not kill the chain
                conn.rollback()
                log.warning("fetch_chain_stt_error", extra={"import_row_id": import_row_id, "error": str(exc)[:200]})
                counts["failed"] += 1
                continue
            if tid is None:
                counts["failed"] += 1
                continue
            if tid not in (0, -1):
                counts["transcribed"] += 1

            # ── LLM summary ──────────────────────────────────────────────
            try:
                with conn.cursor() as cur:
                    llm_rows = _fetch_rows_needing_llm(cur, 1, import_row_id)
                conn.commit()
                if not llm_rows:
                    continue
                if client is None:
                    import anthropic

                    client = anthropic.Anthropic()
                with conn.cursor() as cur:
                    sid, _cost = _run_llm_for_row(cur, client, llm_rows[0], log, False)
                conn.commit()
            except Exception as exc:  # noqa: BLE001
                conn.rollback()
                log.warning("fetch_chain_llm_error", extra={"import_row_id": import_row_id, "error": str(exc)[:200]})
                counts["failed"] += 1
                continue
            if sid and sid > 0:
                counts["summarized"] += 1
    finally:
        import shutil

        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Case-summary re-fire
# ---------------------------------------------------------------------------


def _refire_case_summary(voc_case_id: int, case: dict[str, Any], counts: dict[str, int], log: logging.Logger) -> None:
    """Re-run the M16 case summary so the case page reflects the new calls.

    Entry point: voc_summary_bridge._synthesize_and_patch_one — gather M16
    inputs → Sonnet synthesize → PATCH voc_complaints.case via
    voc-complaints-api (audit trail preserved). Skipped when a human has
    sticky-edited the summary (last_human_edit_at IS NOT NULL — the bridge's
    own invariant). Best-effort: a re-fire failure never fails the job.
    """
    if case.get("last_human_edit_at") is not None:
        log.info("fetch_chain_summary_skip_sticky_edit", extra={"voc_case_id": voc_case_id})
        return
    try:
        import anthropic

        from src.workers.voc_summary_bridge import _get_pg_conn, _synthesize_and_patch_one

        agg_conn = _get_pg_conn()
        try:
            ok, _cost, _model, reason = _synthesize_and_patch_one(
                voc_case_id=voc_case_id,
                source="fetch_calls",
                pg_conn=agg_conn,
                anthropic_client=anthropic.Anthropic(),
                log=log,
            )
        finally:
            agg_conn.close()
        if ok:
            counts["case_summary_refired"] += 1
        else:
            log.warning(
                "fetch_chain_summary_refire_failed",
                extra={"voc_case_id": voc_case_id, "reason": reason},
            )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "fetch_chain_summary_refire_error",
            extra={"voc_case_id": voc_case_id, "error": str(exc)[:200]},
        )


# ---------------------------------------------------------------------------
# Completion marker (watcher de-dup)
# ---------------------------------------------------------------------------


def _emit_auto_marker(conn, voc_case_id: int, actor: str, notes: str) -> None:
    """case_action 'fetch_calls_auto' — the watcher's completion marker.

    Plain SQL mirror of audit.emit_action (src.lib must not import the service
    layer). 'fetch_calls_auto' added to the CHECK constraint + audit allowlist
    in mig 173.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO voc_complaints.case_action
                (voc_case_id, action_type, actor, actor_role, notes)
            VALUES (%s, 'fetch_calls_auto', %s, 'system', %s)
            """,
            (voc_case_id, actor, notes[:500]),
        )
    conn.commit()


# ---------------------------------------------------------------------------
# Main chain
# ---------------------------------------------------------------------------


def run_fetch_chain(
    *,
    job_id: int,
    voc_case_id: int,
    days: int,
    actor: str,
    trigger_source: str,
    log: Optional[logging.Logger] = None,
) -> dict[str, int]:
    """Run the full fetch-calls chain for one case. Returns the counts dict.

    Owns its DB connection (runs outside any request context — FastAPI
    BackgroundTasks threadpool or the watcher worker). Never raises: terminal
    failures mark the job failed and return the counts accumulated so far.
    """
    log = log or logger
    days = max(1, min(int(days), MAX_DAYS))
    counts: dict[str, int] = dict(_EMPTY_COUNTS)
    try:
        conn = _connect()
    except Exception as exc:  # noqa: BLE001 — DB down; can't even mark the job
        log.warning(
            "fetch_chain_connect_failed",
            extra={"voc_case_id": voc_case_id, "job_id": job_id, "error": str(exc)[:300]},
        )
        return counts
    try:
        # ── resolving ─────────────────────────────────────────────────────
        update_job(conn, job_id, stage=STAGE_RESOLVING)
        with conn.cursor() as cur:
            case = resolve_case_contact(cur, voc_case_id)
        conn.commit()
        phone_key = _phone_key(case.get("phone"))
        request_id = case.get("request_id")
        if not phone_key and not request_id:
            raise FetchChainError("case has no phone or request_id to match CDR rows against")

        # ── scanning (31s TelephonyProvider pacing per day — why this is async) ────
        update_job(conn, job_id, stage=STAGE_SCANNING, counts=counts)
        today = datetime.now(_IST).date()
        matched: dict[str, dict[str, Any]] = {}
        for offset in range(days):
            day = today - timedelta(days=offset)
            try:
                rows = fetch_cdr_day(day)
            except TelephonyProviderError as exc:
                raise FetchChainError(f"TelephonyProvider fetch failed for {day}: {str(exc)[:200]}") from exc
            counts["days_scanned"] += 1
            for row in rows:
                if not isinstance(row, dict) or not _row_matches(row, phone_key, request_id):
                    continue
                key = str(row.get("UCID") or row.get("CallID") or "")
                if key and key not in matched:
                    matched[key] = row
            counts["rows_matched"] = len(matched)
            update_job(conn, job_id, counts=counts)

        # ── importing ─────────────────────────────────────────────────────
        new_import_row_ids: list[int] = []
        if matched:
            update_job(conn, job_id, stage=STAGE_IMPORTING)
            ucids = list(matched.keys())
            with conn.cursor() as cur:
                before = _import_row_ids_by_ucid(cur, ucids)
            conn.commit()

            dest_rows = [_api_row_to_dest(row) for row in matched.values()]
            tmp = tempfile.NamedTemporaryFile(  # noqa: SIM115 — deleted in finally
                mode="w", suffix=f"-fetch-calls-{voc_case_id}.csv", delete=False
            )
            tmp.close()
            try:
                _write_csv(dest_rows, tmp.name)
                rc = _run_cdr_import(tmp.name, log)
                if rc != 0:
                    log.warning("fetch_chain_import_rc", extra={"voc_case_id": voc_case_id, "rc": rc})
            finally:
                try:
                    os.unlink(tmp.name)
                except OSError:
                    pass

            with conn.cursor() as cur:
                after = _import_row_ids_by_ucid(cur, ucids)
            conn.commit()
            new_import_row_ids = [rid for ucid, rid in after.items() if ucid not in before]
            counts["rows_imported"] = len(new_import_row_ids)
            update_job(conn, job_id, counts=counts)

        # ── transcribing + summarizing ───────────────────────────────────
        # All matched answered rows lacking either artifact — NOT only newly
        # imported ones.  A prior API pull can import the recording before the
        # watch chain runs; it may still need STT or only its LLM summary.
        if matched:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT cr.import_row_id FROM cdr.import_row cr
                     LEFT JOIN cdr.call_transcript ct ON ct.import_row_id = cr.import_row_id
                     LEFT JOIN cdr.call_summary_llm cs ON cs.import_row_id = cr.import_row_id
                     WHERE cr.import_row_id = ANY(%s)
                       AND cr.call_status = 'Answered'
                       AND (cr.talk_time_s IS NULL OR cr.talk_time_s > 0)
                       AND cr.recording_url IS NOT NULL
                       AND (ct.transcript_id IS NULL OR cs.summary_id IS NULL)
                    """,
                    (list(after.values()),),
                )
                transcribable = [int(r[0]) for r in cur.fetchall()]
            conn.commit()
            if transcribable:
                update_job(conn, job_id, stage=STAGE_TRANSCRIBING)
                _stt_llm_for_new_rows(conn, transcribable, counts, log)
                update_job(conn, job_id, stage=STAGE_SUMMARIZING, counts=counts)

        # ── case-summary re-fire ──────────────────────────────────────────
        if counts["transcribed"] > 0 or counts["summarized"] > 0:
            update_job(conn, job_id, stage=STAGE_CASE_SUMMARY, counts=counts)
            _refire_case_summary(voc_case_id, case, counts, log)

        if trigger_source == "auto_watch":
            _emit_auto_marker(
                conn,
                voc_case_id,
                actor,
                f"auto fetch-calls done: {counts['rows_matched']} matched, "
                f"{counts['rows_imported']} imported, {counts['transcribed']} transcribed",
            )

        update_job(conn, job_id, stage=STAGE_DONE, counts=counts, status="done")
        log.info("fetch_chain_done", extra={"voc_case_id": voc_case_id, "job_id": job_id, **counts})
        return counts
    except Exception as exc:  # noqa: BLE001 — terminal: mark failed, never raise
        conn.rollback()
        log.warning("fetch_chain_failed", extra={"voc_case_id": voc_case_id, "job_id": job_id, "error": str(exc)[:300]})
        try:
            if trigger_source == "auto_watch":
                _emit_auto_marker(conn, voc_case_id, actor, f"auto fetch-calls failed: {str(exc)[:200]}")
            update_job(conn, job_id, counts=counts, status="failed", error=str(exc))
        except Exception:  # noqa: BLE001
            log.exception("fetch_chain_failure_mark_failed", extra={"job_id": job_id})
        return counts
    finally:
        conn.close()
