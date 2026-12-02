"""
voc-orchestrator queue management routes — per LLD §2.3.

Routes:
  GET  /v1/pipelines/queue/nps_callback   — list nps.callback_queue rows
  GET  /v1/queue/reviewer                  — joined reviewer-queue (drives Screen 04)
  POST /v1/queue/{queue_id}/transition    — manual state transition

Phase 1: real DB reads + atomic state transitions via state_machine.transition_in_transaction.
Phase 4 (2026-05-09): reviewer-queue read added.
"""

import time
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from src.services.voc_orchestrator.case_summary_trigger import maybe_trigger_synthesis
from src.services.voc_orchestrator.deps import get_db
from src.services.voc_orchestrator.schemas import (
    QueueListResponse,
    QueueRow,
    QueueTransitionRequest,
    QueueTransitionResponse,
    ReviewerQueueResponse,
    ReviewerQueueRow,
)
from src.services.voc_orchestrator.state_machine import (
    ConcurrentTransitionError,
    InvalidTransition,
    UnknownState,
    transition_in_transaction,
    validate_transition,
)
from src.shared.logging_setup import get_logger
from src.shared.middleware import request_id_var, require_internal_key

router = APIRouter(tags=["queue"], dependencies=[Depends(require_internal_key)])
logger = get_logger("voc-orchestrator")

# --------------------------------------------------------------------------- #
# VPP (Wong-Baker pain-rating) mapping                                          #
# --------------------------------------------------------------------------- #
# nps.callback_queue.vpp_text stores the raw Wong-Baker face label. We invert
# the scale so 5 = best (mildest pain) and 1 = worst (severe pain) — matches
# NPS convention used elsewhere in the dashboard (5=promoter, 1=detractor).
#
# Cohort-percentage = distribution across all 3,326 non-empty vpp_text rows
# as of 2026-05-12 (manual count from nps.callback_queue). Hardcoded — refresh
# this map quarterly or when the queue grows >10x.
VPP_TEXT_MAP: dict[str, dict[str, float | int]] = {
    "HurtsALittle": {"score": 5, "pct_of_cohort": 84.0},
    "HurtsALittleMore": {"score": 4, "pct_of_cohort": 7.0},
    "HurtsEvenMore": {"score": 3, "pct_of_cohort": 3.0},
    "HurtsWholeLot": {"score": 2, "pct_of_cohort": 2.0},
    "HurtsWorst": {"score": 1, "pct_of_cohort": 4.0},
}


