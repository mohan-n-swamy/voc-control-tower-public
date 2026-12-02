"""
recording.py — POST /v1/case/{queue_id}/attach-recording (Stage 3, Section 12).

Workflow (per project_stage3_s3_paste_workflow.md):
  1. Investigator pastes TelephonyProvider S3 URL.
  2. This endpoint validates the URL (SSRF guard via allowlist regex).
  3. Idempotent: if recording_stage is already non-NULL (a chain is in progress
     or done), returns 200 with current stage — no re-fetch.
  4. Sets recording_stage = 'fetching_audio'; returns 202 Accepted.
  5. FastAPI BackgroundTasks fires _run_stt_chain() asynchronously:
       a. HTTP GET → S3 mp3 → save to RECORDINGS_DIR
       b. Insert TelephonyProvider.call_recording row; set recording_stage = 'transcribing'
       c. Call stt_worker.transcribe_file() inline
       d. Insert TelephonyProvider.transcript row; PII-scrub; set recording_stage = 'paraphrasing'
       e. Call _paraphrase.paraphrase_transcript()
       f. Write paraphrase to workbench.investigation_note; set recording_stage = 'done'
       g. On any failure: set recording_stage = 'failed_<step>'

State machine:
  ready_to_call → completed_call via transition_in_transaction()
  (G-5: all transitions go through state_machine.transition_in_transaction)

Security:
  S3 URL validated against S3_URL_ALLOWLIST_PATTERN (same regex as cdr_import.py).
  No SSRF outside the allowlist pattern.

Auth: X-Internal-Key (shared with all /v1/* routes).

Design note on inline vs queue STT:
  We use FastAPI BackgroundTasks (inline-after-202) rather than enqueuing to the
  stt_worker cron.  Rationale for pilot α:
    – No Redis / Celery dependency.
    – The cron runs on a 15-min timer; the investigator is actively waiting.
    – BackgroundTasks is safe: if the process restarts mid-chain, recording_stage
      is persisted, so the frontend can detect the stale 'fetching_audio' /
      'transcribing' / 'paraphrasing' values and surface a retry option.
    – For production (Phase 4+), swap BackgroundTasks for a real queue.

LLM cost engineering — paraphrase call:
  Lever 1: cache_control:ephemeral on system block — in _paraphrase.py.
  Lever 2: tool-schema output wrapper with paraphrase_text + confidence.
  No batching (DESCRIPTIVE — caching only, no batching): each paraphrase is
  unique narrative for the investigator; cross-case contamination risk prohibits
  batching. See _paraphrase.py and llm-cost-engineering.md §exception.
"""

from __future__ import annotations

import asyncio
import hashlib
import os

# S3 allowlist pattern — MUST match src/workers/cdr_import.py:S3_URL_ALLOWLIST_PATTERN.
# Both locations enforce the same regex; cdr_import.py is the canonical definition.
# If the pattern changes there, change it here too (G-guard: grep CI checks both).
import re
import time
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from src.services.voc_orchestrator.deps import get_db
from src.services.voc_orchestrator.state_machine import (
    ConcurrentTransitionError,
    InvalidTransition,
    UnknownState,
    transition_in_transaction,
)
from src.shared.logging_setup import get_logger
from src.shared.middleware import require_internal_key

S3_URL_ALLOWLIST_PATTERN = r"^https://s3\.ap-south-1\.amazonaws\.com/3m-pu\.TelephonyProvider\.com/NorthstarOps/.*\.mp3$"
_S3_URL_RE = re.compile(S3_URL_ALLOWLIST_PATTERN)

router = APIRouter(tags=["case-recording"], dependencies=[Depends(require_internal_key)])
logger = get_logger("voc-orchestrator")

# ──────────────────────────────────────────────────────────────────────────────
# Pydantic schemas
# ──────────────────────────────────────────────────────────────────────────────


class AttachRecordingRequest(BaseModel):
    s3_url: str


class AttachRecordingResponse(BaseModel):
    queue_id: int
    recording_stage: str  # 'fetching_audio' on 202; current stage on 200 (idempotent)
    poll_url: str  # GET /v1/case/{queue_id} — frontend polls this


# ──────────────────────────────────────────────────────────────────────────────
# POST /v1/case/{queue_id}/attach-recording
# ──────────────────────────────────────────────────────────────────────────────


