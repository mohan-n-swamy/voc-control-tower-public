"""adhoc_api routes — /v1/adhoc/* over `adhoc.complaint`.

All /v1/* gated by X-Internal-Key. Two DSNs:
  - pg_conn       → voc_orchestrator (SELECT, override_* PATCH UPDATE)
  - pg_conn_write → voc_adhoc        (INSERT complaint/history/extractor_log,
                                      UPDATE llm_* / audit cols)

Spec: docs/plans/m15-adhoc-voc-stage1.md §5.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    Header,
    HTTPException,
    Query,
)
from prometheus_client import Counter, Gauge
from pydantic import BaseModel, Field

from src.services.adhoc_api import idempotency
from src.services.adhoc_api.deps import (
    get_ctx,
    pg_conn,
    pg_conn_write,
    require_internal_key,
)
from src.services.adhoc_api.llm_extractor import (
    SENTIMENT_ENUM,
    run_extractor,
    validate_image_urls,
)
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

router = APIRouter(prefix="/v1/adhoc", tags=["adhoc"])
logger = logging.getLogger("adhoc-api")
SERVICE_NAME = "adhoc-api"


def _audit(
    ctx: AccessContext,
    endpoint: str,
    method: str,
    *,
    status_code: int = 200,
    pii_revealed: Optional[bool] = None,
    notes: Optional[str] = None,
) -> None:
    """Best-effort log_access — failures don't 500 the request.

    pii_revealed defaults to (ctx.tier != "org_viewer") — voc_agent +
    stakeholder see raw PII; org_viewer sees masked.
    """
    if pii_revealed is None:
        pii_revealed = ctx.tier != "org_viewer"
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                log_access(
                    cur,
                    ctx=ctx,
                    service=SERVICE_NAME,
                    endpoint=endpoint,
                    method=method,
                    status_code=status_code,
                    pii_revealed=pii_revealed,
                    notes=notes,
                )
                conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"log_access failed for {method} {endpoint}: {e}")


DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_RAW_CONTENT = 20_000  # R9
DUPLICATE_WINDOW = "1 hour"  # R10
HISTORY_RECENT_LIMIT = 5

# --------------------------------------------------------------------------- #
# Metrics                                                                       #
# --------------------------------------------------------------------------- #

REQ_COUNTER = Counter(
    "adhoc_api_requests_total",
    "adhoc_api request count by endpoint + status",
    ["endpoint", "status"],
)

EXTRACTOR_COUNTER = Counter(
    "adhoc_api_extractor_total",
    "extractor invocations by status",
    ["mode", "status"],
)

NEEDS_EXTRACT_DEPTH = Gauge(
    "adhoc_api_needs_extract_depth",
    "rows where llm_extracted_at IS NULL",
)

OVERRIDE_RATE = Gauge(
    "adhoc_api_override_rate",
    "weekly has_override rate (0..1)",
)

DAILY_LLM_COST = Gauge(
    "adhoc_api_daily_llm_cost_usd",
    "sum cost_usd over last 24h from extractor_log",
)


# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


def _row_to_dict(cur, row) -> dict[str, Any]:
    if row is None:
        return {}
    cols = [d[0] for d in cur.description]
    return {k: _jsonify(v) for k, v in zip(cols, row, strict=False)}


def _jsonify(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).isoformat()
    return v


def _normalize_request_id(rid: str) -> str:
    """R6 — strip whitespace + uppercase BLR/HYD-style prefix.

    Pattern: leading letters (city prefix) get uppercased; trailing digits stay.
    """
    if rid is None:
        return ""
    s = rid.strip()
    if not s:
        return s
    # uppercase any leading alpha run, leave the rest as-is
    i = 0
    while i < len(s) and s[i].isalpha():
        i += 1
    return s[:i].upper() + s[i:]


# --------------------------------------------------------------------------- #
# Pydantic models                                                               #
# --------------------------------------------------------------------------- #


class CreateRequest(BaseModel):
    request_id: str = Field(..., min_length=1, max_length=64)
    raw_content: Optional[str] = Field(None, max_length=MAX_RAW_CONTENT)
    raw_image_urls: Optional[list[str]] = None
    entered_by: str = Field(..., min_length=1, max_length=128)
    channel_source: Literal["email", "whatsapp", "call", "walk_in", "other"]


class PatchRequest(BaseModel):
    override_category: Optional[str] = None
    override_subcategory: Optional[str] = None
    override_sentiment: Optional[str] = None
    override_summary: Optional[str] = None
    raw_content: Optional[str] = Field(None, max_length=MAX_RAW_CONTENT)
    raw_image_urls: Optional[list[str]] = None
    specialist_id: Optional[int] = None
    status: Optional[str] = None
    resolution_date: Optional[str] = None  # ISO date
    corrective_action: Optional[str] = None
    ticket_id: Optional[str] = None
    edited_by: str = Field(..., min_length=1, max_length=128)
    edit_reason: Optional[str] = "patch_override"


# --------------------------------------------------------------------------- #
# POST /v1/adhoc/complaint — paste-and-extract                                  #
# --------------------------------------------------------------------------- #


@router.post(
    "/complaint",
    summary="Paste-and-extract: insert row + dispatch async LLM extractor",
    dependencies=[Depends(require_internal_key)],
)
async def create_complaint(
    background_tasks: BackgroundTasks,
    body: CreateRequest = Body(...),
    duplicate: Optional[str] = Query(None),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    # R6 normalize
    req_id = _normalize_request_id(body.request_id)
    if not req_id:
        REQ_COUNTER.labels(endpoint="create", status="422").inc()
        raise HTTPException(status_code=422, detail="request_id empty after normalize")

    # E1 + 400 — at least one of raw_content / raw_image_urls
    has_text = bool((body.raw_content or "").strip())
    has_image = bool(body.raw_image_urls and any(u.strip() for u in body.raw_image_urls))
    if not has_text and not has_image:
        REQ_COUNTER.labels(endpoint="create", status="400").inc()
        raise HTTPException(
            status_code=400,
            detail="must provide raw_content OR raw_image_urls (non-empty)",
        )

    # R9 length cap
    if body.raw_content is not None and len(body.raw_content) > MAX_RAW_CONTENT:
        REQ_COUNTER.labels(endpoint="create", status="422").inc()
        raise HTTPException(
            status_code=422,
            detail=f"raw_content > {MAX_RAW_CONTENT} chars — split into multiple rows",
        )

    # R4 image URL allowlist
    if has_image:
        ok, reason = validate_image_urls(body.raw_image_urls or [])
        if not ok:
            REQ_COUNTER.labels(endpoint="create", status="422").inc()
            raise HTTPException(status_code=422, detail=f"image URL rejected: {reason}")

    # R2 idempotency — short-circuit
    if idempotency_key:
        prior = idempotency.lookup(body.entered_by, idempotency_key)
        if prior is not None:
            REQ_COUNTER.labels(endpoint="create", status="200").inc()
            return {
                "status": "ok",
                "complaint_id": prior,
                "idempotent": True,
                "extraction_status": "pending_extraction",
            }

    # JOIN order_patient → customer_id + specialist_id + hub_id + order_date
    with pg_conn() as conn_read:
        with conn_read.cursor() as cur:
            cur.execute(
                """
                SELECT customer_id, specialist_id, hub_id, order_date, test_count
                  FROM customer_360.order_patient
                 WHERE request_id = %s
                 LIMIT 1
                """,
                (req_id,),
            )
            op = cur.fetchone()
            if op is None:
                REQ_COUNTER.labels(endpoint="create", status="422").inc()
                raise HTTPException(
                    status_code=422,
                    detail=f"request_id '{req_id}' not found in customer_360.order_patient",
                )
            customer_id, specialist_id, hub_id, order_date, test_count = op

            # R10 duplicate-1h heuristic (only if not opted-out)
            if duplicate != "allow":
                cur.execute(
                    f"""
                    SELECT complaint_id, entered_at
                      FROM adhoc.complaint
                     WHERE request_id = %s
                       AND entered_at > NOW() - INTERVAL '{DUPLICATE_WINDOW}'
                     ORDER BY entered_at DESC LIMIT 1
                    """,
                    (req_id,),
                )
                dup = cur.fetchone()
                if dup is not None:
                    REQ_COUNTER.labels(endpoint="create", status="409").inc()
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "reason": "duplicate_within_1h",
                            "existing_complaint_id": int(dup[0]),
                            "hint": "pass ?duplicate=allow to bypass",
                        },
                    )

    # INSERT as voc_adhoc
    with pg_conn_write() as conn_w:
        with conn_w.cursor() as cur:
            cur.execute(
                """
                INSERT INTO adhoc.complaint
                    (request_id, raw_content, raw_image_urls,
                     customer_id, specialist_id, hub_id, order_date, test_count,
                     entered_by, channel_source, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'open')
                RETURNING complaint_id
                """,
                (
                    req_id,
                    body.raw_content,
                    body.raw_image_urls,
                    int(customer_id),
                    int(specialist_id) if specialist_id else None,
                    int(hub_id) if hub_id else None,
                    order_date,
                    int(test_count) if test_count is not None else None,
                    body.entered_by,
                    body.channel_source,
                ),
            )
            complaint_id = int(cur.fetchone()[0])
            conn_w.commit()

    # R2 store idempotency
    if idempotency_key:
        idempotency.store(body.entered_by, idempotency_key, complaint_id)

    # Dispatch async extractor (FastAPI BackgroundTask — R1)
    background_tasks.add_task(
        _bg_extract,
        complaint_id=complaint_id,
        raw_content=body.raw_content,
        raw_image_urls=body.raw_image_urls,
        mode="initial",
    )

    REQ_COUNTER.labels(endpoint="create", status="200").inc()
    # pii-mask: not-applicable — returns IDs + extraction_status only.
    # raw_content / llm_summary / override_summary are written ASYNC by the
    # background extractor and are NOT echoed in this response. Verified
    # 2026-05-15.
    return {
        "status": "ok",
        "complaint_id": complaint_id,
        "request_id": req_id,
        "customer_id": int(customer_id),
        "specialist_id": int(specialist_id) if specialist_id else None,
        "extraction_status": "pending_extraction",
    }


def _bg_extract(
    complaint_id: int,
    raw_content: Optional[str],
    raw_image_urls: Optional[list[str]],
    mode: str,
) -> None:
    """BackgroundTask wrapper around run_extractor — emits metric."""
    try:
        result = run_extractor(
            complaint_id=complaint_id,
            raw_content=raw_content,
            raw_image_urls=raw_image_urls,
            mode=mode,
        )
        EXTRACTOR_COUNTER.labels(mode=mode, status=str(result.get("status", "unknown"))).inc()
    except Exception as e:  # noqa: BLE001
        logger.exception(f"background extractor crashed for complaint_id={complaint_id}: {e}")
        EXTRACTOR_COUNTER.labels(mode=mode, status="background_exception").inc()


# --------------------------------------------------------------------------- #
# POST /v1/adhoc/complaint/{id}/re-extract                                      #
# --------------------------------------------------------------------------- #


@router.post(
    "/complaint/{complaint_id}/re-extract",
    summary="Re-run LLM extractor on existing row + write history row",
    dependencies=[Depends(require_internal_key)],
)
async def re_extract(complaint_id: int) -> dict[str, Any]:
    # Fetch current llm_* + raw_* for the row
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT request_id, raw_content, raw_image_urls,
                       llm_summary, llm_category, llm_subcategory, llm_sentiment,
                       llm_source_inference, llm_channel_inference, llm_extracted_at
                  FROM adhoc.complaint
                 WHERE complaint_id = %s
                """,
                (complaint_id,),
            )
            row = cur.fetchone()
            if row is None:
                REQ_COUNTER.labels(endpoint="re_extract", status="404").inc()
                raise HTTPException(status_code=404, detail="complaint not found")
            (
                req_id,
                raw_content,
                raw_image_urls,
                old_summary,
                old_cat,
                old_sub,
                old_sent,
                old_src,
                old_chan,
                old_extracted_at,
            ) = row

    # Snapshot old llm_* values for history audit
    old_values = {
        "llm_summary": old_summary,
        "llm_category": old_cat,
        "llm_subcategory": old_sub,
        "llm_sentiment": old_sent,
        "llm_source_inference": old_src,
        "llm_channel_inference": old_chan,
        "llm_extracted_at": _jsonify(old_extracted_at),
    }

    # Run extractor synchronously here (re-extract is associate-initiated)
    result = run_extractor(
        complaint_id=complaint_id,
        raw_content=raw_content,
        raw_image_urls=list(raw_image_urls) if raw_image_urls else None,
        mode="re_extract",
    )
    EXTRACTOR_COUNTER.labels(mode="re_extract", status=str(result.get("status", "unknown"))).inc()

    # Fetch updated llm_* for history
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT llm_summary, llm_category, llm_subcategory, llm_sentiment,
                       llm_source_inference, llm_channel_inference, llm_extracted_at
                  FROM adhoc.complaint
                 WHERE complaint_id = %s
                """,
                (complaint_id,),
            )
            row2 = cur.fetchone()
    if row2 is not None:
        new_values = {
            "llm_summary": row2[0],
            "llm_category": row2[1],
            "llm_subcategory": row2[2],
            "llm_sentiment": row2[3],
            "llm_source_inference": row2[4],
            "llm_channel_inference": row2[5],
            "llm_extracted_at": _jsonify(row2[6]),
        }
    else:
        new_values = {}

    # R5 — history row capturing re-extract
    try:
        with pg_conn_write() as conn_w:
            with conn_w.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO adhoc.complaint_history
                        (complaint_id, edited_by, old_values, new_values, edit_reason)
                    VALUES (%s, %s, %s::jsonb, %s::jsonb, 're_extract')
                    """,
                    (
                        complaint_id,
                        "system:re_extract",
                        json.dumps(old_values, default=str),
                        json.dumps(new_values, default=str),
                    ),
                )
                conn_w.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"history write failed on re-extract: {e}")

    REQ_COUNTER.labels(endpoint="re_extract", status="200").inc()
    # pii-mask: not-applicable — `result` is the run_extractor() summary dict
    # which only echoes structured fields (status, mode, dry_run, cost_usd,
    # category, sentiment, error[:300]). It does NOT echo raw_content,
    # llm_summary, override_summary, or effective_summary. Verified against
    # llm_extractor.py result_summary builder (lines 406-642) 2026-05-15.
    return {
        "status": "ok",
        "complaint_id": complaint_id,
        "extractor_result": result,
    }


