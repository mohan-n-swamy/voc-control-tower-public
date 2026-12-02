"""voc_complaints_api routes — Phase 1a read endpoints over
`voc_complaints.case` + `voc_complaints.case_action`.

All /v1/* gated by X-Internal-Key. Reader role: voc_orchestrator
(spec §3.2 grants SELECT all + 35-col PATCH allowlist; Phase 1a
only consumes the SELECT half).

5 endpoints in this phase (Phase 1b adds /full + kanban +
assign/PATCH + transitions; Phase 1c adds reflector ingest +
sheet flush + CAPA webhook).

Spec: docs/plans/m16-voc-complaints-stage1.md §7.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from prometheus_client import Counter, Histogram

from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.services.voc_complaints_api.schemas import (
    ALLOWED_PIPELINE_STATUSES,
    ALLOWED_SOURCES,
    Case,
    CaseListResponse,
    RequestCasesResponse,
)
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

# Service id stamped into rbac.access_log.service for every audit row
# emitted from this module. Read once, written N times per request.
_SERVICE = "voc-complaints-api"

router = APIRouter(prefix="/v1/voc", tags=["voc_complaints"])
logger = logging.getLogger("voc-complaints-api")


# --------------------------------------------------------------------------- #
# Dual-sink audit helper (DPDPA compliance — matches routes_queue.py byte-for-byte)
# --------------------------------------------------------------------------- #


def _emit_access_log(
    *,
    ctx: AccessContext,
    endpoint: str,
    notes: str,
    request_id_context: str,
    pii_field: str = "customer_name",
    status_code: int = 200,
) -> None:
    """Write to BOTH audit sinks in one transaction.

    Sink 1: rbac.access_log  (M24 RBAC access log via log_access)
    Sink 2: audit.pii_access (M18 PII audit log via audit.log_reveal SECURITY DEFINER)

    Both sinks receive a row regardless of tier — DPDPA compliance requires
    logging WHO accessed the case AND what tier they had, even for masked
    (org_viewer) reads.  Mirrors the canonical pattern established by
    routes_full.py / routes_queue.py / routes_search.py (commit 71eb07f).

    routes.py BASE routes are the heaviest-traffic PII surfaces (workbench
    polls /v1/voc/case/{id}, /v1/voc/cases, /v1/voc/case/by-request/{rid},
    /v1/voc/case/by-source/{source}/{pk} on every page load). Prior to this,
    only Sink 1 was written — meaning DPDPA audit trail was incomplete on
    the highest-volume routes.

    Failure is best-effort: log + swallow so the audit insert never blocks
    the response.
    """
    pii_revealed = ctx.tier != "org_viewer"
    reason = f"base-route read: endpoint={endpoint} tier={ctx.tier}" + (" (pii_masked)" if not pii_revealed else "")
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
                # voc_orchestrator role has EXECUTE per mig 062. Case rows
                # carry customer_name/customer_promised/investigation_notes
                # free-text fields that may contain customer PII; mask_pii_for_tier
                # scrubs them for org_viewer. accessor_role records the tier so
                # reviewers distinguish masked vs full reveal.
                cur.execute(
                    """
                    SELECT audit.log_reveal(
                        %s, %s, %s,
                        NULL, NULL, NULL,
                        %s, NULL, %s
                    )
                    """,
                    (
                        pii_field,  # p_field
                        ctx.email,  # p_accessor
                        ctx.tier,  # p_accessor_role
                        request_id_context,  # p_request_id_context
                        reason,  # p_reason
                    ),
                )
            conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "access_log_insert_failed",
            extra={"endpoint": endpoint, "error": str(e)[:200]},
        )


# --------------------------------------------------------------------------- #
# Constants                                                                     #
# --------------------------------------------------------------------------- #

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

# Full column projection — order MUST stay stable; tests rely on dict_zip
# from cur.description. Mirrors mig 076 `voc_complaints.case` exactly.
_CASE_COLS = """
    voc_case_id, source, source_pk,
    request_id, customer_id, specialist_id, ticket_id, legacy_complaint_id,
    received_at,
    voc_category, voc_subcategory, voc_category_source, voc_category_confidence,
    sentiment, summary,
    fatal_flag, error_flag, flagged_reasons,
    pipeline_status, assigned_to, assigned_at,
    pre_call_enrichment_at, call_attempted_at, call_completed_at,
    investigation_notes, customer_sentiment_post_call,
    corrective_action, preventive_action, immediate_corrective_action,
    rca_complete_at, rca_disposition,
    sheet_presence, request_id_source,
    customer_promised,
    capa_handoff_id, capa_handoff_at, capa_completed_at, capa_summary,
    capa_department, capa_is_systemic, capa_root_cause_draft,
    capa_root_cause_depth, capa_supporting_evidence_links,
    capa_owner_email, capa_due_date, capa_customers_affected,
    capa_monetary_impact, capa_sla_breaches, capa_iap_action_applied,
    capa_penalty_type, capa_penalty_amount_inr,
    capa_penalty_points_applied, capa_evidence_excerpt, capa_auto_export,
    capa_corrective_action_captured_at,
    manual_TelephonyProvider_s3_url, manual_request_id_entered_at,
    manual_customer_id_entered_at, manual_specialist_id_entered_at,
    clarity_verdict, clarity_decided_at, clarity_decided_by,
    customer_promise_items,
    llm_cost_usd_total, llm_model, llm_provider,
    capture_issue_flag, capture_issue_reasons,
    email_send_undo_until,
    resolved_at, closed_at, email_sent_at,
    city, channel, complaint_source_label,
    sheet_appended_at, sheet_appended_row,
    last_human_edit_at,
    last_action_at, inserted_at, refreshed_at, version,
    case_url_slug
