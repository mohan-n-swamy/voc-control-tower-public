"""
voc-orchestrator CAPA-flow routes — Path A in-Postgres ticket store.

Independent of nps.callback_queue.status pipeline. Each row in
workbench.capa_ticket has its own lifecycle:

    issued ─► acknowledged ─► closed
           ─► disputed ─► upheld ─► closed
                       └─► overturned ─► closed

Endpoints:
  POST /v1/capa/{queue_id}/issue         — reviewer issues CAPA (Screen 05)
  POST /v1/capa/{queue_id}/acknowledge   — FieldSpecialist acknowledges (Screen 06b)
  POST /v1/capa/{queue_id}/dispute       — FieldSpecialist disputes (Screen 06c)
  POST /v1/capa/{queue_id}/rule          — admin rules on dispute
  GET  /v1/capa/{queue_id}                — read state (Screen 06a banner)

All writes append to workbench.capa_event_log inside the same transaction.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from src.services.voc_orchestrator.capa_state import (
    InvalidCapaTransition,
    UnknownCapaState,
    sla_window_hours,
    validate_capa_transition,
)
from src.services.voc_orchestrator.deps import get_db
from src.services.voc_orchestrator.schemas import (
    CapaAcknowledgeRequest,
    CapaDisputeRequest,
    CapaIssueRequest,
    CapaRuleRequest,
    CapaTicketResponse,
)
from src.shared.logging_setup import get_logger
from src.shared.middleware import request_id_var, require_internal_key

router = APIRouter(tags=["capa"], dependencies=[Depends(require_internal_key)])
logger = get_logger("voc-orchestrator")


# --------------------------------------------------------------------------- #
# Row → response shaper                                                          #
# --------------------------------------------------------------------------- #


def _row_to_response(row: Any) -> CapaTicketResponse:
    """Project an asyncpg Record (workbench.capa_ticket row) → response model."""
    now = datetime.now(tz=timezone.utc)
    sla_due: datetime = row["sla_due_at"]
    sla_remaining = int((sla_due - now).total_seconds())
    return CapaTicketResponse(
        capa_id=row["capa_id"],
        queue_id=row["queue_id"],
        specialist_id=row["specialist_id"],
        capa_severity=row["capa_severity"],
        capa_category=row["capa_category"],
        capa_subcategory=row["capa_subcategory"],
        is_fatal=row["is_fatal"],
        status=row["status"],
        issued_at=row["issued_at"],
        sla_due_at=sla_due,
        sla_window_hours=row["sla_window_hours"],
        acknowledged_at=row["acknowledged_at"],
        disputed_at=row["disputed_at"],
        ruled_at=row["ruled_at"],
        closed_at=row["closed_at"],
        breached_at=row["breached_at"],
        issued_by_actor=row["issued_by_actor"],
        ack_note=row["ack_note"],
        dispute_reason=row["dispute_reason"],
        dispute_note=row["dispute_note"],
        ruling=row["ruling"],
        ruling_note=row["ruling_note"],
        ruled_by_actor=row["ruled_by_actor"],
        sla_remaining_seconds=sla_remaining,
    )


async def _log_event(
    conn: Any,
    capa_id: int,
    event_type: str,
    by_actor: str,
    payload: dict | None = None,
) -> None:
    """Append to workbench.capa_event_log inside the caller's transaction."""
    import json

    await conn.execute(
        """
        INSERT INTO workbench.capa_event_log (capa_id, event_type, by_actor, payload)
        VALUES ($1, $2, $3, $4::jsonb)
        """,
        capa_id,
        event_type,
        by_actor,
        json.dumps(payload) if payload else None,
    )


# --------------------------------------------------------------------------- #
# GET /v1/capa/{queue_id}                                                        #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/capa/{queue_id}",
    response_model=CapaTicketResponse,
    summary="Read a CAPA ticket by queue_id (drives Screen 06a SLA banner)",
)
async def get_capa(
    queue_id: int,
    db: Annotated[Any, Depends(get_db)] = None,
) -> CapaTicketResponse:
    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")
    row = await db.fetchrow(
        "SELECT * FROM workbench.capa_ticket WHERE queue_id = $1",
        queue_id,
    )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=f"No CAPA ticket for queue_id={queue_id}.",
        )
    return _row_to_response(row)


# --------------------------------------------------------------------------- #
# POST /v1/capa/{queue_id}/issue                                                 #
# --------------------------------------------------------------------------- #


