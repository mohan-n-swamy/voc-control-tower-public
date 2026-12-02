"""Atomic, ledger-authoritative writeback for asynchronous case dossiers."""

from __future__ import annotations

import hmac
import os
import re
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, HTTPException, Path
from fastapi.responses import JSONResponse
from prometheus_client import Counter
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.lib.dossier_revision import dossier_custom_id
from src.services.voc_complaints_api.audit import emit_action_idempotent
from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/v1/voc", tags=["voc_complaints_dossier"])

_CUSTOM_ID_RE = re.compile(r"^case-(?P<case_id>[0-9]+)-(?P<revision>[0-9a-f]{16})-a(?P<attempt>[1-3])$")
_RESULTS = Counter(
    "voc_dossier_mutation_total",
    "Atomic dossier mutation outcomes",
    ["outcome"],
)


class DossierSynthesisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    custom_id: str = Field(..., max_length=80)
    summary: str = Field(..., min_length=40, max_length=1200)
    llm_model: str = Field(..., min_length=1, max_length=200)
    llm_cost_usd_total: Decimal = Field(..., ge=Decimal("0"), le=Decimal("50"))

    @field_validator("summary", "llm_model", mode="before")
    @classmethod
    def _strip_text(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("summary", "llm_model")
    @classmethod
    def _reject_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("must not contain NUL")
        return value


def require_dossier_worker_key(
    x_dossier_key: str | None = Header(default=None, alias="X-Dossier-Key"),
) -> None:
    expected = os.environ.get("VOC_CT_DOSSIER_API_KEY", "")
    if not expected:
        raise HTTPException(status_code=503, detail="dossier worker credential is not configured")
    if not x_dossier_key or not hmac.compare_digest(x_dossier_key, expected):
        raise HTTPException(status_code=403, detail="invalid dossier worker credential")


def _terminal_response(detail: str) -> JSONResponse:
    _RESULTS.labels(outcome="rejected").inc()
    return JSONResponse(status_code=409, content={"detail": detail})


# pii-mask: not-applicable — internal worker mutation returns status and timestamp only
@router.post(
    "/case/{voc_case_id}/dossier-synthesis",
    dependencies=[Depends(require_internal_key), Depends(require_dossier_worker_key)],
)
def write_case_dossier(
    body: DossierSynthesisRequest,
    voc_case_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_ctx),
):
    if ctx.email != "voc-complaints-api-internal":
        raise HTTPException(status_code=403, detail="dossier synthesis is internal-service only")

    match = _CUSTOM_ID_RE.fullmatch(body.custom_id)
    if match is None or int(match.group("case_id")) != voc_case_id:
        raise HTTPException(status_code=422, detail="custom_id does not match case path")

    response: dict | JSONResponse
    with pg_conn() as conn:
        with conn.transaction():
            cur = conn.cursor()
            cur.execute(
                """
                SELECT custom_id, voc_case_id, revision_hash, attempt_no, batch_ref,
                       selected_last_action_at, selected_last_human_edit_at, status
                  FROM voc_complaints.dossier_batch_item
                 WHERE custom_id = %s
                 FOR UPDATE
                """,
                (body.custom_id,),
            )
            ledger = cur.fetchone()
            if ledger is None:
                raise HTTPException(status_code=404, detail="dossier batch item not found")

            (
                _,
                ledger_case_id,
                revision_hash,
                attempt_no,
                _batch_ref,
                selected_last_action_at,
                selected_last_human_edit_at,
                status,
            ) = ledger
            if int(ledger_case_id) != voc_case_id:
                raise HTTPException(status_code=409, detail="dossier batch item belongs to another case")

            expected_custom_id = dossier_custom_id(
                voc_case_id,
                selected_last_action_at,
                selected_last_human_edit_at,
                int(attempt_no),
            )
            if (
                body.custom_id != expected_custom_id
                or revision_hash != match.group("revision")
                or int(attempt_no) != int(match.group("attempt"))
            ):
                raise HTTPException(status_code=409, detail="dossier batch item revision mismatch")

            if status == "applied":
                _RESULTS.labels(outcome="already_applied").inc()
                return {"status": "already_applied"}
            if status == "planned":
                return _terminal_response("dossier batch item was not submitted")
            if status in {"stale", "failed"}:
                return _terminal_response(f"dossier batch item is terminal: {status}")
            if status != "submitted":
                raise HTTPException(status_code=409, detail=f"unsupported dossier status: {status}")

            cur.execute(
                """
                SELECT last_action_at, last_human_edit_at, summary,
                       llm_model, llm_cost_usd_total,
                       last_action_at IS NOT DISTINCT FROM %s AS action_matches,
                       last_human_edit_at IS NOT DISTINCT FROM %s AS human_matches
                  FROM voc_complaints.case
                 WHERE voc_case_id = %s
                 FOR UPDATE
                """,
                (
                    selected_last_action_at,
                    selected_last_human_edit_at,
                    voc_case_id,
                ),
            )
            case = cur.fetchone()
            if case is None:
                raise HTTPException(status_code=404, detail=f"voc_case_id={voc_case_id} not found")

            _, _, old_summary, old_model, old_cost, action_matches, human_matches = case
            logical_event_id = f"case-{voc_case_id}-{revision_hash}"
            cur.execute(
                """
                SELECT action_id
                  FROM voc_complaints.case_action
                 WHERE voc_case_id = %s
                   AND action_type = 'dossier_synthesized'
                   AND external_event_id = %s
                 LIMIT 1
                """,
                (voc_case_id, logical_event_id),
            )
            if cur.fetchone() is not None:
                cur.execute(
                    """
                    UPDATE voc_complaints.dossier_batch_item
                       SET status = 'applied', error_text = NULL, updated_at = NOW()
                     WHERE custom_id = %s
                    """,
                    (body.custom_id,),
                )
                _RESULTS.labels(outcome="already_applied").inc()
                return {"status": "already_applied"}

            stale_reason: str | None = None
            if selected_last_human_edit_at is not None:
                stale_reason = "human-owned summary"
            elif not action_matches or not human_matches:
                stale_reason = "stale dossier result"

            if stale_reason is not None:
                cur.execute(
                    """
                    UPDATE voc_complaints.dossier_batch_item
                       SET status = 'stale', error_text = %s,
                           actual_cost_usd = %s, updated_at = NOW()
                     WHERE custom_id = %s
                    """,
                    (stale_reason, body.llm_cost_usd_total, body.custom_id),
                )
                response = _terminal_response(stale_reason)
            else:
                cur.execute(
                    """
                    UPDATE voc_complaints.case
                       SET summary = %s,
                           llm_model = %s,
                           llm_cost_usd_total = %s,
                           dossier_synthesized_at = NOW()
                     WHERE voc_case_id = %s
                    RETURNING dossier_synthesized_at
                    """,
                    (
                        body.summary,
                        body.llm_model,
                        body.llm_cost_usd_total,
                        voc_case_id,
                    ),
                )
                updated = cur.fetchone()
                if updated is None:
                    raise RuntimeError("dossier case update returned no timestamp")
                synthesized_at = updated[0]

                action_id = emit_action_idempotent(
                    cur,
                    voc_case_id=voc_case_id,
                    action_type="dossier_synthesized",
                    actor="dossier_synth",
                    actor_role="system",
                    from_value={
                        "summary": old_summary,
                        "llm_model": old_model,
                        "llm_cost_usd_total": old_cost,
                    },
                    to_value={
                        "summary": body.summary,
                        "llm_model": body.llm_model,
                        "llm_cost_usd_total": str(body.llm_cost_usd_total),
                        "dossier_synthesized_at": synthesized_at,
                    },
                    external_event_id=logical_event_id,
                    external_source="dossier_synth",
                )
                if action_id is None:
                    raise RuntimeError("dossier audit conflict after idempotency pre-check")

                cur.execute(
                    """
                    UPDATE voc_complaints.dossier_batch_item
                       SET status = 'applied', actual_cost_usd = %s,
                           error_text = NULL, updated_at = NOW()
                     WHERE custom_id = %s
                    """,
                    (body.llm_cost_usd_total, body.custom_id),
                )
                _RESULTS.labels(outcome="applied").inc()
                response = {
                    "status": "applied",
                    "dossier_synthesized_at": synthesized_at,
                }

    return response


__all__ = [
    "DossierSynthesisRequest",
    "require_dossier_worker_key",
    "router",
    "write_case_dossier",
]