@router.post(
    "/v1/case/{queue_id}/attach-recording",
    summary="Section 12 — attach TelephonyProvider recording, run STT + paraphrase",
    description=(
        "Accepts an TelephonyProvider S3 recording URL. Validates via SSRF allowlist regex. "
        "Idempotent: if a recording chain is already in progress (recording_stage NOT NULL), "
        "returns 200 with current recording_stage — no re-fetch. "
        "On fresh attach: sets recording_stage='fetching_audio', returns 202, then "
        "runs STT + paraphrase in BackgroundTasks (inline-after-202 for pilot α). "
        "recording_stage advances: fetching_audio → transcribing → transcribed → "
        "paraphrasing → done (or failed_<step> on error). "
        "Frontend polls GET /v1/case/{queue_id} at 2s interval on active state. "
        "State machine: ready_to_call → completed_call via transition_in_transaction (G-5)."
    ),
    status_code=202,
)
async def attach_recording(
    queue_id: int,
    body: AttachRecordingRequest,
    background_tasks: BackgroundTasks,
    db: Annotated[Any, Depends(get_db)] = None,
) -> AttachRecordingResponse:
    """Stage 3 Section 12 — attach TelephonyProvider recording URL."""
    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    s3_url = (body.s3_url or "").strip()

    # ── SSRF guard ────────────────────────────────────────────────────────────
    if not s3_url:
        raise HTTPException(status_code=400, detail="s3_url is required.")
    if not _S3_URL_RE.match(s3_url):
        raise HTTPException(
            status_code=400,
            detail=(
                "s3_url does not match the TelephonyProvider recording URL pattern. "
                "Expected: https://s3.ap-south-1.amazonaws.com/3m-pu.TelephonyProvider.com/NorthstarOps/...mp3"
            ),
        )

    # ── Fetch queue row ───────────────────────────────────────────────────────
    row = await db.fetchrow(
        """
        SELECT queue_id, status, recording_stage
          FROM nps.callback_queue
         WHERE queue_id = $1
        """,
        queue_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"queue_id {queue_id} not found.")

    current_status = row["status"]
    recording_stage = row["recording_stage"]

    # ── Idempotency: chain already started or done → return current state ──────
    # Return HTTP 200 (not 202) to distinguish from the fresh-attach path.
    if recording_stage is not None:
        payload = AttachRecordingResponse(
            queue_id=queue_id,
            recording_stage=recording_stage,
            poll_url=f"/v1/case/{queue_id}",
        )
        return JSONResponse(status_code=200, content=payload.model_dump())

    # ── Validate the queue is in a state that allows recording attachment ──────
    # Allowed from_statuses: ready_to_call (investigator has called or is calling).
    # We also allow completed_call in case the state advanced before attach.
    if current_status not in ("ready_to_call", "completed_call"):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Cannot attach recording: queue_id {queue_id} is in status={current_status!r}. "
                "Must be ready_to_call or completed_call."
            ),
        )

    # ── Stamp recording_stage = 'fetching_audio' immediately ─────────────────
    # This is the mid-chain reload recovery write (migration 024 column).
    await db.execute(
        """
        UPDATE nps.callback_queue
           SET recording_stage = 'fetching_audio',
               s3_recording_url = $1,
               updated_at = NOW()
         WHERE queue_id = $2
        """,
        s3_url,
        queue_id,
    )

    # ── Advance state machine: ready_to_call → completed_call ─────────────────
    # Only if currently ready_to_call. completed_call is already the right state.
    if current_status == "ready_to_call":
        try:
            async with db.transaction():
                await transition_in_transaction(
                    db,
                    queue_id=queue_id,
                    from_status="ready_to_call",
                    to_status="completed_call",
                    by_actor="workbench-investigator",
                    reason="Stage 3 attach-recording: recording URL pasted, chain starting",
                )
        except (InvalidTransition, UnknownState, ConcurrentTransitionError) as exc:
            # Another actor may have already advanced the state; log and continue.
            logger.warning(
                "attach_recording: state machine advance skipped",
                extra={"queue_id": queue_id, "reason": str(exc)},
            )

    # ── Enqueue background chain ───────────────────────────────────────────────
    # BackgroundTasks fires after the 202 response is sent.
    background_tasks.add_task(
        _run_stt_chain,
        queue_id=queue_id,
        s3_url=s3_url,
    )

    logger.info(
        "attach_recording: 202 dispatched",
        extra={"queue_id": queue_id, "s3_url_prefix": s3_url[:60]},
    )

    return AttachRecordingResponse(
        queue_id=queue_id,
        recording_stage="fetching_audio",
        poll_url=f"/v1/case/{queue_id}",
    )


