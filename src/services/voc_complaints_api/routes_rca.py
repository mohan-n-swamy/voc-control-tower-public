"""RCA why-chain read, full-replace, and completion routes (spec 066)."""

from __future__ import annotations

import logging
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field

from src.services.voc_complaints_api.audit import emit_action
from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.services.voc_complaints_api.routes_mutations import actor_identity
from src.services.voc_complaints_api.schemas_mutations import RcaCompleteRequest
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier, require_tier

router = APIRouter(prefix="/v1/voc", tags=["voc_complaints_rca"])
logger = logging.getLogger("voc-complaints-api.rca")

_SERVICE = "voc-complaints-api"

FactorTag = Literal[
    "process",
    "training",
    "people",
    "equipment",
    "communication",
    "external",
    "systemic",
]


class RcaStepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seq: int = Field(..., ge=1, le=7)
    why_question: str = Field(..., min_length=1, max_length=4000)
    answer: str = Field(..., min_length=1, max_length=8000)
    factor_tag: Optional[FactorTag] = None


class RcaPutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[RcaStepRequest] = Field(default_factory=list, max_length=7)


_STEP_SELECT = """
SELECT rca_id, voc_case_id, seq, why_question, answer, factor_tag,
       created_by, created_at, updated_at
  FROM voc_complaints.case_rca
 WHERE voc_case_id = %s
 ORDER BY seq
"""


def _step_dict(row: tuple) -> dict:
    keys = (
        "rca_id",
        "voc_case_id",
        "seq",
        "why_question",
        "answer",
        "factor_tag",
        "created_by",
        "created_at",
        "updated_at",
    )
    return dict(zip(keys, row, strict=True))


def _fetch_steps(cur, voc_case_id: int) -> list[dict]:
    cur.execute(_STEP_SELECT, (voc_case_id,))
    return [_step_dict(row) for row in cur.fetchall()]


def _mask_rca_payload(payload: dict[str, Any], tier: str) -> dict[str, Any]:
    """Scrub embedded PII while preserving the RCA API field names."""
    masked_steps: list[dict[str, Any]] = []
    for step in payload["steps"]:
        prose = mask_pii_for_tier(
            {"text": step["why_question"], "description": step["answer"]},
            tier,
        )
        masked_steps.append({**step, "why_question": prose["text"], "answer": prose["description"]})
    return {**payload, "steps": masked_steps}


def _emit_access_log(*, ctx: AccessContext, voc_case_id: int) -> None:
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                log_access(
                    cur,
                    ctx=ctx,
                    service=_SERVICE,
                    endpoint=f"/v1/voc/case/{voc_case_id}/rca",
                    method="GET",
                    status_code=200,
                    pii_revealed=False,
                    notes=f"case_rca:{voc_case_id}",
                )
            conn.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "access_log_insert_failed",
            extra={"endpoint": "rca", "error": str(exc)[:200]},
        )


def _lock_case(cur, voc_case_id: int) -> tuple[str, object | None]:
    cur.execute(
        """
        SELECT pipeline_status, rca_complete_at
          FROM voc_complaints.case
         WHERE voc_case_id = %s
         FOR UPDATE
        """,
        (voc_case_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"voc_case_id={voc_case_id} not found")
    return str(row[0]), row[1]


# pii-mask: not-applicable — custom _mask_rca_payload scrubs embedded RCA prose
@router.get(
    "/case/{voc_case_id}/rca",
    dependencies=[Depends(require_internal_key)],
)
def get_case_rca(
    voc_case_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_ctx),
) -> dict:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            steps = _fetch_steps(cur, voc_case_id)
    payload = {"voc_case_id": voc_case_id, "steps": steps}
    _emit_access_log(ctx=ctx, voc_case_id=voc_case_id)
    return _mask_rca_payload(payload, ctx.tier)


# pii-mask: not-applicable — custom _mask_rca_payload scrubs embedded RCA prose
@router.put(
    "/case/{voc_case_id}/rca",
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def put_case_rca(
    body: RcaPutRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict:
    actor, actor_role = identity
    seqs = [step.seq for step in body.steps]
    if len(seqs) != len(set(seqs)):
        raise HTTPException(status_code=422, detail="RCA step seq values must be unique.")

    with pg_conn() as conn:
        with conn.transaction():
            cur = conn.cursor()
            pipeline_status, rca_complete_at = _lock_case(cur, voc_case_id)
            if pipeline_status == "closed":
                raise HTTPException(status_code=409, detail="Cannot edit RCA after case closure.")
            if rca_complete_at is not None:
                raise HTTPException(status_code=409, detail="Cannot edit RCA after completion.")

            cur.execute(
                "DELETE FROM voc_complaints.case_rca WHERE voc_case_id = %s",
                (voc_case_id,),
            )
            for step in body.steps:
                cur.execute(
                    """
                    INSERT INTO voc_complaints.case_rca
                        (voc_case_id, seq, why_question, answer, factor_tag, created_by)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        voc_case_id,
                        step.seq,
                        step.why_question,
                        step.answer,
                        step.factor_tag,
                        actor,
                    ),
                )

            emit_action(
                cur,
                voc_case_id=voc_case_id,
                action_type="rca_edited",
                actor=actor,
                actor_role=actor_role,
                to_value={"step_count": len(body.steps)},
            )
            steps = _fetch_steps(cur, voc_case_id)

    payload = {"voc_case_id": voc_case_id, "steps": steps}
    return _mask_rca_payload(payload, actor_role)


# pii-mask: not-applicable — completion acknowledgement contains no RCA prose or customer fields
@router.post(
    "/case/{voc_case_id}/rca-complete",
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def complete_case_rca(
    body: RcaCompleteRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict:
    actor, actor_role = identity
    with pg_conn() as conn:
        with conn.transaction():
            cur = conn.cursor()
            pipeline_status, _ = _lock_case(cur, voc_case_id)
            if pipeline_status == "closed":
                raise HTTPException(status_code=409, detail="Cannot complete RCA after case closure.")

            cur.execute(
                "SELECT seq, factor_tag FROM voc_complaints.case_rca WHERE voc_case_id = %s ORDER BY seq",
                (voc_case_id,),
            )
            rows = cur.fetchall()
            misses: list[str] = []
            if len(rows) < 3:
                misses.append(f"at_least_3_steps_required; found={len(rows)}")
            missing_tags = [str(seq) for seq, factor_tag in rows if not factor_tag]
            if missing_tags:
                misses.append("factor_tag_missing_for_seq=" + ",".join(missing_tags))
            if misses:
                raise HTTPException(
                    status_code=422,
                    detail={"message": "RCA completion requirements not met.", "misses": misses},
                )

            cur.execute(
                """
                UPDATE voc_complaints.case
                   SET rca_complete_at = NOW(),
                       rca_disposition = %s,
                       last_action_at = NOW()
                 WHERE voc_case_id = %s
                RETURNING rca_complete_at
                """,
                (body.disposition, voc_case_id),
            )
            completed_at = cur.fetchone()[0]
            emit_action(
                cur,
                voc_case_id=voc_case_id,
                action_type="rca_completed",
                actor=actor,
                actor_role=actor_role,
                to_value={"disposition": body.disposition},
            )

    return {
        "voc_case_id": voc_case_id,
        "rca_complete_at": completed_at,
        "rca_disposition": body.disposition,
        "step_count": len(rows),
    }


__all__ = ["router"]