@router.post(
    "/v1/capa/{queue_id}/issue",
    response_model=CapaTicketResponse,
    summary="Issue a CAPA ticket on a callback_queue row (idempotent on UNIQUE queue_id)",
)
async def issue_capa(
    queue_id: int,
    body: CapaIssueRequest,
    db: Annotated[Any, Depends(get_db)] = None,
) -> CapaTicketResponse:
    """
    Create a new workbench.capa_ticket row in 'issued' status.
    SLA window snapped from severity + is_fatal (capa_state.sla_window_hours).

    Conflicts: 409 if a CAPA already exists for this queue_id (UNIQUE constraint).
    404 if queue_id not found in nps.callback_queue.
    """
    t0 = time.monotonic()
    rid = request_id_var.get()
    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    hours = sla_window_hours(body.capa_severity, is_fatal=body.is_fatal)
    now = datetime.now(tz=timezone.utc)
    due = now + timedelta(hours=hours)

    try:
        async with db.transaction():
            # Verify queue_id exists; pull specialist_id snapshot for FK
            queue_row = await db.fetchrow(
                "SELECT queue_id, specialist_id FROM nps.callback_queue WHERE queue_id = $1",
                queue_id,
            )
            if queue_row is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Queue item {queue_id} not found — cannot issue CAPA.",
                )

            # Insert capa_ticket; UNIQUE(queue_id) raises on duplicate
            try:
                row = await db.fetchrow(
                    """
                    INSERT INTO workbench.capa_ticket
                        (queue_id, specialist_id, capa_severity, capa_category,
                         capa_subcategory, is_fatal, status,
                         issued_at, sla_due_at, sla_window_hours, issued_by_actor)
                    VALUES ($1, $2, $3, $4, $5, $6, 'issued', $7, $8, $9, $10)
                    RETURNING *
                    """,
                    queue_id,
                    queue_row["specialist_id"],
                    body.capa_severity,
                    body.capa_category,
                    body.capa_subcategory,
                    body.is_fatal,
                    now,
                    due,
                    hours,
                    body.by_actor,
                )
            except Exception as exc:
                # Unique violation = duplicate CAPA on same queue_id
                if "duplicate key" in str(exc) or "unique constraint" in str(exc):
                    raise HTTPException(
                        status_code=409,
                        detail=f"CAPA already exists for queue_id={queue_id}.",
                    ) from exc
                raise

            await _log_event(
                db,
                row["capa_id"],
                "issued",
                body.by_actor,
                {
                    "capa_severity": body.capa_severity,
                    "capa_category": body.capa_category,
                    "is_fatal": body.is_fatal,
                    "sla_window_hours": hours,
                },
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "issue_capa DB error",
            extra={"request_id": rid, "queue_id": queue_id, "error": str(exc)[:300]},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    logger.info(
        "capa_issued",
        extra={
            "request_id": rid,
            "route": f"POST /v1/capa/{queue_id}/issue",
            "status": 200,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "queue_id": queue_id,
            "capa_id": row["capa_id"],
            "sla_window_hours": hours,
        },
    )
    return _row_to_response(row)


# --------------------------------------------------------------------------- #
# Helper: optimistic-concurrency status transition                              #
# --------------------------------------------------------------------------- #


async def _transition_capa(
    db: Any,
    queue_id: int,
    to_status: str,
    update_set_clause: str,
    update_args: list,
    by_actor: str,
    event_payload: dict,
    event_type: str,
    rid: str,
) -> Any:
    """
    Generic capa_ticket transition helper:
      1. SELECT FOR UPDATE current row
      2. validate_capa_transition(from, to)
      3. UPDATE status + caller-specified columns (`update_set_clause`)
      4. INSERT capa_event_log row

    Returns the updated row (RETURNING *).
    """
    async with db.transaction():
        cur = await db.fetchrow(
            "SELECT capa_id, status FROM workbench.capa_ticket WHERE queue_id = $1 FOR UPDATE",
            queue_id,
        )
        if cur is None:
            raise HTTPException(
                status_code=404,
                detail=f"No CAPA ticket for queue_id={queue_id} — cannot transition.",
            )
        from_status = cur["status"]
        try:
            validate_capa_transition(from_status, to_status)
        except (InvalidCapaTransition, UnknownCapaState) as exc:
            logger.warning(
                "invalid capa transition rejected",
                extra={
                    "request_id": rid,
                    "queue_id": queue_id,
                    "from_status": from_status,
                    "to_status": to_status,
                },
            )
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        # Build UPDATE with caller-supplied set clause + the canonical status/updated_at fields
        # Positional args: update_args + [to_status, NOW, queue_id, from_status]
        n = len(update_args)
        sql = f"""
            UPDATE workbench.capa_ticket
               SET {update_set_clause},
                   status = ${n + 1},
                   updated_at = ${n + 2}
             WHERE queue_id = ${n + 3}
               AND status = ${n + 4}
            RETURNING *
        """
        now = datetime.now(tz=timezone.utc)
        args = [*update_args, to_status, now, queue_id, from_status]
        row = await db.fetchrow(sql, *args)
        if row is None:
            # Lost the optimistic lock
            raise HTTPException(
                status_code=409,
                detail=f"Concurrent capa transition on queue_id={queue_id}.",
            )
        await _log_event(db, row["capa_id"], event_type, by_actor, event_payload)
        return row


# --------------------------------------------------------------------------- #
# POST /v1/capa/{queue_id}/acknowledge                                           #
# --------------------------------------------------------------------------- #


@router.post(
    "/v1/capa/{queue_id}/acknowledge",
    response_model=CapaTicketResponse,
    summary="FieldSpecialist acknowledges CAPA (Screen 06b)",
)
async def acknowledge_capa(
    queue_id: int,
    body: CapaAcknowledgeRequest,
    db: Annotated[Any, Depends(get_db)] = None,
) -> CapaTicketResponse:
    t0 = time.monotonic()
    rid = request_id_var.get()
    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    now = datetime.now(tz=timezone.utc)
    try:
        row = await _transition_capa(
            db,
            queue_id=queue_id,
            to_status="acknowledged",
            # acknowledged_at, ack_note, closed_at — ack auto-closes
            update_set_clause="acknowledged_at = $1, ack_note = $2, closed_at = $3",
            update_args=[now, body.note, now],
            by_actor=body.by_actor,
            event_payload={"note_len": len(body.note or "")},
            event_type="acknowledged",
            rid=rid,
        )
        # Acknowledged → closed (terminal) inside same transaction.
        # We do the closed transition implicitly via _transition_capa to 'acknowledged'
        # and set closed_at above; but status remains 'acknowledged'. To advance to
        # 'closed' we'd need a second transition. For v0 we keep status='acknowledged'
        # as the visible "done" state for the UI; closed_at marks the close.
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "acknowledge_capa DB error",
            extra={"request_id": rid, "queue_id": queue_id, "error": str(exc)[:300]},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    logger.info(
        "capa_acknowledged",
        extra={
            "request_id": rid,
            "route": f"POST /v1/capa/{queue_id}/acknowledge",
            "status": 200,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "queue_id": queue_id,
            "capa_id": row["capa_id"],
        },
    )
    return _row_to_response(row)


# --------------------------------------------------------------------------- #
# POST /v1/capa/{queue_id}/dispute                                               #
# --------------------------------------------------------------------------- #


@router.post(
    "/v1/capa/{queue_id}/dispute",
    response_model=CapaTicketResponse,
    summary="FieldSpecialist disputes CAPA (Screen 06c)",
)
async def dispute_capa(
    queue_id: int,
    body: CapaDisputeRequest,
    db: Annotated[Any, Depends(get_db)] = None,
) -> CapaTicketResponse:
    t0 = time.monotonic()
    rid = request_id_var.get()
    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    now = datetime.now(tz=timezone.utc)
    try:
        row = await _transition_capa(
            db,
            queue_id=queue_id,
            to_status="disputed",
            update_set_clause="disputed_at = $1, dispute_reason = $2, dispute_note = $3",
            update_args=[now, body.reason, body.note],
            by_actor=body.by_actor,
            event_payload={"reason": body.reason, "note_len": len(body.note)},
            event_type="disputed",
            rid=rid,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "dispute_capa DB error",
            extra={"request_id": rid, "queue_id": queue_id, "error": str(exc)[:300]},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    logger.info(
        "capa_disputed",
        extra={
            "request_id": rid,
            "route": f"POST /v1/capa/{queue_id}/dispute",
            "status": 200,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "queue_id": queue_id,
            "capa_id": row["capa_id"],
            "reason": body.reason,
        },
    )
    return _row_to_response(row)


# --------------------------------------------------------------------------- #
# POST /v1/capa/{queue_id}/rule                                                  #
# --------------------------------------------------------------------------- #


@router.post(
    "/v1/capa/{queue_id}/rule",
    response_model=CapaTicketResponse,
    summary="Admin rules on a disputed CAPA (upheld | overturned)",
)
async def rule_capa(
    queue_id: int,
    body: CapaRuleRequest,
    db: Annotated[Any, Depends(get_db)] = None,
) -> CapaTicketResponse:
    t0 = time.monotonic()
    rid = request_id_var.get()
    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    now = datetime.now(tz=timezone.utc)
    try:
        row = await _transition_capa(
            db,
            queue_id=queue_id,
            to_status=body.ruling,  # 'upheld' | 'overturned'
            update_set_clause="ruled_at = $1, ruling = $2, ruling_note = $3, ruled_by_actor = $4, closed_at = $5",
            update_args=[now, body.ruling, body.note, body.by_actor, now],
            by_actor=body.by_actor,
            event_payload={"ruling": body.ruling, "note_len": len(body.note or "")},
            event_type="ruled",
            rid=rid,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "rule_capa DB error",
            extra={"request_id": rid, "queue_id": queue_id, "error": str(exc)[:300]},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    logger.info(
        "capa_ruled",
        extra={
            "request_id": rid,
            "route": f"POST /v1/capa/{queue_id}/rule",
            "status": 200,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "queue_id": queue_id,
            "capa_id": row["capa_id"],
            "ruling": body.ruling,
        },
    )
    return _row_to_response(row)