# --------------------------------------------------------------------------- #
# PATCH /v1/adhoc/complaint/{id}                                                #
# --------------------------------------------------------------------------- #

_PATCH_ALLOWED_COLS = {
    "override_category",
    "override_subcategory",
    "override_sentiment",
    "override_summary",
    "specialist_id",
    "status",
    "resolution_date",
    "corrective_action",
    "ticket_id",
}

_PATCH_IMMUTABLE = {
    "request_id",
    "customer_id",
    "entered_at",
    "entered_by",
    "complaint_id",
}


@router.patch(
    "/complaint/{complaint_id}",
    summary="Override + lifecycle PATCH (writes history row)",
    dependencies=[Depends(require_internal_key)],
)
async def patch_complaint(
    complaint_id: int,
    background_tasks: BackgroundTasks,
    body: PatchRequest = Body(...),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    # Fetch existing row for diff
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT override_category, override_subcategory, override_sentiment,
                       override_summary, raw_content, raw_image_urls, specialist_id,
                       status, resolution_date, corrective_action, ticket_id
                  FROM adhoc.complaint
                 WHERE complaint_id = %s
                """,
                (complaint_id,),
            )
            old = cur.fetchone()
            if old is None:
                REQ_COUNTER.labels(endpoint="patch", status="404").inc()
                raise HTTPException(status_code=404, detail="complaint not found")

    body_dict = body.model_dump(exclude_none=True)
    body_dict.pop("edited_by", None)
    edit_reason = body_dict.pop("edit_reason", "patch_override")

    # Validate enums
    if "override_sentiment" in body_dict and body_dict["override_sentiment"] not in SENTIMENT_ENUM:
        REQ_COUNTER.labels(endpoint="patch", status="422").inc()
        raise HTTPException(status_code=422, detail="bad override_sentiment")
    if "status" in body_dict and body_dict["status"] not in {"open", "in_progress", "resolved", "closed", "duplicate"}:
        REQ_COUNTER.labels(endpoint="patch", status="422").inc()
        raise HTTPException(status_code=422, detail="bad status")

    # raw_content / raw_image_urls trigger re-extract
    trigger_reextract = False
    if "raw_content" in body_dict or "raw_image_urls" in body_dict:
        trigger_reextract = True
        if "raw_image_urls" in body_dict:
            ok, reason = validate_image_urls(body_dict["raw_image_urls"] or [])
            if not ok:
                REQ_COUNTER.labels(endpoint="patch", status="422").inc()
                raise HTTPException(status_code=422, detail=f"image URL rejected: {reason}")

    # Two DSNs:
    #   override_* / status / lifecycle / specialist_id / edited_* → orchestrator (column-level UPDATE)
    #   raw_content / raw_image_urls → adhoc-writer (the orchestrator does NOT have UPDATE on these)
    orch_cols = {k: v for k, v in body_dict.items() if k in _PATCH_ALLOWED_COLS}
    writer_cols = {k: v for k, v in body_dict.items() if k in {"raw_content", "raw_image_urls"}}

    old_values: dict[str, Any] = {}
    new_values: dict[str, Any] = {}

    if orch_cols:
        # build UPDATE
        set_parts = [f"{k} = %s" for k in orch_cols]
        params = list(orch_cols.values())
        # also bump edited_by / edited_at
        set_parts.append("edited_by = %s")
        set_parts.append("edited_at = NOW()")
        params.append(body.edited_by)
        set_sql = ", ".join(set_parts)
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"UPDATE adhoc.complaint SET {set_sql} WHERE complaint_id = %s",
                    (*params, complaint_id),
                )
                conn.commit()
        # diff
        old_pos = {
            "override_category": old[0],
            "override_subcategory": old[1],
            "override_sentiment": old[2],
            "override_summary": old[3],
            "specialist_id": old[6],
            "status": old[7],
            "resolution_date": _jsonify(old[8]),
            "corrective_action": old[9],
            "ticket_id": old[10],
        }
        for k, v in orch_cols.items():
            old_values[k] = _jsonify(old_pos.get(k))
            new_values[k] = _jsonify(v)

    if writer_cols:
        set_parts = [f"{k} = %s" for k in writer_cols]
        params = list(writer_cols.values())
        set_sql = ", ".join(set_parts)
        with pg_conn_write() as conn_w:
            with conn_w.cursor() as cur:
                cur.execute(
                    f"UPDATE adhoc.complaint SET {set_sql} WHERE complaint_id = %s",
                    (*params, complaint_id),
                )
                conn_w.commit()
        if "raw_content" in writer_cols:
            old_values["raw_content"] = old[4]
            new_values["raw_content"] = writer_cols["raw_content"]
        if "raw_image_urls" in writer_cols:
            old_values["raw_image_urls"] = list(old[5]) if old[5] else None
            new_values["raw_image_urls"] = writer_cols["raw_image_urls"]

    # History row (always — append-only audit)
    if old_values or new_values:
        try:
            with pg_conn_write() as conn_w:
                with conn_w.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO adhoc.complaint_history
                            (complaint_id, edited_by, old_values, new_values, edit_reason)
                        VALUES (%s, %s, %s::jsonb, %s::jsonb, %s)
                        """,
                        (
                            complaint_id,
                            body.edited_by,
                            json.dumps(old_values, default=str),
                            json.dumps(new_values, default=str),
                            edit_reason
                            if edit_reason
                            in {
                                "patch_override",
                                "re_extract",
                                "status_change",
                                "associate_correction",
                            }
                            else "patch_override",
                        ),
                    )
                    conn_w.commit()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"history write failed on PATCH: {e}")

    # Trigger background re-extract if raw_content / raw_image_urls changed
    if trigger_reextract:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT raw_content, raw_image_urls FROM adhoc.complaint " "WHERE complaint_id = %s",
                    (complaint_id,),
                )
                rr = cur.fetchone()
        if rr is not None:
            background_tasks.add_task(
                _bg_extract,
                complaint_id=complaint_id,
                raw_content=rr[0],
                raw_image_urls=list(rr[1]) if rr[1] else None,
                mode="re_extract",
            )

    # Return updated effective view
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM adhoc.complaint_effective WHERE complaint_id = %s",
                (complaint_id,),
            )
            row = cur.fetchone()
            effective = _row_to_dict(cur, row)

    REQ_COUNTER.labels(endpoint="patch", status="200").inc()
    payload = {
        "status": "ok",
        "complaint_id": complaint_id,
        "effective": effective,
        "reextract_dispatched": trigger_reextract,
    }
    # Pass-3 Axis 1 P0 — complaint_effective view contains effective_summary +
    # llm_summary + override_summary + raw_content (all in _FREETEXT_FIELDS).
    # 0b4a2d7 wrapped 5 GET routes but missed the PATCH mutation return path.
    masked = mask_pii_for_tier(payload, ctx.tier)
    _audit(ctx, f"/v1/adhoc/complaint/{complaint_id}", "PATCH")
    return masked


