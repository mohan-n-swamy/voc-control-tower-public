"""GET /v1/voc/case/{id}/call-attempts — CDR call history for a VOC case.

Join path: voc_complaints.case.request_id
  → nps.callback_queue.request_id  (gets customer_phone)
  → cdr.import_row.customer_phone  (all calls to that phone)

Returns all attempts (answered + unanswered) ordered chronologically (oldest first).
Enables S2 case page to show call timeline and count.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Path, Query

from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

router = APIRouter(prefix="/v1/voc", tags=["voc_complaints_calls"])
logger = logging.getLogger("voc-complaints-api.calls")

_SERVICE = "voc-complaints-api"


def _emit_access_log(
    *,
    ctx: AccessContext,
    endpoint: str,
    notes: str,
    voc_case_id: int,
    status_code: int = 200,
) -> None:
    """Sync helper — write to BOTH audit sinks, then commit once.

    Sink 1: rbac.access_log  (M24 RBAC access log via log_access)
    Sink 2: audit.pii_access (M18 PII audit log via audit.log_reveal SECURITY DEFINER)

    Both sinks get a row regardless of tier — DPDPA compliance requires logging
    WHO accessed the case AND what tier they had, even for masked (org_viewer)
    reads.  `pii_revealed` on the rbac side distinguishes masked vs. full-reveal.

    Failure is best-effort: log + swallow so the audit insert never blocks the
    response.
    """
    pii_revealed = ctx.tier != "org_viewer"
    reason = f"call-attempts read: case={voc_case_id} tier={ctx.tier}" + (" (pii_masked)" if not pii_revealed else "")
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Sink 1 — rbac.access_log (M24)
                log_access(
                    cur,
                    ctx=ctx,
                    service=_SERVICE,
                    endpoint=endpoint,
                    method="GET",
                    status_code=status_code,
                    pii_revealed=pii_revealed,
                    notes=notes,
                )
                # Sink 2 — audit.pii_access (M18, canonical PII audit).
                # audit.log_reveal() is SECURITY DEFINER (owned by voc_audit);
                # voc_orchestrator role has EXECUTE per mig 062.  Both masked and
                # full-reveal reads are logged — field='customer_phone' identifies
                # the PII surface; accessor_role carries the tier so reviewers can
                # distinguish org_viewer (masked) from voc_agent (full reveal).
                cur.execute(
                    """
                    SELECT audit.log_reveal(
                        %s, %s, %s,
                        NULL, NULL, NULL,
                        %s, NULL, %s
                    )
                    """,
                    (
                        "customer_phone",  # p_field
                        ctx.email,  # p_accessor
                        ctx.tier,  # p_accessor_role
                        f"voc_case_id:{voc_case_id}",  # p_request_id_context
                        reason,  # p_reason
                    ),
                )
            conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "access_log_insert_failed",
            extra={"endpoint": endpoint, "error": str(e)[:200]},
        )


def _fetch_call_attempts(
    voc_case_id: int,
    include_transcript: bool = False,
) -> list[dict[str, Any]]:
    """Fetch call attempts. When include_transcript=True, also surface
    ct.raw_text_redacted + duration_s + transcribed_at so S4 can render
    the agent/customer turn list without a second round-trip.

    raw_text_redacted is the PII-scrubbed transcript fed to the LLM —
    safe to surface to the case page (customer_phone is masked further
    via mask_pii_for_tier on the response shape).
    """
    transcript_cols = ", ct.raw_text_redacted, ct.duration_s, ct.transcribed_at" if include_transcript else ""
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT
                  cr.import_row_id,
                  cr.cdr_call_id,
                  cr.call_started_at,
                  cr.call_status,
                  cr.talk_time_s,
                  cr.agent_name,
                  cr.agent_email,
                  cr.recording_url,
                  cr.customer_phone,
                  ct.transcript_id,
                  cs.summary_text,
                  cs.call_outcome,
                  cs.customer_sentiment,
                  cs.key_issues
                  {transcript_cols}
                FROM voc_complaints.case vc
                JOIN nps.callback_queue cq ON cq.request_id = vc.request_id
                JOIN cdr.import_row cr ON cr.customer_phone = cq.customer_phone
                  AND cr.call_started_at >= vc.received_at
                  AND cr.call_started_at < COALESCE(
                        vc.closed_at,
                        vc.received_at + INTERVAL '30 days'
                      )
                LEFT JOIN cdr.call_transcript ct ON ct.import_row_id = cr.import_row_id
                LEFT JOIN cdr.call_summary_llm cs ON cs.import_row_id = cr.import_row_id
                WHERE vc.voc_case_id = %s
                ORDER BY cr.call_started_at ASC NULLS LAST
                """,
                (voc_case_id,),
            )
            cols = [d.name for d in cur.description]
            rows = cur.fetchall()
    return [
        {c: (v.isoformat() if hasattr(v, "isoformat") else v) for c, v in zip(cols, row, strict=False)} for row in rows
    ]


@router.get(
    "/case/{voc_case_id}/call-attempts",
    summary="CDR call attempts (answered + unanswered) for a VOC case",
    dependencies=[Depends(require_internal_key)],
)
async def case_call_attempts(
    voc_case_id: int = Path(..., ge=1),
    include_transcript: bool = Query(
        False,
        description=(
            "When true, response includes raw_text_redacted + duration_s + "
            "transcribed_at per attempt. Frontend S4 case page uses this to "
            "render agent/customer turns without a second fetch."
        ),
    ),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    import asyncio

    attempts = await asyncio.to_thread(_fetch_call_attempts, voc_case_id, include_transcript)
    answered = [a for a in attempts if a.get("call_status") == "Answered"]
    logger.info(
        "call_attempts_fetched",
        extra={
            "voc_case_id": voc_case_id,
            "total": len(attempts),
            "answered": len(answered),
            "include_transcript": include_transcript,
        },
    )
    payload: dict[str, Any] = {
        "voc_case_id": voc_case_id,
        "total_attempts": len(attempts),
        "answered_count": len(answered),
        "attempts": attempts,
    }
    await asyncio.to_thread(
        _emit_access_log,
        ctx=ctx,
        endpoint=f"/v1/voc/case/{voc_case_id}/call-attempts",
        notes=f"cdr.call_attempts:{voc_case_id}",
        voc_case_id=voc_case_id,
    )
    # M24 RBAC — customer_phone in cdr.import_row is full E.164; mask for
    # org_viewer. voc_agent / stakeholder see the raw number unchanged.
    return mask_pii_for_tier(payload, ctx.tier)
