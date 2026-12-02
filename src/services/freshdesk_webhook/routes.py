"""
freshdesk-webhook route handlers — per LLD §1.2.

Routes:
  POST /v1/webhooks/freshdesk   — ingest Freshdesk webhook event
  GET  /v1/webhooks/{event_id}  — fetch persisted event envelope

Phase 1: persist event to webhook.event, conditionally enqueue into
nps.callback_queue if the payload matches NPS/VPP criteria.

Enqueue criteria (Phase 1 — tightened from permissive shape match):
  1. event_type must be ticket_created OR ticket_updated.
  2. ticket must have a valid integer id field (rejects malformed payloads
     where external_id would fall back to "unknown").
  3. NPS trigger: nps_rating (or aliased field) must be a valid integer
     in range 0–10 AND ≤ 3.  Out-of-range integers (e.g. 99) are rejected.
  4. VPP trigger: vpp / is_vpp / cf_vpp field must be an explicit boolean
     True (or string "true"/"yes"/"1").
  5. At least one resolvable contact identifier must be present
     (cf_customer_phone OR requester_id) — without it a callback cannot be
     dialled.  If both are absent the event is persisted but NOT enqueued.

  Note: complaint_category is NOT required — VoC Freshdesk tickets from
  the ingest path may not carry this field on creation.

  # TODO: once real payload samples arrive, verify the exact custom_field
  # name used by Freshdesk for NPS (cf_nps_rating vs nps_rating) and
  # update _NPS_FIELD_PRIORITY accordingly.
"""

import json
import time
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from src.services.freshdesk_webhook.deps import get_db, verify_freshdesk_signature
from src.services.freshdesk_webhook.metrics import (
    ENQUEUED_TOTAL,
    EVENTS_PERSISTED_TOTAL,
    REQUESTS_TOTAL,
)
from src.services.freshdesk_webhook.schemas import (
    FreshdeskWebhookEvent,
    WebhookAck,
    WebhookEventDetail,
)
from src.shared.logging_setup import get_logger
from src.shared.middleware import request_id_var, require_internal_key

router = APIRouter(prefix="/v1/webhooks", tags=["freshdesk-webhook"])
logger = get_logger("freshdesk-webhook")


# --------------------------------------------------------------------------- #
# Enqueue criteria helpers                                                      #
# --------------------------------------------------------------------------- #

# NPS custom-field key priority (most-specific to most-generic).
# TODO: update once real Freshdesk payload samples confirm exact field name.
_NPS_FIELD_PRIORITY = ("nps_rating", "cf_nps_rating", "nps", "cf_nps", "nps_score")

# Valid NPS range per industry standard 0–10.
_NPS_MIN, _NPS_MAX = 0, 10

# VPP boolean flag field names (priority order).
_VPP_FIELDS = ("vpp", "is_vpp", "cf_vpp", "very_poor_performance")


def _extract_nps(ticket: dict) -> int | None:
    """
    Extract NPS score from the Freshdesk ticket dict.

    Custom fields live under ticket["custom_fields"].  Some integrations
    also hoist them to top-level — we check both, custom_fields first.

    Returns int in [0, 10] or None.  Out-of-range values are rejected and
    treated as absent (guards against test data / sentinel values like 99).
    """
    custom = ticket.get("custom_fields") or {}
    for key in _NPS_FIELD_PRIORITY:
        val = custom.get(key)
        if val is None:
            val = ticket.get(key)
        if val is not None:
            try:
                score = int(val)
                if _NPS_MIN <= score <= _NPS_MAX:
                    return score
            except (ValueError, TypeError):
                pass
    return None


def _extract_vpp(ticket: dict) -> bool:
    """
    Extract VPP (Very Poor Performance) flag from the ticket.

    Only explicit boolean True (or string "true"/"yes"/"1") qualifies.
    Absent / null / 0 / "false" → False.
    """
    custom = ticket.get("custom_fields") or {}
    for key in _VPP_FIELDS:
        val = custom.get(key)
        if val is None:
            val = ticket.get(key)
        if val is not None:
            if isinstance(val, bool):
                return val
            if isinstance(val, str) and val.lower() in ("true", "yes", "1"):
                return True
            # int 1 → True; any other int → False (but don't short-circuit)
            if isinstance(val, int) and val == 1:
                return True
    return False


