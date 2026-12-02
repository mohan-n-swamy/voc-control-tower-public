"""
case-summary-api route handlers.

Per docs/plans/case-summary-synthesis.md (decisions A-F locked 2026-05-09).

Routes:
  POST /v1/case-summary/{case_id}/synthesize          — legacy (nps queue-id keyed)
  GET  /v1/case-summary/{case_id}                     — read latest synthesis
  PATCH /v1/case-summary/{case_id}                    — associate edits → new version
  POST /v1/case-summary/voc-case/{voc_case_id}/synthesize
                                                       — M16 bridge synthesize (ad-hoc).
                                                         Per docs/plans/voc-summary-m16-integration.md.
                                                         Returns synthesis but does NOT persist —
                                                         worker handles persistence via M16 PATCH.

All routes gated by X-Internal-Key.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from src.lib.case_summary_synthesizer import (
    fallback_from_extraction,
    gather_inputs,
    gather_inputs_from_voc_case,
    synthesize,
)
from src.services.case_summary_api.deps import (
    build_anthropic_client,
    get_ctx,
    pg_conn,
    require_internal_key,
)
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

# Service id stamped into rbac.access_log.service.
_SERVICE = "case-summary-api"


def _emit_access_log(
    *,
    ctx: AccessContext,
    endpoint: str,
    method: str,
    notes: str,
    status_code: int = 200,
) -> None:
    """Open a short-lived pg_conn, INSERT one access_log row, commit.
    Best-effort: failure logs + swallows so audit gap doesn't 500 the
    main response (M24 RBAC sibling-DNA pattern from voc_complaints_api).
    """
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                log_access(
                    cur,
                    ctx=ctx,
                    service=_SERVICE,
                    endpoint=endpoint,
                    method=method,
                    status_code=status_code,
                    pii_revealed=(ctx.tier != "org_viewer"),
                    notes=notes,
                )
            conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "access_log_insert_failed",
            extra={"endpoint": endpoint, "error": str(e)[:200]},
        )


from src.services.case_summary_api.metrics import (
    COST_USD_TOTAL,
    EDIT_TOTAL,
    GET_TOTAL,
    SYNTHESIZE_LATENCY,
    SYNTHESIZE_TOTAL,
    TOKENS_IN_TOTAL,
    TOKENS_OUT_TOTAL,
    VOC_CASE_SYNTHESIZE_TOTAL,
)
from src.shared.case_summary_schema import (
    CaseSummaryEditRequest,
    CaseSummaryRecord,
    CaseSummaryResponse,
    CaseSummarySynthesizeRequest,
)
from src.shared.middleware import request_id_var

logger = logging.getLogger("case-summary-api")

router = APIRouter(
    prefix="/v1",
    tags=["case-summary"],
    dependencies=[Depends(require_internal_key)],
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _record_to_response(
    record: dict[str, Any],
    tier: str = "voc_agent",
) -> CaseSummaryResponse:
    """Convert a workbench.case_summary row dict → API response shape.

    PII guard 2026-05-15: org_viewer callers get synthesis_text scrubbed
    (LLM narrative can regurgitate phone/email lifted from raw inputs).
    voc_agent / stakeholder pass through unchanged. tier defaults to
    'voc_agent' so internal helpers that build a record locally and don't
    pipe through HTTP (worker bridge, fallback path) keep raw text.
    """
    masked = mask_pii_for_tier(record, tier)
    return CaseSummaryResponse(
        case_id=masked["case_id"],
        version=masked["version"],
        synthesis_action=masked["synthesis_action"],
        synthesis_text=masked["synthesis_text"],
        synthesis_confidence=masked["synthesis_confidence"],
        synthesis_severity=masked.get("synthesis_severity"),
        voc_category=masked.get("voc_category"),
        voc_subcategory=masked.get("voc_subcategory"),
        is_llm_generated=masked["is_llm_generated"],
        edited_by=masked["edited_by"],
        edited_at=masked["edited_at"],
        llm_model=masked.get("llm_model"),
        cost_usd=masked.get("cost_usd"),
        diff_summary=masked.get("diff_summary"),
    )


def _read_current(conn, case_id: int) -> Optional[dict[str, Any]]:
    """Read latest version from workbench.case_summary_current view."""
    cur = conn.cursor()
    cur.execute(
        "SELECT case_summary_id, case_id, version, synthesis_text, synthesis_action, "
        "synthesis_confidence, synthesis_severity, voc_category, voc_subcategory, "
        "is_llm_generated, edited_by, edited_at, llm_model, cost_usd, diff_summary, extra "
        "FROM workbench.case_summary_current WHERE case_id = %s",
        (case_id,),
    )
    row = cur.fetchone()
    if not row:
        return None
    return {
        "case_summary_id": row[0],
        "case_id": row[1],
        "version": row[2],
        "synthesis_text": row[3],
        "synthesis_action": row[4],
        "synthesis_confidence": row[5],
        "synthesis_severity": row[6],
        "voc_category": row[7],
        "voc_subcategory": row[8],
        "is_llm_generated": row[9],
        "edited_by": row[10],
        "edited_at": row[11],
        "llm_model": row[12],
        "cost_usd": float(row[13]) if row[13] is not None else None,
        "diff_summary": row[14],
        "extra": row[15] or {},
    }


def _next_version(conn, case_id: int) -> int:
    """Compute next version number (max+1) for case_id."""
    cur = conn.cursor()
    cur.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 FROM workbench.case_summary " "WHERE case_id = %s",
        (case_id,),
    )
    row = cur.fetchone()
    return int(row[0]) if row else 1


def _insert_record(conn, rec: CaseSummaryRecord) -> int:
    """INSERT one CaseSummaryRecord → returns case_summary_id."""
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO workbench.case_summary (
            case_id, version, synthesis_text, synthesis_action,
            synthesis_confidence, synthesis_severity,
            voc_category, voc_subcategory,
            is_llm_generated, edited_by, edited_at,
            llm_model, tokens_in, tokens_out,
            cache_read_tokens, cache_write_tokens, cost_usd,
            diff_summary, extra
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s, %s
        ) RETURNING case_summary_id
        """,
        (
            rec.case_id,
            rec.version,
            rec.synthesis_text,
            rec.synthesis_action,
            rec.synthesis_confidence,
            rec.synthesis_severity,
            rec.voc_category,
            rec.voc_subcategory,
            rec.is_llm_generated,
            rec.edited_by,
            rec.edited_at,
            rec.llm_model,
            rec.tokens_in,
            rec.tokens_out,
            rec.cache_read_tokens,
            rec.cache_write_tokens,
            rec.cost_usd,
            rec.diff_summary,
            json.dumps(rec.extra, default=str),
        ),
    )
    new_id = cur.fetchone()[0]
    conn.commit()
    return new_id


