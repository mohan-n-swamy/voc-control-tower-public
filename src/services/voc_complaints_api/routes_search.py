"""voc_complaints_api Phase 2 — M25 search v1-slim.

6 DIRECT-lookup endpoints — no FTS, no facets, no ranking. The point
of v1-slim is one-hop disambiguation: feed the workbench's "Search"
box just enough to bounce the user into the matching case detail page.

Endpoints
---------
  GET /v1/search/case/{voc_case_id}              — PK lookup
  GET /v1/search/by-request-id/{request_id}      — all cases for one request_id
  GET /v1/search/by-mobile-last4?last4=1234      — customer_safe → cases (30d)
  GET /v1/search/by-ticket-id/{ticket_id}        — direct case.ticket_id
  GET /v1/search/by-social-post-id/{post_id}     — source='social' + source_pk
  GET /v1/search/by-customer-name?q=...&limit=20 — ILIKE on customer_safe.name (90d)

Auth: every route Depends(get_ctx) + Depends(require_internal_key).
PII: org_viewer payloads pass through mask_pii_for_tier; voc_agent
+ stakeholder see raw values.

Out of v1 (v1.1+): comment FTS, date-range combinator, hub/city/category
facets, scoring/ranking.

Spec: docs/plans/module-rebuild-canon-2026-05-13.md row 25.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from prometheus_client import Counter, Histogram

from src.lib.phone_e164 import normalize_to_e164
from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.services.voc_complaints_api.routes import _CASE_COLS, _row_to_dict
from src.services.voc_complaints_api.schemas_search import (
    SearchByEmpCodeResponse,
    SearchByMobileResponse,
    SearchByNameResponse,
    SearchCasesResponse,
    SearchSingleResponse,
)
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

router = APIRouter(prefix="/v1/search", tags=["voc_complaints_search"])
logger = logging.getLogger("voc-complaints-api.search")

# --------------------------------------------------------------------------- #
# Constants                                                                     #
# --------------------------------------------------------------------------- #

# Windows are intentionally hard-coded for v1-slim. v1.1 makes them
# query-param controllable behind a date-range combinator.
MOBILE_WINDOW_DAYS = 30
NAME_WINDOW_DAYS = 90

NAME_DEFAULT_LIMIT = 20
NAME_MAX_LIMIT = 50

# Cap fanout from the customer-set → cases sub-query so a shared mobile
# (or ambiguous name) cannot pull thousands of cases into one response.
CASES_PER_LOOKUP_CAP = 200


# --------------------------------------------------------------------------- #
# Metrics — distinct namespace per spec wire-up                                 #
# --------------------------------------------------------------------------- #

REQ_COUNTER = Counter(
    "voc_complaints_api_search_requests_total",
    "voc_complaints_api M25 search request count by endpoint + status",
    ["endpoint", "status"],
)

# M25 iter-2 Q3 G-guard — new counter with tier label so operators can
# observe org_viewer vs voc_agent traffic mix. Distinct counter name
# (not a label-set change on REQ_COUNTER) to avoid Prometheus collision
# on existing dashboards.
REQ_COUNTER_BY_TIER = Counter(
    "voc_complaints_api_search_requests_by_tier_total",
    "voc_complaints_api M25 search request count by endpoint + status + tier",
    ["endpoint", "status", "tier"],
)

REQ_LATENCY = Histogram(
    "voc_complaints_api_search_request_latency_seconds",
    "voc_complaints_api M25 search latency seconds by endpoint",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


def _emit_access_log(
    *,
    ctx: AccessContext,
    endpoint: str,
    notes: str,
    pii_field: str = "customer_name",
    status_code: int = 200,
) -> None:
    """Write to BOTH audit sinks in one transaction.

    Sink 1: rbac.access_log  (M24 RBAC access log via log_access)
    Sink 2: audit.pii_access (M18 PII audit log via audit.log_reveal SECURITY DEFINER)

    Both sinks receive a row regardless of tier — DPDPA compliance requires
    logging WHO accessed search results AND what tier they had, even for
    masked (org_viewer) reads. Search endpoints return case rows (which
    carry customer_name) and customer_safe rows (customer_name + mobile_last4).

    Failure is best-effort: log + swallow so the audit insert never blocks
    the response.
    """
    pii_revealed = ctx.tier != "org_viewer"
    reason = f"search-read: endpoint={endpoint} tier={ctx.tier}" + (" (pii_masked)" if not pii_revealed else "")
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
                # voc_orchestrator role has EXECUTE per mig 062.  Search endpoints
                # return customer_name and mobile_last4 from customer_safe — both
                # are PII surfaces even in masked form (last4 + name combination
                # can identify individuals). accessor_role carries the tier so
                # reviewers can distinguish org_viewer (masked) from voc_agent
                # (full reveal).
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
                        endpoint,  # p_request_id_context
                        reason,  # p_reason
                    ),
                )
            conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "access_log_insert_failed",
            extra={"endpoint": endpoint, "error": str(e)[:200]},
        )


_SERVICE = "voc-complaints-api"


def _bump(endpoint: str, status: str, tier: Optional[str]) -> None:
    """Increment both legacy + tier-labelled counters in one call."""
    REQ_COUNTER.labels(endpoint=endpoint, status=status).inc()
    REQ_COUNTER_BY_TIER.labels(
        endpoint=endpoint,
        status=status,
        tier=tier or "unknown",
    ).inc()


def _escape_like(s: str) -> str:
    """Escape SQL LIKE/ILIKE wildcards so user input cannot inject a pattern.

    Order matters: escape backslash first, then `%` and `_`. Pair with
    ``ESCAPE '\\'`` in the SQL clause so Postgres treats the escaped
    sequences as literals. Without this, q=``%`` becomes ``%%%`` and
    matches every customer in the table (191K-row scan = DoS).
    """
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# --------------------------------------------------------------------------- #
# GET /v1/search/case/{voc_case_id}                                             #
# --------------------------------------------------------------------------- #


@router.get(
    "/case/{voc_case_id}",
    summary="Direct PK lookup — returns one case",
    response_model=SearchSingleResponse,
    dependencies=[Depends(require_internal_key)],
)
def search_case(
    voc_case_id: int = Path(..., ge=1, description="voc_complaints.case PK"),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    sql = f"SELECT {_CASE_COLS} FROM voc_complaints.case WHERE voc_case_id = %s"
    with REQ_LATENCY.labels(endpoint="search_case").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (voc_case_id,))
                row = cur.fetchone()
                if row is None:
                    _bump("search_case", "404", ctx.tier)
                    raise HTTPException(
                        status_code=404,
                        detail=f"voc_case_id={voc_case_id} not found",
                    )
                case_row = _row_to_dict(cur, row)

    _bump("search_case", "200", ctx.tier)
    _emit_access_log(
        ctx=ctx,
        endpoint=f"/v1/search/case/{voc_case_id}",
        notes=f"voc_complaints.search.case:{voc_case_id}",
        pii_field="customer_name",
    )
    payload: dict[str, Any] = {
        "mode": "case_id",
        "query": str(voc_case_id),
        "case": case_row,
    }
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/search/by-request-id/{request_id}                                     #
# --------------------------------------------------------------------------- #


@router.get(
    "/by-request-id/{request_id}",
    summary="All cases for one request_id (across all sources)",
    response_model=SearchCasesResponse,
    dependencies=[Depends(require_internal_key)],
)
def search_by_request_id(
    request_id: str = Path(..., min_length=1, max_length=64),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    # request_id keeps its city prefix verbatim (per feedback_request_id_city_prefix_
    # is_segment_key, 2026-05-14: 37 cross-city numeric collisions known —
    # stripping the prefix silently merges different orders).
    sql = (
        f"SELECT {_CASE_COLS} FROM voc_complaints.case "
        "WHERE request_id = %s "
        "ORDER BY received_at DESC "
        "LIMIT %s"
    )
    with REQ_LATENCY.labels(endpoint="search_by_request_id").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (request_id, CASES_PER_LOOKUP_CAP))
                rows = [_row_to_dict(cur, r) for r in cur.fetchall()]

    _bump("search_by_request_id", "200", ctx.tier)
    _emit_access_log(
        ctx=ctx,
        endpoint="/v1/search/by-request-id",
        notes=f"voc_complaints.search.by_request_id:{request_id}",
        pii_field="customer_name",
    )
    payload: dict[str, Any] = {
        "mode": "request_id",
        "query": request_id,
        "count": len(rows),
        "cases": rows,
    }
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/search/by-mobile-last4                                                #
# --------------------------------------------------------------------------- #


@router.get(
    "/by-mobile-last4",
    summary=(f"Customer lookup by last-4 of mobile → cases (last {MOBILE_WINDOW_DAYS}d)"),
    response_model=SearchByMobileResponse,
    dependencies=[Depends(require_internal_key)],
)
def search_by_mobile_last4(
    last4: str = Query(
        ...,
        min_length=4,
        max_length=4,
        description="Exactly 4 digits — matches customer_safe.mobile_last4",
    ),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    if not last4.isdigit():
        _bump("search_by_mobile_last4", "400", ctx.tier)
        raise HTTPException(
            status_code=400,
            detail="last4 must be exactly 4 digits",
        )

    with REQ_LATENCY.labels(endpoint="search_by_mobile_last4").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Step 1 — pull matching customers from the safe view
                cur.execute(
                    """
                    SELECT customer_id, mobile_last4, customer_name
                    FROM customer_360.customer_safe
                    WHERE mobile_last4 = %s
                    ORDER BY customer_id ASC
                    LIMIT %s
                    """,
                    (last4, CASES_PER_LOOKUP_CAP),
                )
                customer_rows = cur.fetchall()
                if not customer_rows:
                    _bump("search_by_mobile_last4", "200", ctx.tier)
                    payload = {
                        "mode": "mobile_last4",
                        "query": last4,
                        "window_days": MOBILE_WINDOW_DAYS,
                        "customers": [],
                        "cases": [],
                    }
                    return mask_pii_for_tier(payload, ctx.tier)

                customer_ids = [r[0] for r in customer_rows]
                customers = [
                    {
                        "customer_id": r[0],
                        "mobile_last4": r[1],
                        "customer_name": r[2],
                        "case_count": 0,
                    }
                    for r in customer_rows
                ]

                # Step 2 — fetch cases for those customers in the window
                cur.execute(
                    f"""
                    SELECT {_CASE_COLS}
                    FROM voc_complaints.case
                    WHERE customer_id = ANY(%s)
                      AND received_at >= NOW() - (%s || ' days')::interval
                    ORDER BY received_at DESC
                    LIMIT %s
                    """,
                    (customer_ids, MOBILE_WINDOW_DAYS, CASES_PER_LOOKUP_CAP),
                )
                cases = [_row_to_dict(cur, r) for r in cur.fetchall()]

    # Roll case counts into customers (visible in masked payload too — counts
    # are non-PII).
    counts: dict[int, int] = {}
    for c in cases:
        cid = c.get("customer_id")
        if cid is None:
            continue
        counts[cid] = counts.get(cid, 0) + 1
    for cust in customers:
        cust["case_count"] = counts.get(cust["customer_id"], 0)

    _bump("search_by_mobile_last4", "200", ctx.tier)
    _emit_access_log(
        ctx=ctx,
        endpoint="/v1/search/by-mobile-last4",
        notes=f"voc_complaints.search.by_mobile_last4:{last4}",
        pii_field="customer_name",
    )
    payload = {
        "mode": "mobile_last4",
        "query": last4,
        "window_days": MOBILE_WINDOW_DAYS,
        "customers": customers,
        "cases": cases,
    }
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/search/by-ticket-id/{ticket_id}                                       #
# --------------------------------------------------------------------------- #


@router.get(
    "/by-ticket-id/{ticket_id}",
    summary="Direct lookup by case.ticket_id (one case per ticket in v1)",
    response_model=SearchCasesResponse,
    dependencies=[Depends(require_internal_key)],
)
def search_by_ticket_id(
    ticket_id: str = Path(..., min_length=1, max_length=64),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    # ticket_id is not UNIQUE on the case table (one customer can spawn
    # multiple cases per ticket via re-open) — return ordered list, not 404.
    sql = (
        f"SELECT {_CASE_COLS} FROM voc_complaints.case " "WHERE ticket_id = %s " "ORDER BY received_at DESC " "LIMIT %s"
    )
    with REQ_LATENCY.labels(endpoint="search_by_ticket_id").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (ticket_id, CASES_PER_LOOKUP_CAP))
                rows = [_row_to_dict(cur, r) for r in cur.fetchall()]

    _bump("search_by_ticket_id", "200", ctx.tier)
    _emit_access_log(
        ctx=ctx,
        endpoint="/v1/search/by-ticket-id",
        notes=f"voc_complaints.search.by_ticket_id:{ticket_id}",
        pii_field="customer_name",
    )
    payload = {
        "mode": "ticket_id",
        "query": ticket_id,
        "count": len(rows),
        "cases": rows,
    }
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/search/by-social-post-id/{post_id}                                    #
# --------------------------------------------------------------------------- #


@router.get(
    "/by-social-post-id/{post_id}",
    summary="Lookup by source='social' AND source_pk=post_id",
    response_model=SearchSingleResponse,
    dependencies=[Depends(require_internal_key)],
)
def search_by_social_post_id(
    post_id: str = Path(..., min_length=1, max_length=128),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    # (source, source_pk) is UNIQUE on the case table (mig 076) — at most
    # one match; 404 when absent.
    #
    # M25 iter-2 F3 verification (audit Q1 #6): the aggregator passes
    # social message_id through verbatim — see
    # src/workers/voc_complaints_aggregator.py::_map_social_row at the
    # line `source_pk=str(message_id)`. No prefixing, no stripping, no
    # case-folding. So the caller's `post_id` here must match what the
    # social-media-api exposes as `social.post.message_id` exactly. If
    # the upstream ever changes encoding, update this docstring + add a
    # round-trip test in test_voc_complaints_search.py.
    sql = f"SELECT {_CASE_COLS} FROM voc_complaints.case " "WHERE source = 'social' AND source_pk = %s"
    with REQ_LATENCY.labels(endpoint="search_by_social_post_id").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (post_id,))
                row = cur.fetchone()
                if row is None:
                    _bump("search_by_social_post_id", "404", ctx.tier)
                    raise HTTPException(
                        status_code=404,
                        detail=(f"No case for source='social', source_pk='{post_id}'"),
                    )
                case_row = _row_to_dict(cur, row)

    _bump("search_by_social_post_id", "200", ctx.tier)
    _emit_access_log(
        ctx=ctx,
        endpoint="/v1/search/by-social-post-id",
        notes=f"voc_complaints.search.by_social_post_id:{post_id}",
        pii_field="customer_name",
    )
    payload = {
        "mode": "social_post_id",
        "query": post_id,
        "case": case_row,
    }
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/search/by-customer-name                                               #
# --------------------------------------------------------------------------- #


@router.get(
    "/by-customer-name",
    summary=(f"Fuzzy customer_safe.name ILIKE — cases in last {NAME_WINDOW_DAYS}d"),
    response_model=SearchByNameResponse,
    dependencies=[Depends(require_internal_key)],
)
def search_by_customer_name(
    # M25 iter-2 F2: min_length bumped 2 → 3 so pg_trgm GIN index is
    # eligible for the ILIKE pattern. Trigram lookup requires ≥3-char
    # body; with 2-char tokens Postgres falls back to a full table scan
    # over 191K customers (real perf cliff, mig 057 idx_customer_name_trgm).
    q: str = Query(
        ...,
        min_length=3,
        max_length=128,
        description=(
            "ILIKE token. Minimum 3 chars so pg_trgm GIN index is " "eligible (mig 057 idx_customer_name_trgm)."
        ),
    ),
    limit: int = Query(
        NAME_DEFAULT_LIMIT,
        ge=1,
        le=NAME_MAX_LIMIT,
        description="Max customers to fan out into the case list",
    ),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    q_token = q.strip()
    if not q_token:
        _bump("search_by_customer_name", "400", ctx.tier)
        raise HTTPException(
            status_code=400,
            detail="q must contain at least one non-whitespace character",
        )

    # M25 iter-2 F1 — escape SQL LIKE wildcards in user input. Without
    # this, q="%" expands to pattern "%%%" and ILIKE matches every
    # customer in the table (191K-row scan = DoS). The ESCAPE '\\'
    # clause below tells Postgres to honour the escape sequences.
    safe_token = _escape_like(q_token)
    pattern = f"%{safe_token}%"

    with REQ_LATENCY.labels(endpoint="search_by_customer_name").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # 2026-05-17 ranking fix: customers with cases float to top.
                # Previously ORDER BY customer_name ASC meant alphabetical
                # leaders dominated and the limit cut off any with-cases
                # customers. Now ordered by case_count DESC, name ASC so
                # the pilot operator sees actionable customers first.
                cur.execute(
                    r"""
                    WITH name_matches AS (
                        SELECT customer_id, mobile_last4, customer_name
                          FROM customer_360.customer_safe
                         WHERE customer_name ILIKE %s ESCAPE '\'
                    ),
                    case_counts AS (
                        SELECT customer_id, COUNT(*)::int AS cnt
                          FROM voc_complaints.case
                         WHERE customer_id IN (SELECT customer_id FROM name_matches)
                           AND received_at >= NOW() - (%s || ' days')::interval
                         GROUP BY customer_id
                    )
                    SELECT m.customer_id, m.mobile_last4, m.customer_name,
                           COALESCE(c.cnt, 0) AS case_count
                      FROM name_matches m
                      LEFT JOIN case_counts c USING (customer_id)
                     ORDER BY COALESCE(c.cnt, 0) DESC, m.customer_name ASC, m.customer_id ASC
                     LIMIT %s
                    """,
                    (pattern, NAME_WINDOW_DAYS, limit),
                )
                customer_rows = cur.fetchall()
                if not customer_rows:
                    _bump("search_by_customer_name", "200", ctx.tier)
                    payload = {
                        "mode": "customer_name",
                        "query": q_token,
                        "window_days": NAME_WINDOW_DAYS,
                        "limit": limit,
                        "customers": [],
                        "cases": [],
                    }
                    return mask_pii_for_tier(payload, ctx.tier)

                customer_ids = [r[0] for r in customer_rows]
                customers = [
                    {
                        "customer_id": r[0],
                        "mobile_last4": r[1],
                        "customer_name": r[2],
                        "case_count": int(r[3]),
                    }
                    for r in customer_rows
                ]

                cur.execute(
                    f"""
                    SELECT {_CASE_COLS}
                    FROM voc_complaints.case
                    WHERE customer_id = ANY(%s)
                      AND received_at >= NOW() - (%s || ' days')::interval
                    ORDER BY received_at DESC
                    LIMIT %s
                    """,
                    (customer_ids, NAME_WINDOW_DAYS, CASES_PER_LOOKUP_CAP),
                )
                cases = [_row_to_dict(cur, r) for r in cur.fetchall()]
    # case_count already populated by the ranking CTE above.

    _bump("search_by_customer_name", "200", ctx.tier)
    _emit_access_log(
        ctx=ctx,
        endpoint="/v1/search/by-customer-name",
        notes=f"voc_complaints.search.by_customer_name:{q_token[:32]}",
        pii_field="customer_name",
    )
    payload = {
        "mode": "customer_name",
        "query": q_token,
        "window_days": NAME_WINDOW_DAYS,
        "limit": limit,
        "customers": customers,
        "cases": cases,
    }
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/search/by-mobile-full/{mobile}                                        #
# --------------------------------------------------------------------------- #


@router.get(
    "/by-mobile-full",
    summary=(
        f"Customer lookup by FULL mobile (E.164 or 10-digit) → cases "
        f"(last {MOBILE_WINDOW_DAYS}d). Hashes server-side; never logs the "
        "input phone."
    ),
    response_model=SearchByMobileResponse,
    dependencies=[Depends(require_internal_key)],
)
def search_by_mobile_full(
    mobile: str = Query(
        ...,
        min_length=10,
        max_length=15,
        description=(
            "Full phone number — accepts +91XXXXXXXXXX, 91XXXXXXXXXX, or "
            "10-digit local. Normalized to E.164 server-side, SHA-256 hashed, "
            "and matched against customer_360.customer.mobile_hash. The raw "
            "phone is never persisted in audit logs (only mobile_last4)."
        ),
    ),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    import hashlib

    e164 = normalize_to_e164(mobile)
    if not e164:
        _bump("search_by_mobile_full", "400", ctx.tier)
        raise HTTPException(
            status_code=400,
            detail=("mobile must normalize to a valid E.164 phone " "(e.g. +919876543210 or 9876543210)"),
        )

    mobile_hash = hashlib.sha256(e164.encode("utf-8")).hexdigest()
    last4 = e164[-4:]  # safe to surface; matches customer_safe.mobile_last4

    with REQ_LATENCY.labels(endpoint="search_by_mobile_full").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # mobile_hash is in customer_safe (mig 057 line 195), so the
                # role only needs the safe-view grant. Lookup is exact-match
                # on the hash — no scan, no PII leak.
                cur.execute(
                    """
                    SELECT customer_id, mobile_last4, customer_name
                    FROM customer_360.customer_safe
                    WHERE mobile_hash = %s
                    LIMIT %s
                    """,
                    (mobile_hash, CASES_PER_LOOKUP_CAP),
                )
                customer_rows = cur.fetchall()
                if not customer_rows:
                    _bump("search_by_mobile_full", "200", ctx.tier)
                    payload = {
                        "mode": "mobile_full",
                        "query": f"****{last4}",  # never echo the full input
                        "window_days": MOBILE_WINDOW_DAYS,
                        "customers": [],
                        "cases": [],
                    }
                    return mask_pii_for_tier(payload, ctx.tier)

                customer_ids = [r[0] for r in customer_rows]
                customers = [
                    {
                        "customer_id": r[0],
                        "mobile_last4": r[1],
                        "customer_name": r[2],
                        "case_count": 0,
                    }
                    for r in customer_rows
                ]

                cur.execute(
                    f"""
                    SELECT {_CASE_COLS}
                    FROM voc_complaints.case
                    WHERE customer_id = ANY(%s)
                      AND received_at >= NOW() - (%s || ' days')::interval
                    ORDER BY received_at DESC
                    LIMIT %s
                    """,
                    (customer_ids, MOBILE_WINDOW_DAYS, CASES_PER_LOOKUP_CAP),
                )
                cases = [_row_to_dict(cur, r) for r in cur.fetchall()]

    counts: dict[int, int] = {}
    for c in cases:
        cid = c.get("customer_id")
        if cid is None:
            continue
        counts[cid] = counts.get(cid, 0) + 1
    for cust in customers:
        cust["case_count"] = counts.get(cust["customer_id"], 0)

    _bump("search_by_mobile_full", "200", ctx.tier)
    _emit_access_log(
        ctx=ctx,
        endpoint="/v1/search/by-mobile-full",
        # Audit note uses last4 ONLY — never the full phone or the hash.
        notes=f"voc_complaints.search.by_mobile_full:****{last4}",
        pii_field="customer_phone",
    )
    payload = {
        "mode": "mobile_full",
        "query": f"****{last4}",
        "window_days": MOBILE_WINDOW_DAYS,
        "customers": customers,
        "cases": cases,
    }
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/search/by-emp-code/{emp_code}                                         #
# --------------------------------------------------------------------------- #

EMP_CODE_WINDOW_DAYS = 90


@router.get(
    "/by-emp-code/{emp_code}",
    summary=("FieldSpecialist lookup by employee code (specialist.master.emp_id) + recent cases"),
    response_model=SearchByEmpCodeResponse,
    dependencies=[Depends(require_internal_key)],
)
def search_by_emp_code(
    emp_code: str = Path(..., min_length=1, max_length=64),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    code = emp_code.strip()
    if not code:
        _bump("search_by_emp_code", "400", ctx.tier)
        raise HTTPException(
            status_code=400,
            detail="emp_code must contain at least one non-whitespace character",
        )

    with REQ_LATENCY.labels(endpoint="search_by_emp_code").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # emp_id is TEXT — exact match. specialist.master may have soft-
                # deleted rows; surface them too (status / leaver_date make it
                # clear to the caller).
                cur.execute(
                    """
                    SELECT specialist_id, emp_id, name_canonical, status,
                           hub_id, doj
                    FROM specialist.master
                    WHERE emp_id = %s
                    ORDER BY (status = 'active') DESC, specialist_id ASC
                    LIMIT 1
                    """,
                    (code,),
                )
                row = cur.fetchone()
                if row is None:
                    _bump("search_by_emp_code", "200", ctx.tier)
                    payload = {
                        "mode": "emp_code",
                        "query": code,
                        "window_days": EMP_CODE_WINDOW_DAYS,
                        "specialist": None,
                        "cases": [],
                    }
                    return mask_pii_for_tier(payload, ctx.tier)

                specialist = {
                    "specialist_id": row[0],
                    "emp_id": row[1],
                    "name_canonical": row[2],
                    "status": row[3],
                    "hub_id": row[4],
                    "doj": row[5].isoformat() if row[5] else None,
                }

                # Fan out to recent cases on this specialist_id.
                cur.execute(
                    f"""
                    SELECT {_CASE_COLS}
                    FROM voc_complaints.case
                    WHERE specialist_id = %s
                      AND received_at >= NOW() - (%s || ' days')::interval
                    ORDER BY received_at DESC
                    LIMIT %s
                    """,
                    (row[0], EMP_CODE_WINDOW_DAYS, CASES_PER_LOOKUP_CAP),
                )
                cases = [_row_to_dict(cur, r) for r in cur.fetchall()]

    _bump("search_by_emp_code", "200", ctx.tier)
    _emit_access_log(
        ctx=ctx,
        endpoint=f"/v1/search/by-emp-code/{code}",
        notes=f"voc_complaints.search.by_emp_code:{code}",
        pii_field="customer_name",  # cases carry customer_name → PII tier
    )
    payload = {
        "mode": "emp_code",
        "query": code,
        "window_days": EMP_CODE_WINDOW_DAYS,
        "specialist": specialist,
        "cases": cases,
    }
    return mask_pii_for_tier(payload, ctx.tier)
