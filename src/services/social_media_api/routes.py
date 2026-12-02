"""social_media_api routes — /v1/social/posts/* over `social.post`.

All /v1/* gated by X-Internal-Key. Reader role: voc_orchestrator.
v1 LOCK (Mohan 2026-05-14): manual associate input only; no auto-extractor.

Spec: docs/plans/m14-social-media-ingest-stage1.md §5.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from prometheus_client import Counter, Gauge
from pydantic import BaseModel, Field

from src.services.social_media_api.deps import get_ctx, pg_conn, require_internal_key
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

router = APIRouter(prefix="/v1/social", tags=["social_media"])
logger = logging.getLogger("social-media-api")

_SERVICE_NAME = "social-media-api"


def _log_read_safe(
    cur,
    *,
    ctx: AccessContext,
    endpoint: str,
    status_code: int,
) -> None:
    """Best-effort log_access write — never raises into the response path.

    Caller controls the TX; we share their cursor. pii_revealed=True when
    tier > org_viewer (i.e. tier saw raw narrative + identity fields).
    Pass-3 Axis 7 wire-up; mirrors voc_complaints_api/case_full pattern.
    """
    try:
        log_access(
            cur,
            ctx=ctx,
            service=_SERVICE_NAME,
            endpoint=endpoint,
            method="GET",
            status_code=status_code,
            pii_revealed=(ctx.tier != "org_viewer"),
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(
            f"log_access failed: {str(e)[:160]}",
            extra={"endpoint": endpoint, "email": ctx.email},
        )


# --------------------------------------------------------------------------- #
# Constants                                                                     #
# --------------------------------------------------------------------------- #

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

# Column projection. Keep order stable — dict-mapped via _row_to_dict.
_POST_COLS_CORE = """
    message_id, unique_message_id, profile_id, profile_name, media_type,
    post_url, post_title, post_body, publish_date, ticket_date,
    user_name, user_profile_url, user_id, user_unique_name,
    gender, country, language,
    star_rating, sentiment,
    classification1, classification2, classification3, classification1_sentiment,
    ticket_status, last_reply_message, last_reply_date,
    classified_by, case_type,
    payload_version,
    own_llm_sentiment, own_llm_confidence, own_llm_evaluated_at,
    matched_request_id, matched_customer_id, match_method,
    matched_by, matched_at, matched_phone, match_confidence,
    is_voc_flag, ingested_at, refreshed_at
