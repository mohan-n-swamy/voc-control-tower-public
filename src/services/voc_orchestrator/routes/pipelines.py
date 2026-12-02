"""
voc-orchestrator pipeline trigger routes — per LLD §2.3.

Routes:
  POST /v1/pipelines/nps_callback/run
  POST /v1/pipelines/nps_callback/replay
  GET  /v1/pipelines/nps_callback/state
  POST /v1/pipelines/sync/specialist-master/run
  POST /v1/pipelines/sync/voc/run
  POST /v1/pipelines/patterns/scan
  POST /v1/pipelines/sla/scan
  GET  /v1/pipelines/state

Phase 1: real subprocess dispatch via asyncio.create_subprocess_exec.
Workers run as: python -m src.workers.<name> [--dry-run] [--days N]
Exit code 0 = ok, 1 = partial, 2+ = error.

Security note: asyncio.create_subprocess_exec is used (NOT shell=True).
All command args are derived from hardcoded module paths + validated integer/datetime
fields from Pydantic models — no shell injection vector.
"""

import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from src.services.voc_orchestrator.case_summary_trigger import maybe_trigger_synthesis
from src.services.voc_orchestrator.config import settings
from src.services.voc_orchestrator.deps import get_db
from src.services.voc_orchestrator.schemas import (
    CdrImportRunRequest,
    PipelineRunRequest,
    PipelineRunResponse,
    PipelineRunSummary,
    PipelineStateResponse,
    QueueState,
    SheetSyncRunRequest,
    WorkerQueueRunRequest,
)
from src.services.voc_orchestrator.state_machine import (
    transition_in_transaction,
)
from src.shared.logging_setup import get_logger
from src.shared.middleware import request_id_var, require_internal_key

router = APIRouter(
    prefix="/v1/pipelines",
    tags=["pipelines"],
    dependencies=[Depends(require_internal_key)],
)
logger = get_logger("voc-orchestrator")

# --------------------------------------------------------------------------- #
# Worker module paths — ALL hardcoded (no user-controlled strings in cmd)       #
# --------------------------------------------------------------------------- #

_WORKER_MODULES: dict[str, str] = {
    "nps_callback": "src.workers.nps_callback",
    "specialist_sync": "src.workers.specialist_sync",
    "voc_sync": "src.workers.voc_sync",
    "pattern_detect": "src.workers.pattern_detect",
    "sla_scan": "src.workers.sla_scan",
    "cdr_import": "src.workers.cdr_import",
    "stt_worker": "src.workers.stt_worker",
    "llm_extract_worker": "src.workers.llm_extract_worker",
    "voc_sheet_sync": "src.workers.voc_sheet_sync",
}

# --------------------------------------------------------------------------- #
# Auto-advance mapping — Thing 1                                                #
# Maps pipeline name → (from_state, success_state, partial_state, error_state) #
# Derived from ALLOWED_TRANSITIONS per LLD §2.2.                                #
#                                                                               #
# State graph facts used:                                                        #
#   cdr_import:        completed_call → recording_received                       #
#   stt_worker:        recording_received → transcribed                          #
#   llm_extract_worker: transcribed → extracted                                 #
#   voc_sheet_sync:    extracted → case_intake_done                             #
#                                                                               #
# partial_state = None means rc=1 stays in from_state (no partial transition).  #
# error_state = "failed" for all workers (valid terminal from all active states).#
# --------------------------------------------------------------------------- #

_WORKER_AUTO_ADVANCE: dict[str, dict[str, str | None]] = {
    # cdr_import: fetches call recording; on success queue enters recording_received
    "cdr_import": {
        "from_state": "completed_call",
        "success_state": "recording_received",
        "partial_state": None,  # rc=1 stays in completed_call; human review needed
        "error_state": "failed",
    },
    # stt_worker: transcribes recording; on success queue enters transcribed
    "stt_worker": {
        "from_state": "recording_received",
        "success_state": "transcribed",
        "partial_state": None,
        "error_state": "failed",
    },
    # llm_extract_worker: LLM form-fill; on success queue enters extracted
    "llm_extract_worker": {
        "from_state": "transcribed",
        "success_state": "extracted",
        "partial_state": None,
        "error_state": "failed",
    },
    # voc_sheet_sync: writes extraction to VOC sheet; on success queue enters case_intake_done
    "voc_sheet_sync": {
        "from_state": "extracted",
        "success_state": "case_intake_done",
        "partial_state": None,
        "error_state": "failed",
    },
}

