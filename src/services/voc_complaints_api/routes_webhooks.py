"""voc_complaints_api inbound (signed) webhooks — M16 Phase 1c.

Currently one endpoint:
  - POST /v1/voc/webhook/capa-completed  (auth: HMAC-SHA256 shared secret)

The CAPA Wizard service POSTs here when a CAPA round-trip is done. The
endpoint:
  1) verifies HMAC signature (constant-time) on the raw body,
  2) parses the JSON body via Pydantic (extra='forbid'),
  3) looks up the case by `capa_handoff_id` under SELECT ... FOR UPDATE,
  4) is idempotent: re-call with the same `capa_handoff_id` returns
     200 with status='already_completed' and emits no second action row,
  5) on first completion, updates the case + emits one
     `case_action(capa_completed)` row in the SAME transaction.

The audit-row idempotency belt is `emit_action_idempotent` —
`UNIQUE (voc_case_id, action_type, external_event_id)
 WHERE external_event_id IS NOT NULL` (mig 076 line 218) makes
re-INSERTs a no-op on the DB side as well.

X-Internal-Key is NOT used — CAPA Wizard sits outside the internal
API-key trust zone. HMAC shared secret in `CAPA_WEBHOOK_HMAC_SECRET`.

Spec: docs/plans/m16-voc-complaints-stage1.md §7 line 512 + §7.1a.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from prometheus_client import Counter, Histogram
from pydantic import ValidationError

from src.services.voc_complaints_api.audit import emit_action_idempotent
from src.services.voc_complaints_api.deps import pg_conn
from src.services.voc_complaints_api.hmac_verify import verify_capa_signature
from src.services.voc_complaints_api.schemas_webhooks import (
    CapaCompletedWebhookBody,
)

router = APIRouter(prefix="/v1/voc/webhook", tags=["voc_complaints_webhooks"])
logger = logging.getLogger("voc-complaints-api.webhooks")


# --------------------------------------------------------------------------- #
# Metrics                                                                       #
# --------------------------------------------------------------------------- #

WEBHOOK_COUNTER = Counter(
    "voc_complaints_api_webhook_requests_total",
    "Webhook request count by endpoint + status",
    ["endpoint", "status"],
)

WEBHOOK_LATENCY = Histogram(
    "voc_complaints_api_webhook_latency_seconds",
    "Webhook latency seconds by endpoint",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


def _record(endpoint: str, status: str) -> None:
    WEBHOOK_COUNTER.labels(endpoint=endpoint, status=status).inc()


# --------------------------------------------------------------------------- #
# POST /capa-completed                                                          #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — webhook receiver - returns ack only, no data payload
@router.post(
    "/capa-completed",
    summary="Inbound webhook from CAPA Wizard when CAPA round-trip is done",
)
async def capa_completed(request: Request) -> dict[str, Any]:
    """HMAC-signed inbound webhook from the CAPA Wizard.

    Auth: header `X-CAPA-Signature: sha256=<hex>` verified over raw body
    bytes using `CAPA_WEBHOOK_HMAC_SECRET`. Constant-time compare.

    Idempotent: same `capa_handoff_id` re-posted returns 200 with
    `status='already_completed'` and no second action row inserted.
    """
    with WEBHOOK_LATENCY.labels(endpoint="capa_completed").time():
        # 1) Read raw body BEFORE any parsing — HMAC must see byte-perfect input.
        body_bytes = await request.body()

        # 2) Verify HMAC signature (constant-time). Header may be absent.
        signature = request.headers.get("X-CAPA-Signature")
        if not verify_capa_signature(body_bytes, signature):
            _record("capa_completed", "401")
            raise HTTPException(
                status_code=401,
                detail="invalid or missing X-CAPA-Signature",
            )

        # 3) Parse + validate body. Pydantic 422 surfaces unknown keys
        #    (extra='forbid' catches CAPA Wizard schema drift early).
        try:
            payload = json.loads(body_bytes.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            _record("capa_completed", "422")
            raise HTTPException(
                status_code=422,
                detail="body must be valid UTF-8 JSON",
            )

        try:
            body = CapaCompletedWebhookBody.model_validate(payload)
        except ValidationError as ve:
            _record("capa_completed", "422")
            raise HTTPException(status_code=422, detail=ve.errors())

        # 4) DB lookup + update + audit emit — all in one TX.
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()

                    # Lock the case row by natural key. Selects current
                    # capa_completed_at so we can short-circuit idempotently.
                    cur.execute(
                        """
                        SELECT voc_case_id, capa_completed_at
                          FROM voc_complaints.case
                         WHERE capa_handoff_id = %s
                         FOR UPDATE
                        """,
                        (body.capa_handoff_id,),
                    )
                    row = cur.fetchone()
                    if row is None:
                        _record("capa_completed", "404")
                        raise HTTPException(
                            status_code=404,
                            detail=(f"no case with capa_handoff_id=" f"{body.capa_handoff_id!r}"),
                        )

                    voc_case_id: int = int(row[0])
                    existing_completed_at = row[1]

                    # 5) Idempotent fast-path: already completed → return 200.
                    if existing_completed_at is not None:
                        _record("capa_completed", "200_already")
                        return {
                            "status": "already_completed",
                            "voc_case_id": voc_case_id,
                            "capa_completed_at": existing_completed_at.isoformat()
                            if hasattr(existing_completed_at, "isoformat")
                            else str(existing_completed_at),
                        }

                    # 6) First completion: UPDATE case + emit one audit row.
                    cur.execute(
                        """
                        UPDATE voc_complaints.case
                           SET capa_completed_at = %s,
                               capa_summary = %s,
                               last_action_at = NOW()
                         WHERE voc_case_id = %s
                        """,
                        (
                            body.capa_completed_at,
                            body.capa_summary,
                            voc_case_id,
                        ),
                    )

                    # Notes capped at 500 chars for audit-row hygiene; full
                    # summary lives on the case row.
                    notes = body.capa_summary[:500]

                    emit_action_idempotent(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="capa_completed",
                        actor="capa_wizard",
                        actor_role="system",
                        to_value={
                            "capa_handoff_id": body.capa_handoff_id,
                            "capa_outcome_url": body.capa_outcome_url,
                        },
                        notes=notes,
                        external_event_id=body.capa_handoff_id,
                        external_source="capa_wizard",
                    )
            except HTTPException:
                # Already counted above — re-raise to let FastAPI translate.
                raise
            except Exception:
                _record("capa_completed", "5xx")
                logger.exception("capa-completed webhook failed")
                raise

        _record("capa_completed", "200")
        return {
            "status": "completed",
            "voc_case_id": voc_case_id,
            "capa_completed_at": body.capa_completed_at.isoformat(),
        }


__all__ = ["router"]