def _has_contact(ticket: dict) -> bool:
    """
    Return True if at least one resolvable contact identifier is present.
    A callback cannot be dialled without cf_customer_phone or requester_id.
    """
    custom = ticket.get("custom_fields") or {}
    phone = custom.get("cf_customer_phone") or ticket.get("requester_id")
    return bool(phone)


def _ticket_id_valid(ticket: dict) -> bool:
    """
    Return True if the ticket has a non-None, parseable id.
    Rejects payloads where external_id would fall back to "unknown".
    """
    tid = ticket.get("id")
    if tid is None:
        return False
    try:
        int(tid)
        return True
    except (ValueError, TypeError):
        return False


def _should_enqueue(event: FreshdeskWebhookEvent) -> tuple[bool, int | None, bool]:
    """
    Determine if this event should be enqueued into nps.callback_queue.

    Returns:
        (should_enqueue, nps_value, is_vpp)

    Criteria (Phase 1 — tightened; see module docstring for full rules):
      - ticket_created or ticket_updated event type
      - ticket has a valid integer id
      - (NPS in [0, 10] AND ≤ 3) OR (VPP flag explicitly True)
      - at least one resolvable contact identifier present
    """
    if event.event_type not in ("ticket_created", "ticket_updated"):
        return False, None, False

    ticket = event.freshdesk_webhook

    if not _ticket_id_valid(ticket):
        return False, None, False

    nps = _extract_nps(ticket)
    is_vpp = _extract_vpp(ticket)

    nps_trigger = nps is not None and nps <= 3
    vpp_trigger = is_vpp

    if not (nps_trigger or vpp_trigger):
        return False, nps, is_vpp

    # Gate: must have a contact to dial.
    if not _has_contact(ticket):
        return False, nps, is_vpp

    return True, nps, is_vpp