# --------------------------------------------------------------------------- #
# GET /v1/adhoc/complaint/recent — triage queue                                 #
# (DECLARED BEFORE /{complaint_id} — path-match order matters)                  #
# --------------------------------------------------------------------------- #


@router.get(
    "/complaint/recent",
    summary="Triage queue (reads complaint_effective view)",
    dependencies=[Depends(require_internal_key)],
)
async def get_recent(
    effective_category: Optional[str] = Query(None),
    effective_sentiment: Optional[str] = Query(None),
    llm_source_inference: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    min_entered_at: Optional[str] = Query(None),
    has_override: Optional[bool] = Query(None),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if effective_category:
        clauses.append("effective_category = %s")
        params.append(effective_category)
    if effective_sentiment:
        clauses.append("effective_sentiment = %s")
        params.append(effective_sentiment)
    if llm_source_inference:
        clauses.append("llm_source_inference = %s")
        params.append(llm_source_inference)
    if status:
        clauses.append("status = %s")
        params.append(status)
    else:
        clauses.append("status IN ('open','in_progress')")
    if min_entered_at:
        clauses.append("entered_at >= %s")
        params.append(min_entered_at)
    if has_override is not None:
        clauses.append("has_override = %s")
        params.append(bool(has_override))

    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    sql = f"SELECT * FROM adhoc.complaint_effective{where} " "ORDER BY entered_at DESC LIMIT %s OFFSET %s"
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (*params, limit, offset))
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]

    REQ_COUNTER.labels(endpoint="recent", status="200").inc()
    payload = {"count": len(rows), "limit": limit, "offset": offset, "complaints": rows}
    masked = mask_pii_for_tier(payload, ctx.tier)
    _audit(ctx, "/v1/adhoc/complaint/recent", "GET")
    return masked