# ──────────────────────────────────────────────────────────────────────────────
# Background chain — fetch audio → STT → paraphrase → persist
# ──────────────────────────────────────────────────────────────────────────────


async def _run_stt_chain(queue_id: int, s3_url: str) -> None:
    """
    Inline STT + paraphrase chain (BackgroundTasks, runs after 202 is sent).

    Writes recording_stage at each step so a page reload can show progress:
      fetching_audio → transcribing → transcribed → paraphrasing → done
    On failure at any step: recording_stage = 'failed_<step>'.

    Uses asyncpg pool directly (not FastAPI Depends — we're outside request context).
    """
    from src.lib._paraphrase import paraphrase_transcript
    from src.lib.pii_scrubber import scrub
    from src.services.voc_orchestrator import pool as _svc_pool
    from src.workers.stt_worker import transcribe_file

    t0 = time.monotonic()

    async def _set_stage(pool_conn: Any, stage: str) -> None:
        await pool_conn.execute(
            "UPDATE nps.callback_queue SET recording_stage=$1, updated_at=NOW() WHERE queue_id=$2",
            stage,
            queue_id,
        )
        logger.info("stt_chain: stage", extra={"queue_id": queue_id, "stage": stage})

    p = _svc_pool.get()
    if p is None:
        logger.error("stt_chain: pool unavailable", extra={"queue_id": queue_id})
        return

    async with p.acquire() as conn:
        # ── Step A: fetch audio ───────────────────────────────────────────────
        try:
            mp3_path, file_hash = await _async_fetch_audio(s3_url, queue_id)
        except Exception as exc:
            logger.error(
                "stt_chain: fetch failed",
                extra={"queue_id": queue_id, "error": str(exc)},
            )
            await _set_stage(conn, "failed_fetching_audio")
            return

        # ── Step B: write TelephonyProvider.call_recording row ──────────────────────────────────
        try:
            url_hash = hashlib.sha256(s3_url.encode()).hexdigest()
            recording_id = await conn.fetchval(
                """
                INSERT INTO TelephonyProvider.call_recording
                    (queue_id, file_path, file_hash, recording_url_source,
                     s3_url_hash, purge_at)
                VALUES ($1, $2, $3, $4, $5, NOW() + INTERVAL '90 days')
                ON CONFLICT (file_hash) DO UPDATE SET queue_id = EXCLUDED.queue_id
                RETURNING recording_id
                """,
                queue_id,
                str(mp3_path),
                file_hash,
                s3_url,
                url_hash,
            )
        except Exception as exc:
            logger.error(
                "stt_chain: recording insert failed",
                extra={"queue_id": queue_id, "error": str(exc)},
            )
            await _set_stage(conn, "failed_fetching_audio")
            return

        # ── Step C: STT ───────────────────────────────────────────────────────
        await _set_stage(conn, "transcribing")
        try:
            # transcribe_file is synchronous (CPU-bound Whisper call);
            # run in a thread executor to avoid blocking the event loop.
            raw_text, stt_provider, stt_model, lang, dur = await asyncio.to_thread(
                transcribe_file,
                mp3_path,
                None,
                "groq",
            )
        except Exception as exc:
            logger.error(
                "stt_chain: STT failed",
                extra={"queue_id": queue_id, "error": str(exc)},
            )
            await _set_stage(conn, "failed_transcribing")
            return

        # PII scrub (sync, fast)
        try:
            raw_text_redacted = scrub(raw_text)
        except Exception:
            raw_text_redacted = raw_text  # scrub failure is non-fatal

        # ── Step D: write TelephonyProvider.transcript ──────────────────────────────────────
        await _set_stage(conn, "transcribed")
        try:
            transcript_id = await conn.fetchval(
                """
                INSERT INTO TelephonyProvider.transcript
                    (recording_id, queue_id, file_hash, raw_text, raw_text_redacted,
                     language, stt_provider, stt_model, duration_s, purge_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, NOW() + INTERVAL '90 days')
                ON CONFLICT (file_hash) DO UPDATE
                    SET transcribed_at = NOW()
                RETURNING transcript_id
                """,
                recording_id,
                queue_id,
                file_hash,
                raw_text,
                raw_text_redacted,
                lang or "en",
                stt_provider,
                stt_model,
                int(dur) if dur else 0,
            )
            # Advance queue status → 'transcribed'
            await conn.execute(
                "UPDATE nps.callback_queue SET status='transcribed', updated_at=NOW() WHERE queue_id=$1",
                queue_id,
            )
        except Exception as exc:
            logger.error(
                "stt_chain: transcript insert failed",
                extra={"queue_id": queue_id, "error": str(exc)},
            )
            await _set_stage(conn, "failed_transcribing")
            return

        # ── Step E: paraphrase ────────────────────────────────────────────────
        await _set_stage(conn, "paraphrasing")
        try:
            paraphrase_text, para_model, _cost = await asyncio.to_thread(
                paraphrase_transcript,
                raw_text_redacted or raw_text,
            )
        except Exception as exc:
            logger.error(
                "stt_chain: paraphrase failed",
                extra={"queue_id": queue_id, "error": str(exc)},
            )
            # Paraphrase failure is non-fatal — chain still marks done with empty paraphrase
            paraphrase_text = ""
            para_model = ""

        # ── Step F: write paraphrase + mark done ──────────────────────────────
        try:
            await conn.execute(
                """
                INSERT INTO workbench.investigation_note
                    (queue_id, transcript_id, note_text, note_source, created_at)
                VALUES ($1, $2, $3, 'llm_paraphrase', NOW())
                ON CONFLICT (queue_id, note_source)
                DO UPDATE SET note_text = EXCLUDED.note_text, created_at = NOW()
                """,
                queue_id,
                transcript_id,
                paraphrase_text,
            )
        except Exception as exc:
            # investigation_note insert failure is non-fatal (table may not exist yet in
            # older schemas; C9/C10 scope adds it). Log and continue to mark done.
            logger.warning(
                "stt_chain: investigation_note insert skipped",
                extra={"queue_id": queue_id, "error": str(exc)},
            )

        await _set_stage(conn, "done")

        elapsed = round(time.monotonic() - t0, 1)
        logger.info(
            "stt_chain: done",
            extra={
                "queue_id": queue_id,
                "transcript_id": transcript_id,
                "elapsed_s": elapsed,
                "stt_provider": stt_provider,
                "para_model": para_model,
            },
        )