# Exit codes that are considered transient (retry-eligible) — Thing 2
# 124 = timeout (GNU timeout SIGTERM), 137 = OOM-kill (SIGKILL = 128+9)
_TRANSIENT_EXIT_CODES: frozenset[int] = frozenset({124, 137})

# JSON error-message substrings that indicate transient network/IO errors
_TRANSIENT_ERROR_PATTERNS: tuple[str, ...] = (
    "ConnectionError",
    "ReadTimeout",
    "ConnectTimeout",
    "TimeoutError",
)

# Non-transient exit codes — no retry, immediate error
# rc=2 = schema-validation error, rc=3 = logic error (worker-defined convention)
_NON_TRANSIENT_EXIT_CODES: frozenset[int] = frozenset({2, 3})


# --------------------------------------------------------------------------- #
# Subprocess dispatch helper                                                    #
# --------------------------------------------------------------------------- #


def _is_transient_error(exit_code: int, errors: list[str]) -> bool:
    """
    Return True if the failure is transient (retry-eligible).

    Transient = exit code in {124, 137} (timeout / OOM-kill) OR the errors
    list contains a recognised transient network/IO pattern.

    Non-transient exit codes (rc=2 schema-validation, rc=3 logic error)
    are NEVER retried regardless of error text.
    """
    if exit_code in _NON_TRANSIENT_EXIT_CODES:
        return False
    if exit_code in _TRANSIENT_EXIT_CODES:
        return True
    # rc=1 with a transient error pattern → also transient
    error_blob = " ".join(errors)
    return any(pat in error_blob for pat in _TRANSIENT_ERROR_PATTERNS)