# --------------------------------------------------------------------------- #
# GET /v1/pipelines/queue/nps_callback                                          #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/pipelines/queue/nps_callback",
    response_model=QueueListResponse,
    summary="List nps_callback queue rows",
)
async def list_nps_callback_queue(
    status: str | None = None,
    limit: int = 100,
    db: Annotated[Any, Depends(get_db)] = None,
) -> QueueListResponse:
    """
    Return rows from nps.callback_queue, optionally filtered by status.
    Ordered by scheduled_at ASC, then inserted_at ASC.
    Per LLD §2.3.
    """
    t0 = time.monotonic()
    rid = request_id_var.get()

    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    try:
        # PII strip (pass-3 P0 fix 2026-05-14): list endpoint emits last-4 only.
        # Full phone available via POST /v1/case/{queue_id}/reveal-pii (audit-gated).
        if status is not None:
            rows = await db.fetch(
                """
                SELECT queue_id, feedback_uuid, specialist_id,
                       RIGHT(customer_phone, 4) AS customer_phone_last4,
                       nps, is_vpp, scheduled_at, status, inserted_at, updated_at
                  FROM nps.callback_queue
                 WHERE status = $1
                 ORDER BY scheduled_at ASC NULLS LAST, inserted_at ASC
                 LIMIT $2
                """,
                status,
                limit,
            )
        else:
            rows = await db.fetch(
                """
                SELECT queue_id, feedback_uuid, specialist_id,
                       RIGHT(customer_phone, 4) AS customer_phone_last4,
                       nps, is_vpp, scheduled_at, status, inserted_at, updated_at
                  FROM nps.callback_queue
                 ORDER BY scheduled_at ASC NULLS LAST, inserted_at ASC
                 LIMIT $1
                """,
                limit,
            )
    except Exception as exc:
        logger.error(
            "list_nps_callback_queue DB error",
            extra={"request_id": rid, "error": str(exc)},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    queue_rows = [QueueRow(**dict(r)) for r in rows]

    logger.info(
        "list nps_callback queue",
        extra={
            "request_id": rid,
            "route": "GET /v1/pipelines/queue/nps_callback",
            "status": 200,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "rows": len(queue_rows),
        },
    )
    return QueueListResponse(rows=queue_rows)


# --------------------------------------------------------------------------- #
# GET /v1/queue/reviewer                                                        #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/queue/reviewer",
    response_model=ReviewerQueueResponse,
    summary="Reviewer queue — joined queue + case_summary_current (drives Screen 04)",
)
async def list_reviewer_queue(
    severity_min: int = 1,
    confidence_max: float = 1.0,
    only_with_synthesis: bool = True,
    hub_id: int | None = None,
    since: datetime | None = None,
    limit: int = 200,
    db: Annotated[Any, Depends(get_db)] = None,
) -> ReviewerQueueResponse:
    """Returns rows from workbench.case_summary_current LEFT JOIN nps.callback_queue.

    Filters:
      severity_min          — synthesis_severity >= severity_min (default 1)
      confidence_max        — synthesis_confidence <= confidence_max (default 1.0)
      only_with_synthesis   — if True (default), only rows that have a case_summary;
                              if False, includes free-floating queue rows pending synthesis.
      hub_id                — optional; when present, restrict to FieldSpecialist in this hub
                              (via specialist.master.hub_id). Drives Screen 07 → 04 nav
                              (park-2026-05-11 #3).
      since                 — optional ISO datetime; only return rows with
                              q.inserted_at >= since. Pilot floor 2026-05-09
                              is the canonical use (filters out backfilled history).
      limit                 — max rows (default 200, hard ceiling 500).

    Order: severity DESC NULLS LAST, confidence ASC NULLS LAST, edited_at DESC.

    Per docs/plans/dashboard-wiring-2026-05-09.md (Phase 4).
    """
    t0 = time.monotonic()
    rid = request_id_var.get()
    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=422, detail="limit must be 1..500")
    if not (0.0 <= confidence_max <= 1.0):
        raise HTTPException(status_code=422, detail="confidence_max must be in [0.0, 1.0]")
    if not (1 <= severity_min <= 5):
        raise HTTPException(status_code=422, detail="severity_min must be 1..5")
    if hub_id is not None and hub_id < 1:
        raise HTTPException(status_code=422, detail="hub_id must be >= 1")

    join_kind = "INNER" if only_with_synthesis else "LEFT"
    hub_join = "LEFT JOIN specialist.master m ON m.specialist_id = q.specialist_id" if hub_id is not None else ""
    # Bind-param numbering: $1..$3 fixed; $4 = hub_id (if set); next = since (if set)
    bind_idx = 4
    hub_clause = ""
    since_clause = ""
    extra_binds: list[Any] = []
    if hub_id is not None:
        hub_clause = f"AND m.hub_id = ${bind_idx}"
        extra_binds.append(hub_id)
        bind_idx += 1
    if since is not None:
        since_clause = f"AND q.inserted_at >= ${bind_idx}"
        extra_binds.append(since)
        bind_idx += 1

    sql = f"""
        SELECT
            COALESCE(cs.case_id, q.queue_id)        AS case_id,
            q.status                                AS queue_status,
            q.feedback_uuid, q.specialist_id,
            RIGHT(q.customer_phone, 4) AS customer_phone_last4,
            q.nps, q.is_vpp,
            q.vpp_text,
            q.inserted_at                            AS queue_inserted_at,
            q.feedback_created_at                    AS feedback_created_at,
            cs.version, cs.synthesis_text, cs.synthesis_action,
            cs.synthesis_confidence, cs.synthesis_severity,
            cs.voc_category, cs.voc_subcategory,
            cs.is_llm_generated, cs.edited_by, cs.edited_at,
            cs.llm_model, cs.cost_usd, cs.diff_summary
          FROM nps.callback_queue q
          {join_kind} JOIN workbench.case_summary_current cs
                ON cs.case_id = q.queue_id
          {hub_join}
         WHERE (cs.synthesis_severity IS NULL OR cs.synthesis_severity >= $1)
           AND (cs.synthesis_confidence IS NULL OR cs.synthesis_confidence <= $2)
           -- 2026-05-12-pm: closed terminal statuses fall out of reviewer queue.
           -- 'closed_stage1_misfilter' added migration 039 to purge 2855 leaked
           -- mild-tier rows. 'done'/'done_no_callback' already terminal.
           AND q.status NOT IN (
                 'closed_stage1_misfilter', 'done', 'done_no_callback',
                 'skipped_dup', 'failed'
               )
           {hub_clause}
           {since_clause}
         ORDER BY cs.synthesis_severity DESC NULLS LAST,
                  cs.synthesis_confidence ASC NULLS LAST,
                  cs.edited_at DESC NULLS LAST,
                  q.inserted_at DESC
         LIMIT $3
    """
    try:
        rows = await db.fetch(sql, severity_min, confidence_max, limit, *extra_binds)
    except Exception as exc:
        logger.error(
            "list_reviewer_queue DB error",
            extra={"request_id": rid, "error": str(exc)},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    out_rows: list[ReviewerQueueRow] = []
    fatal = 0
    capture_issue = 0
    for r in rows:
        d = dict(r)
        # cost_usd is NUMERIC → may come back as Decimal; cast to float for JSON
        if d.get("cost_usd") is not None:
            d["cost_usd"] = float(d["cost_usd"])
        if d.get("synthesis_confidence") is not None:
            d["synthesis_confidence"] = float(d["synthesis_confidence"])
        sev = d.get("synthesis_severity")
        conf = d.get("synthesis_confidence")
        if sev is not None and sev >= 4:
            fatal += 1
        if conf is not None and conf < 0.70:
            capture_issue += 1

        # VPP fan-out: derive inverted-score (1..5) + cohort-pct from vpp_text.
        # Unknown / blank values pass through raw label with null score+pct so
        # the frontend renders "VPP — " (em-dash, muted) for missing data.
        vpp_text = d.pop("vpp_text", None)
        if vpp_text:
            d["vpp_label"] = vpp_text
            mapping = VPP_TEXT_MAP.get(vpp_text)
            if mapping is not None:
                d["vpp_score"] = int(mapping["score"])
                d["vpp_pct_of_cohort"] = float(mapping["pct_of_cohort"])
            else:
                d["vpp_score"] = None
                d["vpp_pct_of_cohort"] = None
        else:
            d["vpp_label"] = None
            d["vpp_score"] = None
            d["vpp_pct_of_cohort"] = None

        out_rows.append(ReviewerQueueRow(**d))

    logger.info(
        "list reviewer queue",
        extra={
            "request_id": rid,
            "route": "GET /v1/queue/reviewer",
            "status": 200,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "rows": len(out_rows),
            "filters": {
                "severity_min": severity_min,
                "confidence_max": confidence_max,
                "only_with_synthesis": only_with_synthesis,
            },
        },
    )
    return ReviewerQueueResponse(
        rows=out_rows,
        total=len(out_rows),
        fatal_count=fatal,
        capture_issue_count=capture_issue,
        unclaimed_count=len(out_rows),  # TODO when reviewer-claim model lands
    )


# --------------------------------------------------------------------------- #
# POST /v1/queue/{queue_id}/transition                                          #
# --------------------------------------------------------------------------- #


@router.post(
    "/v1/queue/{queue_id}/transition",
    response_model=QueueTransitionResponse,
    summary="Manually advance a queue row's state",
)
async def transition_queue_item(
    queue_id: int,
    body: QueueTransitionRequest,
    db: Annotated[Any, Depends(get_db)] = None,
) -> QueueTransitionResponse:
    """
    Manually transition a nps.callback_queue row to a new status.

    Validates the from → to edge against the 18-state machine.
    422 if transition is invalid (state machine rejects it).
    404 if queue_id not found.
    409 if concurrent transition conflict (another actor changed status first).
    Writes both nps.callback_queue.status AND nps.queue_state_log atomically
    via state_machine.transition_in_transaction — satisfying G-2.4.

    Per LLD §2.3, §2.2.
    """
    t0 = time.monotonic()
    rid = request_id_var.get()

    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    # Fetch current status inside a transaction (FOR UPDATE prevents race)
    try:
        async with db.transaction():
            row = await db.fetchrow(
                """
                SELECT status
                  FROM nps.callback_queue
                 WHERE queue_id = $1
                 FOR UPDATE
                """,
                queue_id,
            )

            if row is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Queue item {queue_id} not found.",
                )

            from_status = row["status"]

            # Validate edge before touching DB (raises before any write)
            try:
                validate_transition(from_status, body.to_status)
            except (InvalidTransition, UnknownState) as exc:
                logger.warning(
                    "invalid state transition rejected",
                    extra={
                        "request_id": rid,
                        "route": f"POST /v1/queue/{queue_id}/transition",
                        "status": 422,
                        "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                        "from_status": from_status,
                        "to_status": body.to_status,
                    },
                )
                raise HTTPException(status_code=422, detail=str(exc))

            # Atomic update + state log (within the same transaction)
            try:
                at = await transition_in_transaction(
                    db,
                    queue_id=queue_id,
                    from_status=from_status,
                    to_status=body.to_status,
                    by_actor=body.by_actor,
                    reason=body.reason,
                )
            except ConcurrentTransitionError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "transition_queue_item DB error",
            extra={"request_id": rid, "queue_id": queue_id, "error": str(exc)},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    logger.info(
        "queue transition committed",
        extra={
            "request_id": rid,
            "route": f"POST /v1/queue/{queue_id}/transition",
            "status": 200,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "queue_id": queue_id,
            "from_status": from_status,
            "to_status": body.to_status,
        },
    )

    # Hybrid eager/lazy case-summary trigger (Decision B3 of design doc).
    # On 'extracted' state: severity ≥4 OR fatal-marked → fire-and-forget
    # POST to case-summary-api now. Else lazy: first GET will synthesize.
    # Errors NEVER fail the transition response (logged only).
    if body.to_status == "extracted":
        try:
            await maybe_trigger_synthesis(db, queue_id, request_id=rid)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "case_summary_trigger_inline_error",
                extra={
                    "request_id": rid,
                    "queue_id": queue_id,
                    "error": str(exc)[:300],
                },
            )

    return QueueTransitionResponse(
        queue_id=queue_id,
        from_status=from_status,
        to_status=body.to_status,
        at=at,
    )


