"""
Draw drill-down route for specialist-360-api.

GET /v1/draw/{request_id} — full drill-down for one request_id.

request_id is the canonical join spine per plan §7.  This endpoint
fans out from one request_id to: specialist.scorecard + specialist.master +
voc.complaint (count) + nps.extraction.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.ctx import get_ctx
from src.services.specialist_360_api.deps import get_db
from src.services.specialist_360_api.models import DrawDrillDown
from src.shared.auth_gate import AccessContext, mask_pii_for_tier

router = APIRouter(tags=["draw"])


@router.get(
    "/v1/draw/{request_id}",
    response_model=DrawDrillDown,
    summary="Full drill-down for one request_id (scorecard + patient + NPS + VOC complaints)",
    dependencies=[Depends(verify_internal_key)],
)
async def get_draw_drilldown(
    request_id: str,
    conn: Any = Depends(get_db),
    ctx: AccessContext = Depends(get_ctx),
) -> DrawDrillDown:
    """
    Fan out from request_id to all linked tables.

    Returns the most-recent scorecard row when multiple FieldSpecialist served the
    same request_id (reassignment case).  Full FieldSpecialist list accessible via
    GET /v1/specialist/_search?request_id=<id>.

    patient_number (raw phone) is masked via mask_pii_for_tier — fixed
    manufacturing-doctrine audit finding F3 (was fully unmasked for any
    caller with a valid X-Internal-Key). patient_name stays unmasked — same
    deliberate exclusion as customer_name (auth_gate.py, locked 2026-05-19).
    """
    # Primary scorecard row (most recent by sync timestamp for the request)
    scorecard_row = await conn.fetchrow(
        """
        SELECT s.request_id, s.specialist_id, s.patient_name, s.patient_number,
               s.scheduled_at, s.arrived_time, s.vpp_pain_flag, s.vpp_scale_value,
               e.name_canonical AS specialist_name, e.hub_name AS specialist_hub
        FROM specialist.scorecard s
        LEFT JOIN specialist.master e ON e.specialist_id = s.specialist_id
        WHERE s.request_id = $1
          AND s.deleted_at_sf IS NULL
        ORDER BY s.sync_updated_at DESC
        LIMIT 1
        """,
        request_id,
    )

    if scorecard_row is None:
        raise HTTPException(
            status_code=404,
            detail=f"request_id '{request_id}' not found in specialist.scorecard.",
        )

    # NPS row — join callback_queue (has nps + request_id) to extraction (has summary
    # + customer_quote). nps.extraction does NOT have nps_score or nps_comment columns
    # directly (verified 2026-05-12 against db/migrations/004_nps_schema.sql:113-146).
    # nps_score lives on callback_queue.nps; closest "comment" is extraction.customer_quote
    # (verbatim NPS quote) — extraction.summary is the LLM-paraphrased version.
    nps_row = await conn.fetchrow(
        """
        SELECT cq.nps AS nps_score,
               COALESCE(e.customer_quote, e.summary) AS nps_comment
        FROM nps.callback_queue cq
        LEFT JOIN nps.extraction e ON e.queue_id = cq.queue_id
        WHERE cq.request_id = $1
        ORDER BY cq.inserted_at DESC
        LIMIT 1
        """,
        request_id,
    )

    # VOC complaint count (source #1 per plan §3 — case-source clarification)
    voc_count_row = await conn.fetchrow(
        """
        SELECT COUNT(*) AS n
        FROM voc.complaint
        WHERE request_id = $1
        """,
        request_id,
    )
    voc_count = voc_count_row["n"] if voc_count_row else 0

    row = dict(scorecard_row)
    result = DrawDrillDown(
        request_id=row["request_id"],
        specialist_id=row.get("specialist_id"),
        patient_name=row.get("patient_name"),
        patient_number=row.get("patient_number"),
        scheduled_at=row.get("scheduled_at"),
        arrived_time=row.get("arrived_time"),
        vpp_pain_flag=row.get("vpp_pain_flag"),
        vpp_scale_value=row.get("vpp_scale_value"),
        nps_score=nps_row["nps_score"] if nps_row else None,
        nps_comment=nps_row["nps_comment"] if nps_row else None,
        voc_complaint_count=voc_count,
        specialist_name=row.get("specialist_name"),
        specialist_hub=row.get("specialist_hub"),
    )
    # F3 fix — patient_number is a raw phone number; mask it regardless of
    # tier (auth_gate.py 2026-05-18 semantics). patient_name stays unmasked,
    # same deliberate exclusion as customer_name.
    return mask_pii_for_tier(result.model_dump(mode="json"), ctx.tier)