def _parse_summary(stdout_text: str) -> tuple[int, list[str]]:
    """
    Parse the JSON summary from the last stdout line.

    Workers emit: {"rows_processed": N, "errors": [...]}
    Returns (rows_processed, errors). Falls back to (0, []) on parse failure.
    """
    for line in reversed(stdout_text.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                summary = json.loads(line)
                return (
                    int(summary.get("rows_processed", 0)),
                    list(summary.get("errors", [])),
                )
            except (json.JSONDecodeError, ValueError):
                pass
            break
    return 0, []


async def _run_subprocess_once(
    cmd: list[str],
    timeout_s: float,
    pipeline: str,
    run_id: int | None,
) -> tuple[int, str]:
    """
    Launch subprocess, wait for completion, return (exit_code, stdout_text).

    Raises HTTPException 504 on timeout, 503 on launch failure.
    Kills the process on timeout before raising.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_bytes, _stderr_bytes = await asyncio.wait_for(
                proc.communicate(),
                timeout=timeout_s,
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            raise HTTPException(
                status_code=504,
                detail={
                    "detail": (f"Worker {pipeline} timed out after {timeout_s}s"),
                    "run_id": run_id,
                },
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Worker subprocess launch failed: {exc}",
        ) from exc

    stdout_text = stdout_bytes.decode("utf-8", errors="replace") if stdout_bytes else ""
    return proc.returncode, stdout_text


async def _auto_advance_queue(
    pipeline: str,
    exit_code: int,
    db: Any,
    rid: str,
) -> None:
    """
    Thing 1: after subprocess completes, auto-advance nps.callback_queue rows.

    Only fires for pipelines listed in _WORKER_AUTO_ADVANCE and only when DB
    is available.  Failures here are non-fatal (logged as warnings) — the
    subprocess result is already committed regardless.

    Success path (rc=0): advance from_state → success_state for all matching rows.
    Error path (rc≥2, no retry left): advance from_state → error_state.
    Partial (rc=1) with no partial_state configured: no-op (human review needed).

    Note: this performs best-effort bulk transitions. Per-row ConcurrentTransitionError
    is logged + skipped (another actor may have already advanced the row).
    """
    advance_cfg = _WORKER_AUTO_ADVANCE.get(pipeline)
    if advance_cfg is None or db is None:
        return

    from_state: str = advance_cfg["from_state"]  # type: ignore[assignment]
    success_state: str = advance_cfg["success_state"]  # type: ignore[assignment]
    partial_state: str | None = advance_cfg["partial_state"]
    error_state: str = advance_cfg["error_state"]  # type: ignore[assignment]

    # Determine target state
    if exit_code == 0:
        to_state = success_state
    elif exit_code == 1:
        if partial_state is None:
            logger.info(
                "auto-advance: rc=1 with no partial_state configured — skipping",
                extra={"request_id": rid, "pipeline": pipeline},
            )
            return
        to_state = partial_state
    else:
        to_state = error_state

    # Fetch all queue_ids in from_state
    try:
        rows = await db.fetch(
            "SELECT queue_id FROM nps.callback_queue WHERE status = $1",
            from_state,
        )
    except Exception as exc:
        logger.warning(
            "auto-advance: failed to fetch queue rows",
            extra={"request_id": rid, "pipeline": pipeline, "error": str(exc)},
        )
        return

    advanced = 0
    skipped = 0
    for row in rows:
        qid = row["queue_id"]
        try:
            async with db.transaction():
                await transition_in_transaction(
                    db,
                    queue_id=qid,
                    from_status=from_state,
                    to_status=to_state,
                    by_actor=f"orchestrator:{pipeline}",
                    reason=f"auto-advance after worker exit_code={exit_code}",
                )
            advanced += 1
            # Mirror the per-row transition route's behavior: fire the hybrid
            # eager/lazy case-summary trigger when a row reaches `extracted`.
            # Without this, llm_extract_worker bulk advances never call the
            # synthesizer — only manual UI transitions did. (Closes resume-state
            # 2026-05-11 TODO #4: "verify llm_extract_worker actually fires
            # from orchestrator's case_summary_trigger.py on extracted transition")
            if to_state == "extracted":
                try:
                    await maybe_trigger_synthesis(db, qid, request_id=rid)
                except Exception as trig_exc:  # noqa: BLE001 — trigger errors NEVER fail advance
                    logger.warning(
                        "auto-advance: case_summary_trigger error (non-fatal)",
                        extra={
                            "request_id": rid,
                            "pipeline": pipeline,
                            "queue_id": qid,
                            "error": str(trig_exc)[:300],
                        },
                    )
        except Exception as exc:
            # ConcurrentTransitionError or any other — skip this row, continue
            logger.warning(
                "auto-advance: transition skipped",
                extra={
                    "request_id": rid,
                    "pipeline": pipeline,
                    "queue_id": qid,
                    "error": str(exc),
                },
            )
            skipped += 1

    logger.info(
        "auto-advance complete",
        extra={
            "request_id": rid,
            "pipeline": pipeline,
            "from_state": from_state,
            "to_state": to_state,
            "advanced": advanced,
            "skipped": skipped,
        },
    )


async def _dispatch_worker(
    pipeline: str,
    module: str,
    body: PipelineRunRequest,
    db: Any,
    rid: str,
    *,
    custom_args: list[str] | None = None,
) -> PipelineRunResponse:
    """
    Dispatch a worker subprocess synchronously (within the request).

    Thing 2: wraps subprocess in a retry loop with exponential backoff.
    Transient failures (rc 124/137 or ConnectionError/ReadTimeout patterns)
    are retried up to settings.worker_max_retries times with 1s/2s/4s backoff.
    Non-transient (rc 2/3 schema/logic errors) go straight to error — no retry.

    Thing 1: on subprocess completion, calls _auto_advance_queue to bulk-advance
    nps.callback_queue rows from the worker's from_state to its success/error state.
    Manual /v1/queue/{id}/transition endpoint is preserved and unaffected.

    Uses asyncio.create_subprocess_exec — no shell=True, args are not
    user-controlled strings (module path is from _WORKER_MODULES dict;
    numeric/datetime values are Pydantic-validated before reaching here).

    Returns PipelineRunResponse with exit-code-derived status string.
    Raises:
        HTTPException 504 on timeout (after all retries exhausted)
        HTTPException 503 on subprocess launch failure
    """
    started_at = datetime.now(tz=timezone.utc)
    run_id: int | None = None

    # Insert orchestrator.pipeline_run row if DB available
    if db is not None:
        try:
            row = await db.fetchrow(
                """
                INSERT INTO orchestrator.pipeline_run
                    (pipeline, started_at, started_by, args, status)
                VALUES ($1, $2, $3, $4::jsonb, 'running')
                RETURNING run_id
                """,
                pipeline,
                started_at,
                "manual:api",
                json.dumps(
                    {
                        "days": body.days,
                        "dry_run": body.dry_run,
                        "since": body.since.isoformat() if body.since else None,
                        "until": body.until.isoformat() if body.until else None,
                        "backfill": body.backfill,
                    }
                ),
            )
            run_id = row["run_id"]
        except Exception as exc:
            logger.warning("pipeline_run insert failed (non-fatal): %s", exc)

    # Build CLI args — all values are validated primitives, not raw user strings
    # days: int (Pydantic-validated ge=1, le=90)
    # dry_run: bool
    # since/until: datetime | None (Pydantic-validated)
    cmd: list[str] = [sys.executable, "-m", module]
    if body.dry_run:
        cmd.append("--dry-run")
    if custom_args is not None:
        # Per-worker dispatch (llm_extract / stt / cdr_import / sheet_sync).
        # Args come from per-endpoint Pydantic models, NOT user free-form strings.
        cmd += custom_args
    else:
        # Default time-window workers: nps_callback / specialist_sync / voc_sync.
        cmd += ["--days", str(body.days)]
        if body.since:
            cmd += ["--since", body.since.isoformat()]
        if body.until:
            cmd += ["--until", body.until.isoformat()]

    logger.info(
        "dispatching worker subprocess",
        extra={
            "request_id": rid,
            "pipeline": pipeline,
            "worker_module": module,
            "run_id": run_id,
            "dry_run": body.dry_run,
            "days": body.days,
        },
    )

    # --- Thing 2: retry loop with exponential backoff ---
    max_retries: int = settings.worker_max_retries
    backoff_seconds: list[float] = [1.0, 2.0, 4.0]
    attempt = 0
    exit_code: int = -1
    stdout_text: str = ""
    rows_processed: int = 0
    errors: list[str] = []

    while attempt <= max_retries:
        exit_code, stdout_text = await _run_subprocess_once(
            cmd,
            float(settings.worker_timeout_seconds),
            pipeline,
            run_id,
        )
        rows_processed, errors = _parse_summary(stdout_text)

        if exit_code == 0:
            # Success — no retry needed
            break

        if exit_code in _NON_TRANSIENT_EXIT_CODES:
            # Logic / schema error — immediate error, no retry
            logger.warning(
                "worker non-transient error — no retry",
                extra={
                    "request_id": rid,
                    "pipeline": pipeline,
                    "exit_code": exit_code,
                    "attempt": attempt,
                },
            )
            break

        if not _is_transient_error(exit_code, errors):
            # rc=1 partial without transient pattern — no retry
            break

        attempt += 1
        if attempt > max_retries:
            logger.warning(
                "worker transient error — retry exhausted",
                extra={
                    "request_id": rid,
                    "pipeline": pipeline,
                    "exit_code": exit_code,
                    "attempts": attempt,
                },
            )
            break

        sleep_s = backoff_seconds[min(attempt - 1, len(backoff_seconds) - 1)]
        logger.info(
            "worker transient error — retrying",
            extra={
                "request_id": rid,
                "pipeline": pipeline,
                "exit_code": exit_code,
                "attempt": attempt,
                "backoff_s": sleep_s,
            },
        )
        await asyncio.sleep(sleep_s)
    # --- end retry loop ---

    # Exit-code → status string
    if exit_code == 0:
        final_status = "ok"
    elif exit_code == 1:
        final_status = "partial"
    else:
        final_status = "error"

    finished_at = datetime.now(tz=timezone.utc)

    # Update pipeline_run row
    if db is not None and run_id is not None:
        try:
            await db.execute(
                """
                UPDATE orchestrator.pipeline_run
                   SET finished_at    = $1,
                       status         = $2,
                       rows_processed = $3,
                       errors         = $4,
                       error_summary  = $5
                 WHERE run_id = $6
                """,
                finished_at,
                final_status,
                rows_processed,
                len(errors),
                "; ".join(errors[:5]) if errors else None,
                run_id,
            )
        except Exception as exc:
            logger.warning("pipeline_run update failed (non-fatal): %s", exc)

    logger.info(
        "worker subprocess finished",
        extra={
            "request_id": rid,
            "pipeline": pipeline,
            "exit_code": exit_code,
            "status": final_status,
            "rows_processed": rows_processed,
            "run_id": run_id,
        },
    )

    # Thing 1: auto-advance queue state after subprocess completion
    await _auto_advance_queue(pipeline, exit_code, db, rid)

    return PipelineRunResponse(
        run_id=run_id or 0,
        pipeline=pipeline,
        rows_processed=rows_processed,
        errors=errors,
        started_at=started_at,
        finished_at=finished_at,
        status=final_status,
    )


# --------------------------------------------------------------------------- #
# NPS callback pipeline                                                         #
# --------------------------------------------------------------------------- #


@router.post(
    "/nps_callback/run",
    response_model=PipelineRunResponse,
    summary="Trigger nps_callback pipeline run",
)
async def run_nps_callback(
    body: PipelineRunRequest,
    db: Annotated[Any, Depends(get_db)],
) -> PipelineRunResponse:
    """
    Trigger the NPS-callback pipeline. Per LLD §2.3.
    """
    return await _dispatch_worker(
        pipeline="nps_callback",
        module=_WORKER_MODULES["nps_callback"],
        body=body,
        db=db,
        rid=request_id_var.get(),
    )


@router.post(
    "/nps_callback/replay",
    response_model=PipelineRunResponse,
    summary="Replay nps_callback pipeline for a date range",
)
async def replay_nps_callback(
    body: PipelineRunRequest,
    db: Annotated[Any, Depends(get_db)],
) -> PipelineRunResponse:
    """
    Replay NPS-callback pipeline for an explicit since/until window. Per LLD §2.3.
    """
    return await _dispatch_worker(
        pipeline="nps_callback.replay",
        module=_WORKER_MODULES["nps_callback"],
        body=body,
        db=db,
        rid=request_id_var.get(),
    )


@router.get(
    "/nps_callback/state",
    response_model=QueueState,
    summary="Snapshot of nps.callback_queue aggregate state",
)
async def get_nps_callback_state(
    db: Annotated[Any, Depends(get_db)],
) -> QueueState:
    """
    Return aggregate counts of nps.callback_queue by status + last run time.
    Per LLD §2.3.
    """
    rid = request_id_var.get()
    t0 = time.monotonic()

    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    try:
        status_rows = await db.fetch("SELECT status, COUNT(*) AS cnt FROM nps.callback_queue GROUP BY status")
        by_status: dict[str, int] = {r["status"]: r["cnt"] for r in status_rows}
        queue_size = sum(by_status.values())

        terminal = {"wrong_person", "done", "skipped_dup", "failed", "done_no_callback"}
        in_flight = sum(v for k, v in by_status.items() if k not in terminal)

        blocked_row = await db.fetchrow(
            """
            SELECT COUNT(*) AS cnt
              FROM nps.callback_queue
             WHERE status NOT IN (
                       'wrong_person','done','skipped_dup','failed','done_no_callback'
                   )
               AND scheduled_at IS NOT NULL
               AND scheduled_at < NOW() - INTERVAL '30 minutes'
            """
        )
        blocked: int = blocked_row["cnt"] if blocked_row else 0

        last_run_row = await db.fetchrow(
            """
            SELECT started_at
              FROM orchestrator.pipeline_run
             WHERE pipeline = 'nps_callback'
               AND status IN ('ok', 'partial', 'error')
             ORDER BY started_at DESC
             LIMIT 1
            """
        )
        last_run = last_run_row["started_at"] if last_run_row else None

    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    logger.info(
        "nps_callback state snapshot",
        extra={
            "request_id": rid,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "queue_size": queue_size,
        },
    )
    return QueueState(
        queue_size=queue_size,
        by_status=by_status,
        in_flight=in_flight,
        blocked=blocked,
        last_run=last_run,
    )


# --------------------------------------------------------------------------- #
# Sync pipelines                                                                #
# --------------------------------------------------------------------------- #


@router.post(
    "/sync/specialist-master/run",
    response_model=PipelineRunResponse,
    summary="Trigger specialist-master sync pipeline",
)
async def run_specialist_master_sync(
    body: PipelineRunRequest,
    db: Annotated[Any, Depends(get_db)],
) -> PipelineRunResponse:
    return await _dispatch_worker(
        pipeline="sync.specialist-master",
        module=_WORKER_MODULES["specialist_sync"],
        body=body,
        db=db,
        rid=request_id_var.get(),
    )


@router.post(
    "/sync/voc/run",
    response_model=PipelineRunResponse,
    summary="Trigger voc sync pipeline",
)
async def run_voc_sync(
    body: PipelineRunRequest,
    db: Annotated[Any, Depends(get_db)],
) -> PipelineRunResponse:
    return await _dispatch_worker(
        pipeline="sync.voc",
        module=_WORKER_MODULES["voc_sync"],
        body=body,
        db=db,
        rid=request_id_var.get(),
    )


# --------------------------------------------------------------------------- #
# Analysis pipelines                                                            #
# --------------------------------------------------------------------------- #


@router.post(
    "/patterns/scan",
    response_model=PipelineRunResponse,
    summary="Trigger pattern-detect scan",
)
async def run_patterns_scan(
    body: PipelineRunRequest,
    db: Annotated[Any, Depends(get_db)],
) -> PipelineRunResponse:
    return await _dispatch_worker(
        pipeline="patterns.scan",
        module=_WORKER_MODULES["pattern_detect"],
        body=body,
        db=db,
        rid=request_id_var.get(),
    )


@router.post(
    "/sla/scan",
    response_model=PipelineRunResponse,
    summary="Trigger SLA breach scan",
)
async def run_sla_scan(
    body: PipelineRunRequest,
    db: Annotated[Any, Depends(get_db)],
) -> PipelineRunResponse:
    return await _dispatch_worker(
        pipeline="sla.scan",
        module=_WORKER_MODULES["sla_scan"],
        body=body,
        db=db,
        rid=request_id_var.get(),
    )


# --------------------------------------------------------------------------- #
# Per-worker pipelines (added 2026-05-12 to unblock live exercise)              #
# Each builds custom_args from its specific Pydantic request schema.            #
# --------------------------------------------------------------------------- #


@router.post(
    "/cdr_import/run",
    response_model=PipelineRunResponse,
    summary="Trigger cdr_import worker run",
)
async def run_cdr_import(
    body: CdrImportRunRequest,
    db: Annotated[Any, Depends(get_db)],
) -> PipelineRunResponse:
    """Trigger TelephonyProvider CDR CSV import. Per LLD §5."""
    custom: list[str] = []
    if body.csv_path:
        custom += ["--csv", body.csv_path]
    if body.bulk:
        custom += ["--bulk"]
    if body.no_fetch_recordings:
        custom += ["--no-fetch-recordings"]
    if body.limit is not None:
        custom += ["--limit", str(body.limit)]
    return await _dispatch_worker(
        pipeline="cdr_import",
        module=_WORKER_MODULES["cdr_import"],
        body=PipelineRunRequest(dry_run=body.dry_run),  # legacy shape for retry/auto-advance
        db=db,
        rid=request_id_var.get(),
        custom_args=custom,
    )


@router.post(
    "/stt_worker/run",
    response_model=PipelineRunResponse,
    summary="Trigger stt_worker run",
)
async def run_stt_worker(
    body: WorkerQueueRunRequest,
    db: Annotated[Any, Depends(get_db)],
) -> PipelineRunResponse:
    """Trigger Whisper STT for a queue row (or batch). Per LLD §6."""
    custom: list[str] = []
    if body.queue_id is not None:
        custom += ["--queue-id", str(body.queue_id)]
    if body.provider:
        custom += ["--provider", body.provider]
    if body.lang_hint:
        custom += ["--lang-hint", body.lang_hint]
    return await _dispatch_worker(
        pipeline="stt_worker",
        module=_WORKER_MODULES["stt_worker"],
        body=PipelineRunRequest(dry_run=body.dry_run),
        db=db,
        rid=request_id_var.get(),
        custom_args=custom,
    )


@router.post(
    "/llm_extract_worker/run",
    response_model=PipelineRunResponse,
    summary="Trigger llm_extract_worker run (closes the auto-advance loop)",
)
async def run_llm_extract_worker(
    body: WorkerQueueRunRequest,
    db: Annotated[Any, Depends(get_db)],
) -> PipelineRunResponse:
    """Trigger Claude LLM extraction for a queue row (or batch). Per LLD §7.

    On success, the worker exits 0 and _auto_advance_queue (called by
    _dispatch_worker) transitions matching rows transcribed → extracted AND
    fires maybe_trigger_synthesis for case-summary eager-path (commit 4990ca3).
    """
    custom: list[str] = []
    if body.queue_id is not None:
        custom += ["--queue-id", str(body.queue_id)]
    return await _dispatch_worker(
        pipeline="llm_extract_worker",
        module=_WORKER_MODULES["llm_extract_worker"],
        body=PipelineRunRequest(dry_run=body.dry_run),
        db=db,
        rid=request_id_var.get(),
        custom_args=custom,
    )


@router.post(
    "/voc_sheet_sync/run",
    response_model=PipelineRunResponse,
    summary="Trigger voc_sheet_sync worker run",
)
async def run_voc_sheet_sync(
    body: SheetSyncRunRequest,
    db: Annotated[Any, Depends(get_db)],
) -> PipelineRunResponse:
    """Trigger VOC Sheet append/reconcile. Per LLD §9."""
    custom: list[str] = ["--mode", body.mode]
    if body.extraction_id is not None:
        custom += ["--extraction-id", str(body.extraction_id)]
    if body.since:
        custom += ["--since", body.since.isoformat()]
    return await _dispatch_worker(
        pipeline="voc_sheet_sync",
        module=_WORKER_MODULES["voc_sheet_sync"],
        body=PipelineRunRequest(dry_run=body.dry_run),
        db=db,
        rid=request_id_var.get(),
        custom_args=custom,
    )


# --------------------------------------------------------------------------- #
# General pipeline state list                                                   #
# --------------------------------------------------------------------------- #


@router.get(
    "/state",
    response_model=PipelineStateResponse,
    summary="List recent pipeline runs",
)
async def list_pipeline_state(
    pipeline: str | None = None,
    since: str | None = None,
    db: Annotated[Any, Depends(get_db)] = None,
) -> PipelineStateResponse:
    """
    Return recent orchestrator.pipeline_run rows, optionally filtered. Per LLD §2.3.
    """
    rid = request_id_var.get()
    t0 = time.monotonic()

    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    try:
        if pipeline is not None:
            rows = await db.fetch(
                """
                SELECT run_id, pipeline, started_at, finished_at,
                       started_by, status, rows_processed, errors
                  FROM orchestrator.pipeline_run
                 WHERE pipeline = $1
                 ORDER BY started_at DESC
                 LIMIT 50
                """,
                pipeline,
            )
        else:
            rows = await db.fetch(
                """
                SELECT run_id, pipeline, started_at, finished_at,
                       started_by, status, rows_processed, errors
                  FROM orchestrator.pipeline_run
                 ORDER BY started_at DESC
                 LIMIT 50
                """
            )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    summaries = [
        PipelineRunSummary(
            run_id=r["run_id"],
            pipeline=r["pipeline"],
            started_at=r["started_at"],
            finished_at=r["finished_at"],
            started_by=r["started_by"],
            status=r["status"],
            rows_processed=r["rows_processed"],
            errors=r["errors"] or 0,
        )
        for r in rows
    ]

    logger.info(
        "list pipeline state",
        extra={
            "request_id": rid,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "rows": len(summaries),
        },
    )
    return PipelineStateResponse(runs=summaries)