# --------------------------------------------------------------------------- #
# POST /v1/webhooks/freshdesk                                                   #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — webhook receiver - returns ack envelope only, no customer data
@router.post(
    "/freshdesk",
    response_model=WebhookAck,
    status_code=200,
    summary="Ingest a Freshdesk webhook event",
)
async def receive_freshdesk_webhook(
    event: FreshdeskWebhookEvent,
    body: Annotated[bytes, Depends(verify_freshdesk_signature)],  # signature verified first
    db: Annotated[Any, Depends(get_db)],
) -> WebhookAck:
    """
    Receive and persist a Freshdesk webhook event.

    Auth: HMAC-SHA256 (X-Freshdesk-Signature).  400 if missing/invalid.
    Persist: INSERT into webhook.event (idempotent — ON CONFLICT returns existing event_id).
    Enqueue: if NPS ≤ 3 OR VPP, INSERT into nps.callback_queue (idempotent on feedback_uuid).
    503 if Postgres is unavailable (Freshdesk auto-retries).

    LLD §1.2, §1.3, §1.4
    """
    t0 = time.monotonic()
    rid = request_id_var.get()
    received_at = datetime.now(tz=timezone.utc)

    ticket = event.freshdesk_webhook
    external_id = str(ticket.get("id", "unknown"))

    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    try:
        async with db.transaction():
            # Persist to webhook.event (idempotent)
            row = await db.fetchrow(
                """
                INSERT INTO webhook.event
                    (source, event_type, external_id, received_at, payload, signature, processing_status)
                VALUES ($1, $2, $3, $4, $5::jsonb, $6, 'pending')
                ON CONFLICT (source, event_type, external_id, received_at)
                DO UPDATE SET processing_status = webhook.event.processing_status
                RETURNING event_id, processing_status
                """,
                "freshdesk",
                event.event_type,
                external_id,
                received_at,
                json.dumps(ticket),
                None,  # signature stored Phase 1+
            )
            event_id: int = row["event_id"]

            # Conditionally enqueue into nps.callback_queue
            enqueue, nps_val, is_vpp = _should_enqueue(event)

            # Counter: event persisted
            EVENTS_PERSISTED_TOTAL.inc()

            if enqueue:
                # feedback_uuid = "freshdesk:{ticket_id}:{event_type}" for dedup
                feedback_uuid = f"freshdesk:{external_id}:{event.event_type}"
                customer_phone = (
                    ticket.get("custom_fields", {}).get("cf_customer_phone")
                    or ticket.get("requester_id")  # fallback — will be None
                )
                # INSERT idempotent: ON CONFLICT(feedback_uuid) DO NOTHING
                await db.execute(
                    """
                    INSERT INTO nps.callback_queue
                        (feedback_uuid, request_id, customer_phone, nps, is_vpp,
                         scheduled_at, status)
                    VALUES ($1, $2, $3, $4, $5, NOW(), 'pending')
                    ON CONFLICT (feedback_uuid) DO NOTHING
                    """,
                    feedback_uuid,
                    external_id,
                    str(customer_phone) if customer_phone else None,
                    nps_val,
                    is_vpp,
                )

                # Counters: enqueue by trigger type (nps wins if both set)
                if nps_val is not None and nps_val <= 3:
                    ENQUEUED_TOTAL.labels(trigger="nps").inc()
                elif is_vpp:
                    ENQUEUED_TOTAL.labels(trigger="vpp").inc()

                logger.info(
                    "freshdesk webhook enqueued",
                    extra={
                        "request_id": rid,
                        "event_id": event_id,
                        "external_id": external_id,
                        "nps": nps_val,
                        "is_vpp": is_vpp,
                    },
                )

            # Mark event as processed
            await db.execute(
                """
                UPDATE webhook.event
                   SET processing_status = 'processed',
                       processed_at      = NOW()
                 WHERE event_id = $1
                """,
                event_id,
            )

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "freshdesk webhook DB error",
            extra={
                "request_id": rid,
                "error": str(exc),
                "external_id": external_id,
            },
        )
        REQUESTS_TOTAL.labels(result="500").inc()
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    REQUESTS_TOTAL.labels(result="success").inc()
    logger.info(
        "freshdesk webhook received and persisted",
        extra={
            "request_id": rid,
            "route": "POST /v1/webhooks/freshdesk",
            "status": 200,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "event_id": event_id,
            "event_type": event.event_type,
            "enqueued": enqueue,
        },
    )
    return WebhookAck(event_id=event_id, accepted=True, received_at=received_at)


# --------------------------------------------------------------------------- #
# GET /v1/webhooks/{event_id}                                                   #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — internal-key-gated debug read of raw webhook envelope - service-to-service surface, no tier context exists
@router.get(
    "/{event_id}",
    response_model=WebhookEventDetail,
    summary="Fetch a persisted webhook event envelope",
    dependencies=[Depends(require_internal_key)],
)
async def get_webhook_event(
    event_id: int,
    db: Annotated[Any, Depends(get_db)],
) -> WebhookEventDetail:
    """
    Return the full persisted envelope for *event_id*, including processing_status.

    Auth: X-Internal-Key (internal callers only).
    404 if event_id not found.
    LLD §1.2
    """
    t0 = time.monotonic()
    rid = request_id_var.get()

    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    try:
        row = await db.fetchrow(
            """
            SELECT event_id, source, event_type, external_id, received_at,
                   payload, signature, processing_status, processed_at, error
              FROM webhook.event
             WHERE event_id = $1
            """,
            event_id,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    if row is None:
        raise HTTPException(status_code=404, detail=f"Event {event_id} not found.")

    logger.info(
        "get webhook event",
        extra={
            "request_id": rid,
            "route": f"GET /v1/webhooks/{event_id}",
            "status": 200,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
        },
    )
    return WebhookEventDetail(
        event_id=row["event_id"],
        source=row["source"],
        event_type=row["event_type"],
        external_id=row["external_id"],
        received_at=row["received_at"],
        payload=dict(row["payload"]) if row["payload"] else {},
        signature=row["signature"],
        processing_status=row["processing_status"],
        processed_at=row["processed_at"],
        error=row["error"],
    )