# --------------------------------------------------------------------------- #
# POST /v1/queue/{queue_id}/mark-called                                         #
# Chains transitions: <current> → completed_call via shortest legal path.       #
# Used by Screen 03 "Called" button — single user click records the dial.       #
# --------------------------------------------------------------------------- #


class MarkCalledRequest(BaseModel):
    by_actor: str = "voc-associate"
    reason: str | None = None


class MarkCalledResponse(BaseModel):
    queue_id: int
    from_status: str
    to_status: str
    transitions: list[str]  # ordered list of intermediate states traversed


# Legal forward path to completed_call for each starting state.
# Mirrors ALLOWED_TRANSITIONS in state_machine.py — keep in sync.
_PATH_TO_COMPLETED_CALL: dict[str, list[str]] = {
    "pending": ["queued", "dialed", "completed_call"],
    "queued": ["dialed", "completed_call"],
    "dialed": ["completed_call"],
    "completed_call": [],  # already there
}


@router.post(
    "/v1/queue/{queue_id}/mark-called",
    response_model=MarkCalledResponse,
    summary="Fast-forward queue row to completed_call via legal state path",
)
async def mark_called(
    queue_id: int,
    body: MarkCalledRequest,
    db: Annotated[Any, Depends(get_db)] = None,
) -> MarkCalledResponse:
    """Record the human-dial action by chaining transitions to completed_call.

    Each intermediate edge is committed in its own transition_in_transaction
    call → individual audit log rows + state_log entries preserved.

    422 if from_status has no legal path to completed_call. 404 if queue_id
    not found. 409 on concurrent transition conflict.
    """
    t0 = time.monotonic()
    rid = request_id_var.get()
    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    row = await db.fetchrow(
        "SELECT status FROM nps.callback_queue WHERE queue_id = $1",
        queue_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"Queue {queue_id} not found.")
    current = row["status"]

    if current not in _PATH_TO_COMPLETED_CALL:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Cannot mark-called from '{current}' — no legal forward path "
                f"to completed_call. Origins allowed: "
                f"{sorted(_PATH_TO_COMPLETED_CALL.keys())}"
            ),
        )

    path = _PATH_TO_COMPLETED_CALL[current]
    if not path:
        return MarkCalledResponse(
            queue_id=queue_id,
            from_status=current,
            to_status=current,
            transitions=[],
        )

    transitions_taken: list[str] = []
    frm = current
    for to in path:
        try:
            validate_transition(frm, to)
            await transition_in_transaction(
                db,
                queue_id=queue_id,
                from_status=frm,
                to_status=to,
                by_actor=body.by_actor,
                reason=body.reason or f"mark-called chain: {frm} → {to}",
            )
        except (InvalidTransition, UnknownState) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ConcurrentTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        transitions_taken.append(to)
        frm = to

    logger.info(
        "mark_called chain committed",
        extra={
            "request_id": rid,
            "route": f"POST /v1/queue/{queue_id}/mark-called",
            "status": 200,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "queue_id": queue_id,
            "from_status": current,
            "transitions": transitions_taken,
        },
    )
    return MarkCalledResponse(
        queue_id=queue_id,
        from_status=current,
        to_status=transitions_taken[-1],
        transitions=transitions_taken,
    )