# --------------------------------------------------------------------------- #
# GET /v1/adhoc/complaint/needs-extract                                         #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — internal-key ops monitor - ids + timestamps only, no customer fields
@router.get(
    "/complaint/needs-extract",
    summary="Rows where llm_extracted_at IS NULL (ops monitor)",
    dependencies=[Depends(require_internal_key)],
)
async def needs_extract(
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT complaint_id, request_id, customer_id, entered_at, entered_by "
                "FROM adhoc.complaint WHERE llm_extracted_at IS NULL "
                "ORDER BY entered_at DESC LIMIT %s OFFSET %s",
                (limit, offset),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            cur.execute("SELECT COUNT(*) FROM adhoc.complaint WHERE llm_extracted_at IS NULL")
            depth = int(cur.fetchone()[0])
    NEEDS_EXTRACT_DEPTH.set(depth)
    REQ_COUNTER.labels(endpoint="needs_extract", status="200").inc()
    return {"count": len(rows), "queue_depth": depth, "rows": rows}


# --------------------------------------------------------------------------- #
# GET /v1/adhoc/complaint/by-customer/{cid}                                     #
# --------------------------------------------------------------------------- #


@router.get(
    "/complaint/by-customer/{customer_id}",
    summary="All complaints for a customer",
    dependencies=[Depends(require_internal_key)],
)
async def by_customer(
    customer_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM adhoc.complaint_effective " "WHERE customer_id = %s ORDER BY entered_at DESC",
                (customer_id,),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    REQ_COUNTER.labels(endpoint="by_customer", status="200").inc()
    payload = {"customer_id": customer_id, "count": len(rows), "complaints": rows}
    masked = mask_pii_for_tier(payload, ctx.tier)
    _audit(ctx, f"/v1/adhoc/complaint/by-customer/{customer_id}", "GET")
    return masked


# --------------------------------------------------------------------------- #
# GET /v1/adhoc/complaint/by-request/{rid}                                      #
# --------------------------------------------------------------------------- #


@router.get(
    "/complaint/by-request/{request_id}",
    summary="All complaints for a request_id",
    dependencies=[Depends(require_internal_key)],
)
async def by_request(
    request_id: str,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    rid = _normalize_request_id(request_id)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM adhoc.complaint_effective " "WHERE request_id = %s ORDER BY entered_at DESC",
                (rid,),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    REQ_COUNTER.labels(endpoint="by_request", status="200").inc()
    payload = {"request_id": rid, "count": len(rows), "complaints": rows}
    masked = mask_pii_for_tier(payload, ctx.tier)
    _audit(ctx, f"/v1/adhoc/complaint/by-request/{rid}", "GET")
    return masked


# --------------------------------------------------------------------------- #
# GET /v1/adhoc/complaint/by-specialist/{eid}                                       #
# --------------------------------------------------------------------------- #


@router.get(
    "/complaint/by-specialist/{specialist_id}",
    summary="All complaints tagged to an FieldSpecialist",
    dependencies=[Depends(require_internal_key)],
)
async def by_specialist(
    specialist_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM adhoc.complaint_effective " "WHERE specialist_id = %s ORDER BY entered_at DESC",
                (specialist_id,),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    REQ_COUNTER.labels(endpoint="by_specialist", status="200").inc()
    payload = {"specialist_id": specialist_id, "count": len(rows), "complaints": rows}
    masked = mask_pii_for_tier(payload, ctx.tier)
    _audit(ctx, f"/v1/adhoc/complaint/by-specialist/{specialist_id}", "GET")
    return masked


# --------------------------------------------------------------------------- #
# GET /v1/adhoc/stats/by-source                                                 #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate extractor stats only, no customer data
@router.get(
    "/stats/by-source",
    summary="Rollup by llm_source_inference × channel × status",
    dependencies=[Depends(require_internal_key)],
)
async def stats_by_source() -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT llm_source_inference, llm_channel_inference, status, COUNT(*) AS n
                  FROM adhoc.complaint
                 GROUP BY llm_source_inference, llm_channel_inference, status
                 ORDER BY n DESC
                """,
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    REQ_COUNTER.labels(endpoint="stats_by_source", status="200").inc()
    return {"count": len(rows), "rollup": rows}


# --------------------------------------------------------------------------- #
# GET /v1/adhoc/stats/extractor-quality                                         #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate extractor stats only, no customer data
@router.get(
    "/stats/extractor-quality",
    summary="Override rate (has_override true / total) over window days",
    dependencies=[Depends(require_internal_key)],
)
async def stats_extractor_quality(
    days: int = Query(7, ge=1, le=90),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT COUNT(*) FILTER (WHERE has_override = TRUE) AS overridden,
                       COUNT(*)                                    AS total
                  FROM adhoc.complaint_effective
                 WHERE entered_at > NOW() - INTERVAL '{int(days)} days'
                """,
            )
            row = cur.fetchone()
            overridden = int(row[0] or 0)
            total = int(row[1] or 0)
            cur.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM adhoc.extractor_log "
                "WHERE invoked_at > NOW() - INTERVAL '24 hours'"
            )
            daily_cost = float(cur.fetchone()[0] or 0)
    override_rate = (overridden / total) if total > 0 else 0.0
    OVERRIDE_RATE.set(override_rate)
    DAILY_LLM_COST.set(daily_cost)
    REQ_COUNTER.labels(endpoint="stats_extractor_quality", status="200").inc()
    return {
        "days": int(days),
        "overridden": overridden,
        "total": total,
        "override_rate": round(override_rate, 4),
        "daily_llm_cost_usd": round(daily_cost, 6),
    }


# --------------------------------------------------------------------------- #
# GET /v1/adhoc/complaint/{id}/history                                          #
# (DECLARED AFTER specific /complaint/* GET paths — path-match order)           #
# --------------------------------------------------------------------------- #


@router.get(
    "/complaint/{complaint_id}/history",
    summary="Full edit history (paginated)",
    dependencies=[Depends(require_internal_key)],
)
async def get_history(
    complaint_id: int,
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM adhoc.complaint_history "
                "WHERE complaint_id = %s ORDER BY edited_at DESC LIMIT %s OFFSET %s",
                (complaint_id, limit, offset),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    REQ_COUNTER.labels(endpoint="history", status="200").inc()
    payload = {"complaint_id": complaint_id, "count": len(rows), "history": rows}
    masked = mask_pii_for_tier(payload, ctx.tier)
    _audit(ctx, f"/v1/adhoc/complaint/{complaint_id}/history", "GET")
    return masked


# --------------------------------------------------------------------------- #
# GET /v1/adhoc/complaint/{id}                                                  #
# --------------------------------------------------------------------------- #


@router.get(
    "/complaint/{complaint_id}",
    summary="Full row + effective values + recent history",
    dependencies=[Depends(require_internal_key)],
)
async def get_complaint(
    complaint_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM adhoc.complaint WHERE complaint_id = %s",
                (complaint_id,),
            )
            row = cur.fetchone()
            if row is None:
                REQ_COUNTER.labels(endpoint="get_one", status="404").inc()
                raise HTTPException(status_code=404, detail="complaint not found")
            full = _row_to_dict(cur, row)
            cur.execute(
                "SELECT * FROM adhoc.complaint_effective WHERE complaint_id = %s",
                (complaint_id,),
            )
            eff = _row_to_dict(cur, cur.fetchone())
            cur.execute(
                "SELECT * FROM adhoc.complaint_history " "WHERE complaint_id = %s ORDER BY edited_at DESC LIMIT %s",
                (complaint_id, HISTORY_RECENT_LIMIT),
            )
            hist = [_row_to_dict(cur, r) for r in cur.fetchall()]
    REQ_COUNTER.labels(endpoint="get_one", status="200").inc()
    payload = {"complaint": full, "effective": eff, "recent_history": hist}
    masked = mask_pii_for_tier(payload, ctx.tier)
    _audit(ctx, f"/v1/adhoc/complaint/{complaint_id}", "GET")
    return masked