"""

# --------------------------------------------------------------------------- #
# Metrics                                                                       #
# --------------------------------------------------------------------------- #

REQ_COUNTER = Counter(
    "voc_complaints_api_requests_total",
    "voc_complaints_api request count by endpoint + status",
    ["endpoint", "status"],
)

REQ_LATENCY = Histogram(
    "voc_complaints_api_request_latency_seconds",
    "voc_complaints_api request latency seconds by endpoint",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


def _row_to_dict(cur, row) -> dict[str, Any]:
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


# --------------------------------------------------------------------------- #
# GET /v1/voc/case/{voc_case_id}                                                #
# --------------------------------------------------------------------------- #


@router.get(
    "/case/{voc_case_id}",
    summary="Bare case row by voc_case_id",
    response_model=Case,
    dependencies=[Depends(require_internal_key)],
)
async def case_get(
    voc_case_id: int = Path(..., ge=1, description="voc_complaints.case PK"),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    sql = f"SELECT {_CASE_COLS} FROM voc_complaints.case " "WHERE voc_case_id = %s"
    with REQ_LATENCY.labels(endpoint="case_get").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (voc_case_id,))
                row = cur.fetchone()
                if row is None:
                    REQ_COUNTER.labels(endpoint="case_get", status="404").inc()
                    raise HTTPException(
                        status_code=404,
                        detail=f"voc_case_id={voc_case_id} not found in voc_complaints.case",
                    )
                data = _row_to_dict(cur, row)

    # Dual-sink audit outside the DB read block — DPDPA compliance.
    # Sink 1 (rbac.access_log) + Sink 2 (audit.pii_access) both written
    # regardless of tier; org_viewer masked reads are still logged.
    _emit_access_log(
        ctx=ctx,
        endpoint=f"/v1/voc/case/{voc_case_id}",
        notes=f"voc_complaints.case.read:{voc_case_id}",
        request_id_context=f"voc_case_id:{voc_case_id}",
    )

    REQ_COUNTER.labels(endpoint="case_get", status="200").inc()
    return mask_pii_for_tier(data, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/voc/case/by-source/{source}/{source_pk}                               #
# --------------------------------------------------------------------------- #


@router.get(
    "/case/by-source/{source}/{source_pk}",
    summary="Click-through lookup by (source, source_pk) — the UNIQUE key",
    response_model=Case,
    dependencies=[Depends(require_internal_key)],
)
async def case_by_source(
    source: str = Path(..., description=f"One of: {', '.join(ALLOWED_SOURCES)}"),
    source_pk: str = Path(..., min_length=1, description="natural-key from source"),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    if source not in ALLOWED_SOURCES:
        REQ_COUNTER.labels(endpoint="case_by_source", status="400").inc()
        raise HTTPException(
            status_code=400,
            detail=(f"Unknown source='{source}'. " f"Allowed: {', '.join(ALLOWED_SOURCES)}"),
        )

    sql = f"SELECT {_CASE_COLS} FROM voc_complaints.case " "WHERE source = %s AND source_pk = %s"
    with REQ_LATENCY.labels(endpoint="case_by_source").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (source, source_pk))
                row = cur.fetchone()
                if row is None:
                    REQ_COUNTER.labels(endpoint="case_by_source", status="404").inc()
                    raise HTTPException(
                        status_code=404,
                        detail=(f"No case for source='{source}', source_pk='{source_pk}' " "in voc_complaints.case"),
                    )
                data = _row_to_dict(cur, row)

    # Dual-sink audit outside the DB read block — DPDPA compliance.
    _emit_access_log(
        ctx=ctx,
        endpoint=f"/v1/voc/case/by-source/{source}/{source_pk}",
        notes=f"voc_complaints.case.by_source:{source}:{source_pk}",
        request_id_context=f"source:{source}:{source_pk}",
    )

    REQ_COUNTER.labels(endpoint="case_by_source", status="200").inc()
    return mask_pii_for_tier(data, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/voc/case/by-request/{request_id}                                      #
# --------------------------------------------------------------------------- #


@router.get(
    "/case/by-request/{request_id}",
    summary="All cases for a single request_id (across all sources)",
    response_model=RequestCasesResponse,
    dependencies=[Depends(require_internal_key)],
)
async def case_by_request(
    request_id: str = Path(..., min_length=1, max_length=64),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    sql = f"SELECT {_CASE_COLS} FROM voc_complaints.case " "WHERE request_id = %s " "ORDER BY received_at DESC"
    with REQ_LATENCY.labels(endpoint="case_by_request").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (request_id,))
                rows = [_row_to_dict(cur, r) for r in cur.fetchall()]

    # Dual-sink audit outside the DB read block — DPDPA compliance.
    _emit_access_log(
        ctx=ctx,
        endpoint=f"/v1/voc/case/by-request/{request_id}",
        notes=f"voc_complaints.case.by_request:{request_id}",
        request_id_context=f"request_id:{request_id}",
    )

    REQ_COUNTER.labels(endpoint="case_by_request", status="200").inc()
    payload: dict[str, Any] = {
        "request_id": request_id,
        "count": len(rows),
        "cases": rows,
    }
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/voc/cases — list filter                                               #
# --------------------------------------------------------------------------- #


@router.get(
    "/cases",
    summary="List cases with filters (specialist_id, customer_id, request_id, since, source, status, assigned_to)",
    response_model=CaseListResponse,
    dependencies=[Depends(require_internal_key)],
)
async def cases_list(
    specialist_id: Optional[int] = Query(None, ge=1),
    customer_id: Optional[int] = Query(None, ge=1),
    request_id: Optional[str] = Query(None, min_length=1, max_length=64),
    since: Optional[str] = Query(
        None,
        description="ISO-8601 timestamp; returns cases with received_at >= since",
    ),
    source: Optional[str] = Query(
        None,
        description=("Comma-separated source list. " f"Allowed values: {', '.join(ALLOWED_SOURCES)}"),
    ),
    status: Optional[str] = Query(
        None,
        description=(
            "Comma-separated pipeline_status list. " f"Allowed values: {', '.join(ALLOWED_PIPELINE_STATUSES)}"
        ),
    ),
    assigned_to: Optional[str] = Query(None, max_length=256),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []

    if specialist_id is not None:
        clauses.append("specialist_id = %s")
        params.append(specialist_id)
    if customer_id is not None:
        clauses.append("customer_id = %s")
        params.append(customer_id)
    if request_id is not None:
        clauses.append("request_id = %s")
        params.append(request_id)
    if since is not None:
        clauses.append("received_at >= %s")
        params.append(since)
    if assigned_to is not None:
        clauses.append("assigned_to = %s")
        params.append(assigned_to)

    if source is not None:
        sources = [s.strip() for s in source.split(",") if s.strip()]
        unknown = [s for s in sources if s not in ALLOWED_SOURCES]
        if unknown:
            REQ_COUNTER.labels(endpoint="cases_list", status="400").inc()
            raise HTTPException(
                status_code=400,
                detail=(f"Unknown source(s): {', '.join(unknown)}. " f"Allowed: {', '.join(ALLOWED_SOURCES)}"),
            )
        # ANY(%s) with a list param — never string-concat (spec DO §3)
        clauses.append("source = ANY(%s)")
        params.append(sources)

    if status is not None:
        statuses = [s.strip() for s in status.split(",") if s.strip()]
        unknown = [s for s in statuses if s not in ALLOWED_PIPELINE_STATUSES]
        if unknown:
            REQ_COUNTER.labels(endpoint="cases_list", status="400").inc()
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unknown status(es): {', '.join(unknown)}. " f"Allowed: {', '.join(ALLOWED_PIPELINE_STATUSES)}"
                ),
            )
        clauses.append("pipeline_status = ANY(%s)")
        params.append(statuses)

    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"SELECT {_CASE_COLS} FROM voc_complaints.case " f"{where} " "ORDER BY received_at DESC " "LIMIT %s OFFSET %s"
    params_final: list[Any] = list(params) + [limit, offset]

    with REQ_LATENCY.labels(endpoint="cases_list").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params_final)
                rows = [_row_to_dict(cur, r) for r in cur.fetchall()]

    # Filter slug is a stable hash of the filter set — keeps the
    # audit row searchable without leaking PII into notes.
    _filter_hash = hex(
        abs(
            hash(
                (
                    specialist_id,
                    customer_id,
                    request_id,
                    since,
                    source,
                    status,
                    assigned_to,
                    limit,
                    offset,
                )
            )
        )
        & 0xFFFFFFFF
    )[2:]
    # Dual-sink audit outside the DB read block — DPDPA compliance.
    _emit_access_log(
        ctx=ctx,
        endpoint="/v1/voc/cases",
        notes=f"voc_complaints.cases.list:filter={_filter_hash}",
        request_id_context=f"cases.list:filter={_filter_hash}",
    )

    REQ_COUNTER.labels(endpoint="cases_list", status="200").inc()
    payload: dict[str, Any] = {
        "count": len(rows),
        "limit": limit,
        "offset": offset,
        "cases": rows,
    }
    return mask_pii_for_tier(payload, ctx.tier)