def _emit_telemetry(rec: CaseSummaryRecord, status: str) -> None:
    """Update Prometheus counters (best-effort; don't fail the request)."""
    try:
        SYNTHESIZE_TOTAL.labels(status=status).inc()
        if rec.cost_usd:
            COST_USD_TOTAL.inc(rec.cost_usd)
        if rec.tokens_in:
            base_in = max(0, rec.tokens_in - (rec.cache_read_tokens or 0) - (rec.cache_write_tokens or 0))
            TOKENS_IN_TOTAL.labels(token_type="base").inc(base_in)  # noqa: S106 — Prometheus label value, not a credential
        if rec.cache_read_tokens:
            TOKENS_IN_TOTAL.labels(token_type="cache_read").inc(rec.cache_read_tokens)  # noqa: S106 — Prometheus label value, not a credential
        if rec.cache_write_tokens:
            TOKENS_IN_TOTAL.labels(token_type="cache_write").inc(rec.cache_write_tokens)  # noqa: S106 — Prometheus label value, not a credential
        if rec.tokens_out:
            TOKENS_OUT_TOTAL.inc(rec.tokens_out)
    except Exception as e:  # noqa: BLE001
        logger.warning("metrics_emit_failed: %s", str(e)[:200])


# ---------------------------------------------------------------------------
# POST /v1/case-summary/{case_id}/synthesize
# ---------------------------------------------------------------------------