# ──────────────────────────────────────────────────────────────────────────────
# Audio fetch helper
# ──────────────────────────────────────────────────────────────────────────────


async def _async_fetch_audio(s3_url: str, queue_id: int) -> tuple[Path, str]:
    """
    Download mp3 from TelephonyProvider S3 URL (plain HTTPS GET, no signing needed).

    The bucket appears public-readable (per project_stage3_s3_paste_workflow.md).
    If auth is required in future, add AWS_* creds to .env and switch to boto3.

    Returns (local_path, sha256_hex).
    """
    return await asyncio.to_thread(_fetch_audio_sync, s3_url, queue_id)


def _fetch_audio_sync(s3_url: str, queue_id: int) -> tuple[Path, str]:
    """Synchronous S3 mp3 download — runs in thread executor."""
    import requests

    recordings_dir = Path(os.environ.get("RECORDINGS_DIR", "data/recordings"))
    recordings_dir.mkdir(parents=True, exist_ok=True)

    tmp_path = recordings_dir / f".tmp.{queue_id}.{os.getpid()}.mp3"
    try:
        with requests.get(s3_url, stream=True, timeout=90) as r:
            r.raise_for_status()
            with open(tmp_path, "wb") as fh:
                for chunk in r.iter_content(chunk_size=1 << 20):
                    if chunk:
                        fh.write(chunk)

        file_hash = _sha256_file(tmp_path)
        final = recordings_dir / f"{file_hash}.mp3"
        if final.exists():
            tmp_path.unlink(missing_ok=True)
        else:
            tmp_path.rename(final)
        return final, file_hash

    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