# --------------------------------------------------------------------------- #
# POST /v1/cdr/upload                                                           #
# Multipart CSV upload → writes /tmp + runs cdr_import worker inline.           #
# --------------------------------------------------------------------------- #


class CdrUploadResponse(BaseModel):
    saved_path: str
    rows_processed: int
    status: str
    errors: list[str] = []


def _run_cdr_import_sync(csv_path: str) -> tuple[int, str]:
    """Run cdr_import worker subprocess (blocking). Called via to_thread."""
    import subprocess
    import sys

    # args are all validated primitives — no shell, no user-controlled strings.
    proc = subprocess.run(
        [sys.executable, "-m", "src.workers.cdr_import", "--csv", csv_path],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return proc.returncode, proc.stdout or ""


@router.post(
    "/v1/cdr/upload",
    response_model=CdrUploadResponse,
    summary="Upload TelephonyProvider CDR CSV and run cdr_import worker",
)
async def cdr_upload(
    file: UploadFile = File(...),
) -> CdrUploadResponse:
    """Persist multipart CSV to /tmp, then run cdr_import worker inline."""
    import asyncio
    import json as _json

    rid = request_id_var.get()
    t0 = time.monotonic()
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=422, detail="Expected .csv upload")

    ts = datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%S")
    saved = f"/tmp/voc-cdr-{ts}.csv"
    contents = await file.read()
    if len(contents) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="CDR upload exceeds 10 MiB cap")
    with open(saved, "wb") as fh:
        fh.write(contents)

    logger.info(
        "cdr_upload received",
        extra={
            "request_id": rid,
            "route": "POST /v1/cdr/upload",
            "filename": file.filename,
            "saved_path": saved,
            "size_bytes": len(contents),
        },
    )

    # Run worker in a thread to keep the event loop responsive.
    try:
        rc, stdout_text = await asyncio.to_thread(_run_cdr_import_sync, saved)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"worker invocation failed: {exc}") from exc

    rows_processed = 0
    errors: list[str] = []
    last_line = stdout_text.strip().splitlines()[-1] if stdout_text.strip() else ""
    try:
        summary_obj = _json.loads(last_line)
        summary = summary_obj.get("summary", {}) if isinstance(summary_obj, dict) else {}
        rows_processed = int(summary.get("rows_imported", 0))
        errors = list(summary.get("errors", []) or [])
    except Exception:  # noqa: BLE001
        errors = [f"could not parse worker summary line: {last_line[:200]}"]

    status_str = "ok" if rc == 0 else ("partial" if rows_processed > 0 else "error")
    logger.info(
        "cdr_upload dispatched",
        extra={
            "request_id": rid,
            "route": "POST /v1/cdr/upload",
            "status": 200,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "exit_code": rc,
            "rows_processed": rows_processed,
            "errors_count": len(errors),
        },
    )
    return CdrUploadResponse(
        saved_path=saved,
        rows_processed=rows_processed,
        status=status_str,
        errors=errors,
    )