# pii-mask: not-applicable — masking applied inside _record_to_response(tier=ctx.tier) helper
@router.post(
    "/case-summary/{case_id}/synthesize",
    response_model=CaseSummaryResponse,
    summary="Generate new case summary synthesis (LLM call)",
)
def synthesize_endpoint(
    case_id: int,
    body: CaseSummarySynthesizeRequest = CaseSummarySynthesizeRequest(),  # noqa: B008 — empty-body default, FastAPI idiom
    ctx: AccessContext = Depends(get_ctx),
) -> CaseSummaryResponse:
    """Synthesize a case summary via Sonnet 4.6 + extended thinking.

    Idempotency: if a current synthesis exists and force_resynthesize=False,
    returns the existing one (HTTP 200). Otherwise generates v(N+1).

    Falls back to extraction-based degraded record if Sonnet errors.
    """
    t0 = time.monotonic()
    rid = request_id_var.get()
    logger.info("synthesize_start", extra={"request_id": rid, "case_id": case_id})

    with pg_conn() as conn:
        # Idempotency check
        existing = _read_current(conn, case_id)
        if existing and not body.force_resynthesize:
            logger.info(
                "synthesize_idempotent_hit",
                extra={"request_id": rid, "case_id": case_id, "version": existing["version"]},
            )
            _emit_access_log(
                ctx=ctx,
                endpoint=f"/v1/case-summary/{case_id}/synthesize",
                method="POST",
                notes=f"case_summary.synthesize:{case_id}:idempotent",
            )
            return _record_to_response(existing, tier=ctx.tier)

        # Gather inputs (pure read — outside the LLM-call try so input errors
        # surface cleanly as 4xx rather than blamed on Sonnet)
        try:
            inputs = gather_inputs(case_id, conn)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))

        next_v = _next_version(conn, case_id)

        # Build Anthropic client + synthesize (with fallback on error)
        try:
            client = build_anthropic_client()
            rec = synthesize(inputs, client, version=next_v)
            status_label = "ok"
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "synthesize_llm_error_falling_back",
                extra={"request_id": rid, "case_id": case_id, "error": str(e)[:300]},
            )
            fb = fallback_from_extraction(inputs, version=next_v)
            if fb is None:
                # No extraction → no fallback path → bubble up
                SYNTHESIZE_TOTAL.labels(status="error").inc()
                raise HTTPException(
                    status_code=502,
                    detail=f"Sonnet failed and no extraction available for fallback: {str(e)[:200]}",
                )
            rec = fb
            status_label = "fallback"

        # INSERT
        new_id = _insert_record(conn, rec)
        rec.case_summary_id = new_id

        # Telemetry
        _emit_telemetry(rec, status_label)
        SYNTHESIZE_LATENCY.observe(time.monotonic() - t0)

        logger.info(
            "synthesize_ok",
            extra={
                "request_id": rid,
                "case_id": case_id,
                "version": next_v,
                "case_summary_id": new_id,
                "status": status_label,
                "cost_usd": rec.cost_usd,
                "duration_ms": round((time.monotonic() - t0) * 1000, 1),
            },
        )

        _emit_access_log(
            ctx=ctx,
            endpoint=f"/v1/case-summary/{case_id}/synthesize",
            method="POST",
            notes=f"case_summary.synthesize:{case_id}",
        )
        return _record_to_response(
            {
                "case_id": rec.case_id,
                "version": rec.version,
                "synthesis_text": rec.synthesis_text,
                "synthesis_action": rec.synthesis_action,
                "synthesis_confidence": rec.synthesis_confidence,
                "synthesis_severity": rec.synthesis_severity,
                "voc_category": rec.voc_category,
                "voc_subcategory": rec.voc_subcategory,
                "is_llm_generated": rec.is_llm_generated,
                "edited_by": rec.edited_by,
                "edited_at": rec.edited_at,
                "llm_model": rec.llm_model,
                "cost_usd": rec.cost_usd,
                "diff_summary": rec.diff_summary,
            },
            tier=ctx.tier,
        )


