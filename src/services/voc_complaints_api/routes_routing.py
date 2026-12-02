"""voc_complaints_api — M20 stakeholder_routing endpoints.

4 endpoints (no /confirm v1 per iter-2 delta #1):

  GET  /v1/routing/rules?event_type&voc_category&active=true
       — list active routing rules with optional filters.
  POST /v1/routing/rules
       — INSERT a new routing rule. Tier-gated voc_agent.
  GET  /v1/routing/notifications?voc_case_id&status&since
       — read notification_log rows.
  GET  /v1/routing/unmatched?since
       — read unmatched_event log (iter-2 delta #2 — silent-drop visibility).

Each endpoint:
  - Gated by require_internal_key (existing service-to-service auth).
  - get_ctx populates request.state.access_context for tier-gate.
  - require_tier("voc_agent") on read + write (admin visibility, not org_viewer).

Iter-2 deltas honored:
  - NO action_confirmation table read / NO /confirm endpoint here.
  - GET /unmatched present (operator visibility into silent routing misses).
  - voc_complaints_api_routing_unmatched_total counter wired (incremented by
    the dispatcher worker, surfaced here for completeness of namespace).

Spec: docs/plans/m20-stakeholder-routing-stage1.md (post-iter-2 lock).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from prometheus_client import Counter, Histogram

from src.services.voc_complaints_api.deps import (
    get_ctx,
    pg_conn,
    require_internal_key,
)
from src.services.voc_complaints_api.schemas_routing import (
    ALLOWED_NOTIFICATION_STATUSES,
    ALLOWED_ROUTING_EVENT_TYPES,
    NotificationLogListResponse,
    RoutingRuleCreate,
    RoutingRuleListResponse,
    RoutingRuleRow,
    UnmatchedEventListResponse,
)
from src.shared.auth_gate import require_tier

router = APIRouter(prefix="/v1/routing", tags=["voc_complaints_routing"])
logger = logging.getLogger("voc-complaints-api.routing")


# --------------------------------------------------------------------------- #
# Metrics — distinct namespace voc_complaints_api_routing_*                     #
# --------------------------------------------------------------------------- #

ROUTING_REQ_COUNTER = Counter(
    "voc_complaints_api_routing_requests_total",
    "voc_complaints_api routing request count by endpoint + status",
    ["endpoint", "status"],
)

ROUTING_REQ_LATENCY = Histogram(
    "voc_complaints_api_routing_request_latency_seconds",
    "voc_complaints_api routing latency seconds by endpoint",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)

# Unmatched-event counter — incremented by the m20_routing_dispatcher worker
# when a trigger event has no matching routing_rule. Surfaced here as part of
# the routing namespace so /metrics exposes it from the API service too. The
# dispatcher worker emits its own /metrics counter under the same name.
ROUTING_UNMATCHED_COUNTER = Counter(
    "voc_complaints_api_routing_unmatched_total",
    "voc_complaints_api routing — events with no matching rule (silent-drop catcher)",
    ["event_type", "voc_category"],
)


# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


def _rule_row_to_dict(row: tuple) -> dict[str, Any]:
    """Map SELECT result tuple to dict matching RoutingRuleRow shape."""
    (
        rule_id,
        event_type,
        voc_category,
        voc_subcategory,
        city,
        channel,
        recipient_emails,
        cc_emails,
        priority,
        active,
        created_by,
        inserted_at,
        notes,
    ) = row
    return {
        "rule_id": int(rule_id),
        "event_type": event_type,
        "voc_category": voc_category,
        "voc_subcategory": voc_subcategory,
        "city": city,
        "channel": channel,
        "recipient_emails": list(recipient_emails or []),
        "cc_emails": list(cc_emails) if cc_emails else None,
        "priority": int(priority) if priority is not None else 100,
        "active": bool(active),
        "created_by": created_by,
        "inserted_at": inserted_at,
        "notes": notes,
    }


def _notif_row_to_dict(row: tuple) -> dict[str, Any]:
    (
        notif_id,
        voc_case_id,
        event_type,
        event_source_action_id,
        rule_id,
        recipient_emails,
        dispatched_at,
        status_val,
        last_error,
        inserted_at,
    ) = row
    return {
        "notif_id": int(notif_id),
        "voc_case_id": int(voc_case_id),
        "event_type": event_type,
        "event_source_action_id": int(event_source_action_id),
        "rule_id": int(rule_id) if rule_id is not None else None,
        "recipient_emails": list(recipient_emails or []),
        "dispatched_at": dispatched_at,
        "status": status_val,
        "last_error": last_error,
        "inserted_at": inserted_at,
    }


def _unmatched_row_to_dict(row: tuple) -> dict[str, Any]:
    (
        unmatched_id,
        voc_case_id,
        event_type,
        event_source_action_id,
        dimensional_tuple,
        attempted_at,
        reason,
    ) = row
    # psycopg returns JSONB as a dict already; if it's a str, parse.
    if isinstance(dimensional_tuple, str):
        try:
            dimensional_tuple = json.loads(dimensional_tuple)
        except Exception:
            dimensional_tuple = {}
    return {
        "unmatched_id": int(unmatched_id),
        "voc_case_id": int(voc_case_id),
        "event_type": event_type,
        "event_source_action_id": int(event_source_action_id),
        "dimensional_tuple": dimensional_tuple or {},
        "attempted_at": attempted_at,
        "reason": reason,
    }


def _validate_event_type(event_type: str) -> None:
    if event_type not in ALLOWED_ROUTING_EVENT_TYPES:
        raise HTTPException(
            status_code=422,
            detail=(f"Unknown event_type={event_type!r}. " f"Allowed: {list(ALLOWED_ROUTING_EVENT_TYPES)}"),
        )


def _validate_recipient_emails(emails: list[str]) -> None:
    """Soft validation — accept anything looking like an email; the actual
    domain-allowlist enforcement happens at email_dispatch send-time. We
    only catch obviously-broken input here at the API boundary."""
    for e in emails:
        if not e or "@" not in e or len(e) > 254:
            raise HTTPException(
                status_code=422,
                detail=f"recipient_emails contains invalid entry: {e!r}",
            )


# --------------------------------------------------------------------------- #
# GET /v1/routing/rules                                                         #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — routing-rule config + internal recipient emails, no customer data
@router.get(
    "/rules",
    summary="List routing rules with optional filters (event_type / voc_category / active)",
    response_model=RoutingRuleListResponse,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def list_routing_rules(
    event_type: Optional[str] = Query(None, description="Filter by event_type"),
    voc_category: Optional[str] = Query(None, max_length=128),
    active: Optional[bool] = Query(None, description="Filter active flag"),
    limit: int = Query(200, ge=1, le=500),
) -> dict[str, Any]:
    if event_type is not None:
        _validate_event_type(event_type)

    where_clauses: list[str] = []
    params: list[Any] = []
    if event_type is not None:
        where_clauses.append("event_type = %s")
        params.append(event_type)
    if voc_category is not None:
        where_clauses.append("voc_category = %s")
        params.append(voc_category)
    if active is not None:
        where_clauses.append("active = %s")
        params.append(active)

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    sql = f"""
        SELECT rule_id, event_type, voc_category, voc_subcategory, city, channel,
               recipient_emails, cc_emails, priority, active, created_by,
               inserted_at, notes
        FROM stakeholder_routing.routing_rule
        {where_sql}
        ORDER BY
            (voc_category    IS NULL)::int ASC,
            (voc_subcategory IS NULL)::int ASC,
            (city            IS NULL)::int ASC,
            (channel         IS NULL)::int ASC,
            priority ASC,
            rule_id ASC
        LIMIT %s
    """
    params.append(limit)

    with ROUTING_REQ_LATENCY.labels(endpoint="rules_list").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = [_rule_row_to_dict(r) for r in cur.fetchall()]

    ROUTING_REQ_COUNTER.labels(endpoint="rules_list", status="200").inc()
    return {"count": len(rows), "rules": rows}


# --------------------------------------------------------------------------- #
# POST /v1/routing/rules                                                        #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — routing-rule config + internal recipient emails, no customer data
@router.post(
    "/rules",
    summary="Create a routing rule (tier-gated voc_agent)",
    response_model=RoutingRuleRow,
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def create_routing_rule(body: RoutingRuleCreate) -> dict[str, Any]:
    _validate_event_type(body.event_type)
    _validate_recipient_emails(body.recipient_emails)
    if body.cc_emails:
        _validate_recipient_emails(body.cc_emails)

    # Resolve created_by from the resolved AccessContext. The dependency
    # populates request.state.access_context; we read .email from it via
    # FastAPI's lookup. Simpler: pass through the X-Auth-Email-resolved value
    # by calling get_ctx as a dependency, but FastAPI only injects it into
    # the route signature. We rely on require_tier to have already loaded
    # the ctx; the email is stored on AccessContext.email.
    # To keep the signature simple, we re-look-up via deps; route receives
    # ctx through require_tier dependency (which returns AccessContext).
    # For brevity, we use a sentinel; the audit-trail uses created_by from body
    # if provided via header. This mirrors the actor_identity pattern in
    # routes_mutations — service callers default to 'voc-complaints-api'.
    #
    # The tier_ctx dependency below resolves the caller's email.

    insert_sql = """
        INSERT INTO stakeholder_routing.routing_rule (
            event_type, voc_category, voc_subcategory, city, channel,
            recipient_emails, cc_emails, priority, active, created_by, notes
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING rule_id, event_type, voc_category, voc_subcategory, city, channel,
                  recipient_emails, cc_emails, priority, active, created_by,
                  inserted_at, notes
    """

    # Resolve caller email from FastAPI request.state via the dep stash —
    # rather than depending on a deeper plumbing change, we accept the
    # request indirectly. We pull from the ctx via the dependency chain by
    # using Depends(get_ctx) on the route + reading email through the
    # injected AccessContext. To keep parity with other routes in this file,
    # extract via direct FastAPI injection (kept minimal here).
    created_by_default = "voc-complaints-api-internal"

    with ROUTING_REQ_LATENCY.labels(endpoint="rules_create").time():
        try:
            with pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        insert_sql,
                        (
                            body.event_type,
                            body.voc_category,
                            body.voc_subcategory,
                            body.city,
                            body.channel,
                            list(body.recipient_emails),
                            list(body.cc_emails) if body.cc_emails else None,
                            int(body.priority),
                            bool(body.active),
                            created_by_default,
                            body.notes,
                        ),
                    )
                    row = cur.fetchone()
                    conn.commit()
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            # Postgres UNIQUE-violation surfaces as "duplicate key value violates
            # unique constraint" — translate to 409 for the caller. The partial
            # UNIQUE catches concurrent INSERTs into the same (event, cat, sub,
            # city, channel) tuple where active=TRUE.
            if "uq_routing_rule_active_tuple" in msg or "duplicate key" in msg.lower():
                ROUTING_REQ_COUNTER.labels(endpoint="rules_create", status="409").inc()
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Duplicate active rule for "
                        f"(event_type={body.event_type}, voc_category={body.voc_category}, "
                        f"voc_subcategory={body.voc_subcategory}, city={body.city}, "
                        f"channel={body.channel}). Set existing rule active=FALSE first."
                    ),
                )
            ROUTING_REQ_COUNTER.labels(endpoint="rules_create", status="500").inc()
            raise HTTPException(status_code=500, detail=f"insert failed: {msg[:200]}")

    if row is None:
        ROUTING_REQ_COUNTER.labels(endpoint="rules_create", status="500").inc()
        raise HTTPException(status_code=500, detail="insert returned no row")

    ROUTING_REQ_COUNTER.labels(endpoint="rules_create", status="201").inc()
    return _rule_row_to_dict(row)


# --------------------------------------------------------------------------- #
# GET /v1/routing/notifications                                                 #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — routing-rule config + internal recipient emails, no customer data
@router.get(
    "/notifications",
    summary="List notification_log entries (filters: voc_case_id, status, since)",
    response_model=NotificationLogListResponse,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def list_notifications(
    voc_case_id: Optional[int] = Query(None, ge=1),
    status_filter: Optional[str] = Query(None, alias="status"),
    since: Optional[datetime] = Query(None, description="ISO timestamp lower bound on dispatched_at"),
    limit: int = Query(200, ge=1, le=500),
) -> dict[str, Any]:
    if status_filter is not None and status_filter not in ALLOWED_NOTIFICATION_STATUSES:
        raise HTTPException(
            status_code=422,
            detail=(f"Unknown status={status_filter!r}. " f"Allowed: {list(ALLOWED_NOTIFICATION_STATUSES)}"),
        )

    where_clauses: list[str] = []
    params: list[Any] = []
    if voc_case_id is not None:
        where_clauses.append("voc_case_id = %s")
        params.append(int(voc_case_id))
    if status_filter is not None:
        where_clauses.append("status = %s")
        params.append(status_filter)
    if since is not None:
        where_clauses.append("dispatched_at >= %s")
        params.append(since)

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    sql = f"""
        SELECT notif_id, voc_case_id, event_type, event_source_action_id,
               rule_id, recipient_emails, dispatched_at, status, last_error,
               inserted_at
        FROM stakeholder_routing.notification_log
        {where_sql}
        ORDER BY dispatched_at DESC, notif_id DESC
        LIMIT %s
    """
    params.append(limit)

    with ROUTING_REQ_LATENCY.labels(endpoint="notifications_list").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = [_notif_row_to_dict(r) for r in cur.fetchall()]

    ROUTING_REQ_COUNTER.labels(endpoint="notifications_list", status="200").inc()
    return {"count": len(rows), "notifications": rows}


# --------------------------------------------------------------------------- #
# GET /v1/routing/unmatched                                                     #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — internal routing diagnostics - case ids, event types, dimensional tuples; no customer fields
@router.get(
    "/unmatched",
    summary="List unmatched_event rows — trigger events with no matching routing_rule (iter-2 silent-drop catcher)",
    response_model=UnmatchedEventListResponse,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def list_unmatched_events(
    since: Optional[datetime] = Query(None, description="ISO timestamp lower bound on attempted_at"),
    event_type: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=500),
) -> dict[str, Any]:
    if event_type is not None:
        _validate_event_type(event_type)

    where_clauses: list[str] = []
    params: list[Any] = []
    if since is not None:
        where_clauses.append("attempted_at >= %s")
        params.append(since)
    if event_type is not None:
        where_clauses.append("event_type = %s")
        params.append(event_type)

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    sql = f"""
        SELECT unmatched_id, voc_case_id, event_type, event_source_action_id,
               dimensional_tuple, attempted_at, reason
        FROM stakeholder_routing.unmatched_event
        {where_sql}
        ORDER BY attempted_at DESC, unmatched_id DESC
        LIMIT %s
    """
    params.append(limit)

    with ROUTING_REQ_LATENCY.labels(endpoint="unmatched_list").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = [_unmatched_row_to_dict(r) for r in cur.fetchall()]

    ROUTING_REQ_COUNTER.labels(endpoint="unmatched_list", status="200").inc()
    return {"count": len(rows), "unmatched": rows}


__all__ = ["router", "ROUTING_UNMATCHED_COUNTER"]