"""

_POST_COLS_WITH_PAYLOAD = _POST_COLS_CORE + ", raw_payload"

# --------------------------------------------------------------------------- #
# Metrics                                                                       #
# --------------------------------------------------------------------------- #

REQ_COUNTER = Counter(
    "social_media_api_requests_total",
    "social_media_api request count by endpoint + status",
    ["endpoint", "status"],
)

LINK_COUNTER = Counter(
    "social_media_api_link_events_total",
    "POST /link + /dismiss outcome counters",
    ["action", "outcome"],
)

TRIAGE_QUEUE_DEPTH = Gauge(
    "social_media_api_triage_queue_depth",
    "Count of flagged+unmatched social posts (current /triage queue depth)",
)


# --------------------------------------------------------------------------- #
# Pydantic models                                                               #
# --------------------------------------------------------------------------- #


class LinkRequest(BaseModel):
    request_id: str = Field(..., min_length=1, max_length=64)
    matched_by: str = Field(..., min_length=1, max_length=128)


class DismissRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=500)
    matched_by: str = Field(..., min_length=1, max_length=128)


# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


def _row_to_dict(cur, row) -> dict[str, Any]:
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


def _is_truthy(val: Optional[str]) -> bool:
    return (val or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def _build_filter_clause(
    media_type: Optional[str],
    sentiment: Optional[str],
    min_publish_date: Optional[str],
    exclude_linkedin_industry: bool,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if media_type:
        clauses.append("media_type = %s")
        params.append(media_type)
    if sentiment:
        clauses.append("sentiment = %s")
        params.append(sentiment)
    if min_publish_date:
        clauses.append("publish_date >= %s")
        params.append(min_publish_date)
    if exclude_linkedin_industry:
        # R5 — default ON. Hides LinkedIn Mentions (industry-noise).
        clauses.append("media_type <> 'LinkedIn Mentions'")
    if not clauses:
        return "", params
    return " AND " + " AND ".join(clauses), params


# --------------------------------------------------------------------------- #
# GET /v1/social/posts/triage                                                   #
# --------------------------------------------------------------------------- #


@router.get(
    "/posts/triage",
    summary="PRIMARY workbench surface — flagged + unmatched posts",
    dependencies=[Depends(require_internal_key)],
)
async def posts_triage(
    media_type: Optional[str] = Query(None),
    sentiment: Optional[str] = Query(None),
    min_publish_date: Optional[str] = Query(None),
    exclude_linkedin_industry: bool = Query(True),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    extra_where, extra_params = _build_filter_clause(media_type, sentiment, min_publish_date, exclude_linkedin_industry)
    sql = (
        f"SELECT {_POST_COLS_CORE} FROM social.post "
        "WHERE is_voc_flag = TRUE AND matched_request_id IS NULL"
        f"{extra_where} "
        "ORDER BY publish_date DESC "
        "LIMIT %s OFFSET %s"
    )
    params: list[Any] = list(extra_params) + [limit, offset]

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            cur.execute("SELECT COUNT(*) FROM social.post " "WHERE is_voc_flag = TRUE AND matched_request_id IS NULL")
            depth = cur.fetchone()[0]
            _log_read_safe(cur, ctx=ctx, endpoint="/v1/social/posts/triage", status_code=200)
            conn.commit()

    TRIAGE_QUEUE_DEPTH.set(depth)
    REQ_COUNTER.labels(endpoint="triage", status="200").inc()
    payload: dict[str, Any] = {
        "count": len(rows),
        "limit": limit,
        "offset": offset,
        "queue_depth": int(depth),
        "posts": rows,
    }
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/social/posts/recent — analytics (linked + unlinked)                  #
# --------------------------------------------------------------------------- #


@router.get(
    "/posts/recent",
    summary="All flagged posts (linked + unlinked) — analytics",
    dependencies=[Depends(require_internal_key)],
)
async def posts_recent(
    media_type: Optional[str] = Query(None),
    sentiment: Optional[str] = Query(None),
    min_publish_date: Optional[str] = Query(None),
    exclude_linkedin_industry: bool = Query(True),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    extra_where, extra_params = _build_filter_clause(media_type, sentiment, min_publish_date, exclude_linkedin_industry)
    sql = (
        f"SELECT {_POST_COLS_CORE} FROM social.post "
        "WHERE is_voc_flag = TRUE"
        f"{extra_where} "
        "ORDER BY publish_date DESC "
        "LIMIT %s OFFSET %s"
    )
    params: list[Any] = list(extra_params) + [limit, offset]

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            _log_read_safe(cur, ctx=ctx, endpoint="/v1/social/posts/recent", status_code=200)
            conn.commit()

    REQ_COUNTER.labels(endpoint="recent", status="200").inc()
    payload: dict[str, Any] = {
        "count": len(rows),
        "limit": limit,
        "offset": offset,
        "posts": rows,
    }
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/social/posts/by-customer/{customer_id}                                #
# --------------------------------------------------------------------------- #


@router.get(
    "/posts/by-customer/{customer_id}",
    summary="All matched posts for a customer (case-page panel)",
    dependencies=[Depends(require_internal_key)],
)
async def posts_by_customer(
    customer_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    sql = f"SELECT {_POST_COLS_CORE} FROM social.post " "WHERE matched_customer_id = %s " "ORDER BY publish_date DESC"
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (customer_id,))
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            _log_read_safe(
                cur,
                ctx=ctx,
                endpoint=f"/v1/social/posts/by-customer/{customer_id}",
                status_code=200,
            )
            conn.commit()
    REQ_COUNTER.labels(endpoint="by_customer", status="200").inc()
    payload = {"customer_id": customer_id, "count": len(rows), "posts": rows}
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/social/posts/by-request/{request_id}                                  #
# --------------------------------------------------------------------------- #


@router.get(
    "/posts/by-request/{request_id}",
    summary="All matched posts for a request_id",
    dependencies=[Depends(require_internal_key)],
)
async def posts_by_request(
    request_id: str,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    sql = f"SELECT {_POST_COLS_CORE} FROM social.post " "WHERE matched_request_id = %s " "ORDER BY publish_date DESC"
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (request_id,))
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            _log_read_safe(
                cur,
                ctx=ctx,
                endpoint=f"/v1/social/posts/by-request/{request_id}",
                status_code=200,
            )
            conn.commit()
    REQ_COUNTER.labels(endpoint="by_request", status="200").inc()
    payload = {"request_id": request_id, "count": len(rows), "posts": rows}
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/social/posts/{message_id} — single post (full body + raw_payload)    #
# --------------------------------------------------------------------------- #


@router.get(
    "/posts/{message_id}",
    summary="Single post — full body + raw_payload JSONB",
    dependencies=[Depends(require_internal_key)],
)
async def post_single(
    message_id: str,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    sql = f"SELECT {_POST_COLS_WITH_PAYLOAD} FROM social.post " "WHERE message_id = %s"
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (message_id,))
            row = cur.fetchone()
            if row is None:
                REQ_COUNTER.labels(endpoint="single", status="404").inc()
                raise HTTPException(
                    status_code=404,
                    detail=f"message_id={message_id} not found in social.post",
                )
            data = _row_to_dict(cur, row)
            _log_read_safe(
                cur,
                ctx=ctx,
                endpoint=f"/v1/social/posts/{message_id}",
                status_code=200,
            )
            conn.commit()
    REQ_COUNTER.labels(endpoint="single", status="200").inc()
    # raw_payload is JSONB; psycopg3 returns dict. _walk_mask treats it as a
    # _FREETEXT_FIELDS entry and calls _scrub_freetext which is a no-op on
    # non-strings, so embedded post_body / phone digits would leak.
    # Defense for org_viewer: stringify raw_payload before masking so the
    # regex scrub catches Indian mobile + email shapes. voc_agent path is
    # unaffected — mask_pii_for_tier passes through unchanged.
    if ctx.tier == "org_viewer" and isinstance(data.get("raw_payload"), (dict, list)):
        import json as _json

        try:
            data["raw_payload"] = _json.dumps(data["raw_payload"], default=str)
        except (TypeError, ValueError):
            data["raw_payload"] = "[REDACTED]"
    return mask_pii_for_tier(data, ctx.tier)


# --------------------------------------------------------------------------- #
# POST /v1/social/posts/{message_id}/link — manual associate input             #
# --------------------------------------------------------------------------- #


def _audit_event_safe(
    cur,
    *,
    message_id: str,
    action: str,
    old_request_id: Optional[str],
    new_request_id: Optional[str],
    matched_by: str,
    reason: Optional[str] = None,
) -> None:
    """Best-effort audit write to audit.event if it exists.

    M18 audit module's event table; if absent, log WARNING and proceed
    (per task spec). Single INSERT, swallow errors.
    """
    try:
        cur.execute(
            "SELECT 1 FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'audit' AND c.relname = 'event' LIMIT 1"
        )
        if cur.fetchone() is None:
            logger.warning(
                "audit.event table not present — skipping audit write",
                extra={"action": action, "message_id": message_id},
            )
            return
        cur.execute(
            "INSERT INTO audit.event "
            "(actor, action, target_kind, target_id, "
            " old_value, new_value, detail, occurred_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())",
            (
                matched_by,
                action,
                "social.post",
                message_id,
                old_request_id,
                new_request_id,
                reason,
            ),
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(
            f"audit write failed: {str(e)[:160]}",
            extra={"action": action, "message_id": message_id},
        )


@router.post(
    "/posts/{message_id}/link",
    summary="Associate input — set matched_request_id on a social.post row",
    dependencies=[Depends(require_internal_key)],
)
async def post_link(
    message_id: str,
    body: LinkRequest = Body(...),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    dry_run = not _is_truthy(os.environ.get("EXECUTE_M14_LINK"))

    with pg_conn() as conn:
        with conn.cursor() as cur:
            # 1. Post exists?
            cur.execute(
                "SELECT matched_request_id, matched_customer_id " "FROM social.post WHERE message_id = %s",
                (message_id,),
            )
            row = cur.fetchone()
            if row is None:
                LINK_COUNTER.labels(action="link", outcome="not_found").inc()
                raise HTTPException(
                    status_code=404,
                    detail=f"message_id={message_id} not found in social.post",
                )
            existing_req, _existing_cust = row

            # 2. Idempotent re-link?
            if existing_req is not None and existing_req == body.request_id:
                LINK_COUNTER.labels(action="link", outcome="idempotent").inc()
                return mask_pii_for_tier(
                    {
                        "status": "ok",
                        "idempotent": True,
                        "message_id": message_id,
                        "matched_request_id": existing_req,
                        "dry_run": dry_run,
                    },
                    ctx.tier,
                )

            # 3. Validate request_id against customer_360.order_patient (G6).
            cur.execute(
                "SELECT customer_id FROM customer_360.order_patient " "WHERE request_id = %s LIMIT 1",
                (body.request_id,),
            )
            op_row = cur.fetchone()
            if op_row is None:
                LINK_COUNTER.labels(action="link", outcome="invalid_req").inc()
                raise HTTPException(
                    status_code=422,
                    detail="request_id not found in customer_360",
                )
            new_customer_id = int(op_row[0])

            # 4. Re-link to DIFFERENT request_id? Allowed; audit log it.
            re_link = existing_req is not None and existing_req != body.request_id
            if re_link:
                _audit_event_safe(
                    cur,
                    message_id=message_id,
                    action="social_relink",
                    old_request_id=existing_req,
                    new_request_id=body.request_id,
                    matched_by=body.matched_by,
                )

            if dry_run:
                LINK_COUNTER.labels(action="link", outcome="dry_run").inc()
                return mask_pii_for_tier(
                    {
                        "status": "ok",
                        "dry_run": True,
                        "message_id": message_id,
                        "would_set": {
                            "matched_request_id": body.request_id,
                            "matched_customer_id": new_customer_id,
                            "match_method": "manual_associate_input",
                            "matched_by": body.matched_by,
                        },
                        "re_link": re_link,
                    },
                    ctx.tier,
                )

            # 5. UPDATE — column-level grant on these 5 cols (mig 070 §5).
            cur.execute(
                "UPDATE social.post SET "
                "  matched_request_id = %s, "
                "  matched_customer_id = %s, "
                "  match_method = 'manual_associate_input', "
                "  matched_by = %s, "
                "  matched_at = NOW() "
                "WHERE message_id = %s",
                (body.request_id, new_customer_id, body.matched_by, message_id),
            )
            conn.commit()

    LINK_COUNTER.labels(action="link", outcome="relinked" if re_link else "linked").inc()
    return mask_pii_for_tier(
        {
            "status": "ok",
            "message_id": message_id,
            "matched_request_id": body.request_id,
            "matched_customer_id": new_customer_id,
            "match_method": "manual_associate_input",
            "matched_by": body.matched_by,
            "matched_at": datetime.now(timezone.utc).isoformat(),
            "re_link": re_link,
            "dry_run": False,
        },
        ctx.tier,
    )


# --------------------------------------------------------------------------- #
# POST /v1/social/posts/{message_id}/dismiss                                    #
# --------------------------------------------------------------------------- #


@router.post(
    "/posts/{message_id}/dismiss",
    summary="Associate input — mark a social.post as dismissed (non-actionable)",
    dependencies=[Depends(require_internal_key)],
)
async def post_dismiss(
    message_id: str,
    body: DismissRequest = Body(...),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    dry_run = not _is_truthy(os.environ.get("EXECUTE_M14_LINK"))

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT match_method FROM social.post WHERE message_id = %s",
                (message_id,),
            )
            row = cur.fetchone()
            if row is None:
                LINK_COUNTER.labels(action="dismiss", outcome="not_found").inc()
                raise HTTPException(
                    status_code=404,
                    detail=f"message_id={message_id} not found in social.post",
                )

            # Audit (best-effort).
            _audit_event_safe(
                cur,
                message_id=message_id,
                action="social_dismiss",
                old_request_id=None,
                new_request_id=None,
                matched_by=body.matched_by,
                reason=body.reason,
            )

            if dry_run:
                LINK_COUNTER.labels(action="dismiss", outcome="dry_run").inc()
                return mask_pii_for_tier(
                    {
                        "status": "ok",
                        "dry_run": True,
                        "message_id": message_id,
                        "would_set": {
                            "match_method": "manual_dismissed",
                            "matched_by": body.matched_by,
                            "reason": body.reason,
                        },
                    },
                    ctx.tier,
                )

            cur.execute(
                "UPDATE social.post SET "
                "  match_method = 'manual_dismissed', "
                "  matched_by = %s, "
                "  matched_at = NOW() "
                "WHERE message_id = %s",
                (body.matched_by, message_id),
            )
            conn.commit()

    LINK_COUNTER.labels(action="dismiss", outcome="dismissed").inc()
    return mask_pii_for_tier(
        {
            "status": "ok",
            "message_id": message_id,
            "match_method": "manual_dismissed",
            "matched_by": body.matched_by,
            "matched_at": datetime.now(timezone.utc).isoformat(),
            "reason": body.reason,
            "dry_run": False,
        },
        ctx.tier,
    )