# ---------------------------------------------------------------------------
# GET /v1/case-summary/{case_id}
# ---------------------------------------------------------------------------


# pii-mask: not-applicable — masking applied inside _record_to_response(tier=ctx.tier) helper
@router.get(
    "/case-summary/{case_id}",
    response_model=CaseSummaryResponse,
    summary="Read current case summary (latest version)",
)
def get_endpoint(
    case_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> CaseSummaryResponse:
    """Return the latest version of the case summary for case_id.

    404 if no synthesis exists. Caller can POST /synthesize to generate.
    """
    with pg_conn() as conn:
        existing = _read_current(conn, case_id)
        if not existing:
            GET_TOTAL.labels(cache_status="miss").inc()
            raise HTTPException(
                status_code=404,
                detail=f"No case_summary for case_id {case_id} — POST /synthesize first",
            )
        GET_TOTAL.labels(cache_status="hit").inc()
        _emit_access_log(
            ctx=ctx,
            endpoint=f"/v1/case-summary/{case_id}",
            method="GET",
            notes=f"case_summary.read:{existing.get('case_summary_id', case_id)}",
        )
        return _record_to_response(existing, tier=ctx.tier)


# ---------------------------------------------------------------------------
# PATCH /v1/case-summary/{case_id}
# ---------------------------------------------------------------------------


# pii-mask: not-applicable — masking applied inside _record_to_response(tier=ctx.tier) helper
@router.patch(
    "/case-summary/{case_id}",
    response_model=CaseSummaryResponse,
    summary="Associate edit — appends a new version with the edit",
)
def edit_endpoint(
    case_id: int,
    body: CaseSummaryEditRequest,
    ctx: AccessContext = Depends(get_ctx),
) -> CaseSummaryResponse:
    """Append a new version with the associate's edits.

    Computes diff_summary by comparing against current. is_llm_generated=False.
    edited_by must be the associate's email — caller (UI) sends in body.

    NOTE v0: edited_by is read from the request body's edit_reason field
    if it contains an email pattern; otherwise hardcoded 'system:edit'.
    Phase 1: extract from JWT claim.
    """
    rid = request_id_var.get()

    with pg_conn() as conn:
        existing = _read_current(conn, case_id)
        if not existing:
            raise HTTPException(
                status_code=404,
                detail=f"Cannot edit — no case_summary for case_id {case_id}",
            )

        next_v = existing["version"] + 1

        # Compute a basic diff_summary
        diff_parts = []
        if body.synthesis_action != existing["synthesis_action"]:
            diff_parts.append(f"action: '{existing['synthesis_action'][:60]}' → '{body.synthesis_action[:60]}'")
        if body.synthesis_text != existing["synthesis_text"]:
            old_len = len(existing["synthesis_text"])
            new_len = len(body.synthesis_text)
            diff_parts.append(f"text: {old_len}c → {new_len}c")
        if body.voc_category and body.voc_category != existing.get("voc_category"):
            diff_parts.append(f"voc_category: '{existing.get('voc_category')}' → '{body.voc_category}'")
        if body.voc_subcategory and body.voc_subcategory != existing.get("voc_subcategory"):
            diff_parts.append(f"voc_subcategory: '{existing.get('voc_subcategory')}' → '{body.voc_subcategory}'")
        diff_summary = " · ".join(diff_parts) if diff_parts else "no-op edit"

        # edited_by extraction (v0 hack — until JWT-based auth lands):
        # If edit_reason contains "Reassigned to <email@ops.example.org>" OR
        # starts with "by:<email>:", treat that email as the new edited_by.
        # Otherwise fall back to "associate".
        import re as _re

        edited_by_val = "associate"
        if body.edit_reason:
            m = _re.search(
                r"(?:Reassigned to|by:)\s*([A-Za-z0-9._%+-]+@ops\.example\.org)",
                body.edit_reason,
            )
            if m:
                edited_by_val = m.group(1).lower()

        rec = CaseSummaryRecord(
            case_id=case_id,
            version=next_v,
            synthesis_text=body.synthesis_text,
            synthesis_action=body.synthesis_action,
            synthesis_confidence=(
                body.synthesis_confidence if body.synthesis_confidence is not None else existing["synthesis_confidence"]
            ),
            synthesis_severity=existing.get("synthesis_severity"),
            voc_category=body.voc_category or existing.get("voc_category"),
            voc_subcategory=body.voc_subcategory or existing.get("voc_subcategory"),
            is_llm_generated=False,
            edited_by=edited_by_val,
            llm_model=None,
            tokens_in=None,
            tokens_out=None,
            cache_read_tokens=None,
            cache_write_tokens=None,
            cost_usd=None,
            diff_summary=diff_summary,
            extra={"edit_reason": body.edit_reason} if body.edit_reason else {},
        )

        new_id = _insert_record(conn, rec)
        rec.case_summary_id = new_id

        EDIT_TOTAL.inc()
        logger.info(
            "edit_ok",
            extra={
                "request_id": rid,
                "case_id": case_id,
                "version": next_v,
                "case_summary_id": new_id,
                "diff_summary": diff_summary,
            },
        )

        _emit_access_log(
            ctx=ctx,
            endpoint=f"/v1/case-summary/{case_id}",
            method="PATCH",
            notes=f"case_summary.edit:{new_id}",
        )
        return _record_to_response(
            {
                "case_id": rec.case_id,
                "version": rec.version,
                "synthesis_text": rec.synthesis_text,
                "synthesis_action": rec.synthesis_action,
                "synthesis_confidence": rec.synthesis_confidence,
                "synthesis_severity": rec.synthesis_severity,
                "voc_category": rec.voc_category,
                "voc_subcategory": rec.voc_subcategory,
                "is_llm_generated": rec.is_llm_generated,
                "edited_by": rec.edited_by,
                "edited_at": rec.edited_at,
                "llm_model": rec.llm_model,
                "cost_usd": rec.cost_usd,
                "diff_summary": rec.diff_summary,
            },
            tier=ctx.tier,
        )


# ---------------------------------------------------------------------------
# POST /v1/case-summary/voc-case/{voc_case_id}/synthesize  (M16 bridge)
# ---------------------------------------------------------------------------


class SynthesizeVocCaseRequest(BaseModel):
    """Body for POST /v1/case-summary/voc-case/{voc_case_id}/synthesize."""

    model_config = ConfigDict(frozen=True)

    model: str = Field(
        default="claude-sonnet-4-6",
        description="LLM model id; default matches the synthesizer default.",
    )
    force: bool = Field(
        default=False,
        description=(
            "Reserved — this endpoint does NOT read from workbench.case_summary "
            "so 'force' has no effect today; kept for symmetry with the legacy "
            "endpoint and forward-compat with any dedup the worker introduces."
        ),
    )


class SynthesizeVocCaseResponse(BaseModel):
    """Ad-hoc synthesize response — returns text + tool-extracted fields.

    Does NOT match workbench.case_summary shape because nothing is persisted
    here. The bridge worker is what writes to voc_complaints.case.summary via
    the voc-complaints-api PATCH path. This endpoint exists for curl / debug.
    """

    model_config = ConfigDict(frozen=True)

    voc_case_id: int
    synthesis_action: str
    synthesis_text: str
    synthesis_confidence: float
    synthesis_severity: Optional[int]
    voc_category: Optional[str]
    voc_subcategory: Optional[str]
    llm_model: Optional[str]
    cost_usd: Optional[float]
    rationale: Optional[str] = None


@router.post(
    "/case-summary/voc-case/{voc_case_id}/synthesize",
    response_model=SynthesizeVocCaseResponse,
    summary="M16 bridge — synthesize from voc_complaints.case (no persistence)",
)
def synthesize_voc_case_endpoint(
    voc_case_id: int,
    body: SynthesizeVocCaseRequest = SynthesizeVocCaseRequest(),  # noqa: B008 — empty-body default, FastAPI idiom
    ctx: AccessContext = Depends(get_ctx),
) -> SynthesizeVocCaseResponse:
    """Ad-hoc M16-bridge synthesize. Returns the synthesis without persisting.

    Persistence is the bridge worker's job — it calls the synthesizer directly
    (no HTTP roundtrip) and PATCHes voc_complaints.case via voc-complaints-api.
    This endpoint is OPTIONAL for the pipeline but useful for curl testing and
    a future on-demand UI "regenerate" button.

    Spec: docs/plans/voc-summary-m16-integration.md §"New API surface".
    """
    rid = request_id_var.get()
    t0 = time.monotonic()
    logger.info(
        "voc_case_synthesize_start",
        extra={"request_id": rid, "voc_case_id": voc_case_id, "model": body.model},
    )

    with pg_conn() as conn:
        try:
            inputs = gather_inputs_from_voc_case(voc_case_id, conn)
        except ValueError as e:
            VOC_CASE_SYNTHESIZE_TOTAL.labels(status="404").inc()
            raise HTTPException(status_code=404, detail=str(e))

        try:
            client = build_anthropic_client()
            rec = synthesize(inputs, client, version=1)
        except Exception as e:  # noqa: BLE001
            VOC_CASE_SYNTHESIZE_TOTAL.labels(status="502").inc()
            logger.warning(
                "voc_case_synthesize_llm_error",
                extra={
                    "request_id": rid,
                    "voc_case_id": voc_case_id,
                    "error": str(e)[:300],
                },
            )
            raise HTTPException(
                status_code=502,
                detail=f"synthesizer failed: {str(e)[:200]}",
            )

    VOC_CASE_SYNTHESIZE_TOTAL.labels(status="ok").inc()
    SYNTHESIZE_LATENCY.observe(time.monotonic() - t0)

    rationale_val: Optional[str] = None
    if isinstance(rec.extra, dict):
        rationale_val = rec.extra.get("rationale")

    logger.info(
        "voc_case_synthesize_ok",
        extra={
            "request_id": rid,
            "voc_case_id": voc_case_id,
            "cost_usd": rec.cost_usd,
            "duration_ms": round((time.monotonic() - t0) * 1000, 1),
        },
    )

    _emit_access_log(
        ctx=ctx,
        endpoint=f"/v1/case-summary/voc-case/{voc_case_id}/synthesize",
        method="POST",
        notes=f"case_summary.voc_case.synthesize:{voc_case_id}",
    )
    # PII guard — scrub the LLM narrative for org_viewer callers.
    masked_synth = mask_pii_for_tier(
        {"synthesis_text": rec.synthesis_text, "rationale": rationale_val},
        ctx.tier,
    )
    return SynthesizeVocCaseResponse(
        voc_case_id=voc_case_id,
        synthesis_action=rec.synthesis_action,
        synthesis_text=masked_synth.get("synthesis_text", rec.synthesis_text),
        synthesis_confidence=rec.synthesis_confidence,
        synthesis_severity=rec.synthesis_severity,
        voc_category=rec.voc_category,
        voc_subcategory=rec.voc_subcategory,
        llm_model=rec.llm_model,
        cost_usd=rec.cost_usd,
        rationale=masked_synth.get("rationale", rationale_val),
    )
