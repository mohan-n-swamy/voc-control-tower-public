"""
voc-orchestrator per-section GET endpoints — case page hydration (C6).

Six endpoints that serve individual sections of the case page (Sections 2, 3, 6,
9, 10b, 10c, 10d). They are lightweight: DB lookup for the queue row → section
data, optionally enriched by Snowflake or a cached LLM call.

Routes:
  GET /v1/case/{queue_id}/freshdesk-context   — Section 6  (plan §12.2)
  GET /v1/case/{queue_id}/oms-timeline        — Section 3  (plan §12.3)
  GET /v1/case/{queue_id}/customer-record     — Section 2  (plan §12.4)
  GET /v1/specialist/{specialist_id}/peer-percentile  — Section 10b (plan §12.5)
  GET /v1/specialist/{specialist_id}/prior-capas      — Section 10c (plan §12.6)
  GET /v1/hub/{hub_id}/context                — Section 10d (plan §12.7)

All routes require X-Internal-Key header (router-level dependency).

Auth: require_internal_key (same as all /v1/* routes).
Snowflake caching: standard 5-min TTL for oms-timeline + customer-record
  (cheap structural queries). peer-percentile uses nocache=True (cohort-level
  aggregation is expensive; do not double-pay on repeated page loads — callers
  should use their own 30-min cache; this endpoint is async-friendly).

LLM caching discipline:
  - freshdesk-context summary: DESCRIPTIVE — caching only, no batching.
    cache_control: ephemeral on system block. Per-ticket 24h cache key stored
    in workbench.freshdesk_gist (best-effort; falls back to live summary if
    not yet pre-computed). See comment below for implementation status.
  - customer-record paraphrase: DESCRIPTIVE — caching only, no batching.
    cache_control: ephemeral on system block.
  - hub-context text: DESCRIPTIVE — caching only, no batching.
    cache_control: ephemeral on system block. Cached weekly by hub_id.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
from datetime import datetime, timezone
from typing import Annotated, Any

import anthropic
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.lib.specialist_360_api_client import (
    SpecialistAPIClient,
    SpecialistNotFoundError,
    SpecialistUpstreamError,
)
from src.lib.pii_scrubber import scrub as pii_scrub
from src.lib.snowflake_client import (
    CustomerRecord,
    OmsEvent,
    SnowflakeClient,
    SnowflakeClientError,
)
from src.services.voc_orchestrator.deps import get_db
from src.shared.logging_setup import get_logger
from src.shared.middleware import require_internal_key

router = APIRouter(tags=["case-sections"], dependencies=[Depends(require_internal_key)])
logger = get_logger("voc-orchestrator")

# ---------------------------------------------------------------------------
# Snowflake client factory — lazy singleton per process
# ---------------------------------------------------------------------------

_sf_client: SnowflakeClient | None = None


def _get_snowflake() -> SnowflakeClient:
    """Return (or lazily initialise) the process-level SnowflakeClient."""
    global _sf_client
    if _sf_client is None:
        _sf_client = SnowflakeClient(
            account=os.environ.get("SNOWFLAKE_ACCOUNT", ""),
            pat=os.environ.get("SNOWFLAKE_PAT", ""),
            warehouse=os.environ.get("SNOWFLAKE_WAREHOUSE", ""),
            role=os.environ.get("SNOWFLAKE_ROLE", ""),
        )
    return _sf_client


# ---------------------------------------------------------------------------
# specialist-360-api client factory — lazy singleton per process
# ---------------------------------------------------------------------------

_specialist_api_client: SpecialistAPIClient | None = None


def _get_specialist_api_client() -> SpecialistAPIClient:
    """Return (or lazily initialise) the process-level SpecialistAPIClient."""
    global _specialist_api_client
    if _specialist_api_client is None:
        _specialist_api_client = SpecialistAPIClient()
    return _specialist_api_client


# ---------------------------------------------------------------------------
# In-process LLM gist cache — 24h TTL (per plan §12.2)
# Key: md5(ticket_id + body_snippet). Used for freshdesk-context + hub-context.
# ---------------------------------------------------------------------------

_gist_cache: dict[str, tuple[str, float]] = {}  # key → (gist_text, cache_ts)
_GIST_TTL = 24 * 3600  # 24 hours


def _gist_cached(key: str) -> str | None:
    entry = _gist_cache.get(key)
    if entry and (time.monotonic() - entry[1]) < _GIST_TTL:
        return entry[0]
    return None


def _gist_store(key: str, text: str) -> None:
    _gist_cache[key] = (text, time.monotonic())


# In-process hub-context cache — weekly TTL
_hub_cache: dict[str, tuple[str, float]] = {}
_HUB_TTL = 7 * 24 * 3600  # 7 days


def _hub_cached(hub_id: str) -> str | None:
    entry = _hub_cache.get(hub_id)
    if entry and (time.monotonic() - entry[1]) < _HUB_TTL:
        return entry[0]
    return None


def _hub_store(hub_id: str, text: str) -> None:
    _hub_cache[hub_id] = (text, time.monotonic())


# ---------------------------------------------------------------------------
# Helper: get queue row + check 404
# ---------------------------------------------------------------------------


async def _get_queue_row(queue_id: int, db: Any) -> Any:
    """Fetch nps.callback_queue row; raise 404 if not found."""
    row = await db.fetchrow(
        """
        SELECT queue_id, request_id, specialist_id, customer_phone, nps, status
        FROM nps.callback_queue
        WHERE queue_id = $1
        """,
        queue_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"queue_id {queue_id} not found.")
    return row


# ---------------------------------------------------------------------------
# Anthropic client factory — lazy singleton
# ---------------------------------------------------------------------------

_anthropic_client: anthropic.Anthropic | None = None


def _get_anthropic() -> anthropic.Anthropic:
    global _anthropic_client
    if _anthropic_client is None:
        _anthropic_client = anthropic.Anthropic(
            api_key=os.environ.get("ANTHROPIC_API_KEY", ""),
        )
    return _anthropic_client


# ===========================================================================
# § 12.2  GET /v1/case/{queue_id}/freshdesk-context — Section 6
# ===========================================================================


class FreshdeskTicketGist(BaseModel):
    """Summarised Freshdesk ticket for Section 6 of the case page."""

    ticket_id: int
    created_at: datetime | None = None
    subject: str
    status: str
    gist: str  # LLM-generated gist — DESCRIPTIVE, cache_control:ephemeral


class FreshdeskContextResponse(BaseModel):
    """Response model for /v1/case/{queue_id}/freshdesk-context."""

    queue_id: int
    tickets: list[FreshdeskTicketGist]
    note: str | None = None  # surfaced when Freshdesk API unavailable


def _summarise_ticket_via_llm(
    subject: str,
    description_snippet: str,
    ticket_id: int,
    ac: anthropic.Anthropic,
) -> str:
    """Generate a one-sentence gist for a Freshdesk ticket.

    # DESCRIPTIVE — caching only, no batching
    cache_control: {"type": "ephemeral"} on the system block so the ~600-token
    instruction is cached across calls. Each ticket gets its own user message
    (no batching — each ticket is a separate narrative unit).
    """
    # P0 FIX 2026-05-20 (Ax7 P0-3): scrub PII from subject + description BEFORE
    # shipping to Anthropic. Freshdesk tickets routinely carry customer-typed
    # mobile/email/address in prose. Sibling LLM call sites in freshdesk_journey
    # and nps_comment already scrub; this site was the substrate coverage hole.
    safe_subject = pii_scrub(subject or "")
    safe_description = pii_scrub(description_snippet or "")[:400]

    cache_key = hashlib.md5(f"{ticket_id}:{safe_description[:120]}".encode()).hexdigest()
    cached = _gist_cached(cache_key)
    if cached:
        return cached

    system_text = (
        "You are a concise VOC triage assistant for Northstar Operations.\n"
        "Given a Freshdesk support ticket subject + description excerpt, write a single sentence "
        "(max 25 words) summarising what the customer needed and how it was resolved. "
        "Do not mention ticket IDs or dates. Be factual."
    )
    try:
        # DESCRIPTIVE — caching only, no batching
        resp = ac.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=80,
            system=[
                {
                    "type": "text",
                    "text": system_text,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[
                {
                    "role": "user",
                    "content": (
                        f"Subject: {safe_subject}\n" f"Description: {safe_description}\n\n" "One-sentence gist:"
                    ),
                }
            ],
        )
        gist = resp.content[0].text.strip() if resp.content else ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("freshdesk_gist_llm_error ticket=%s: %s", ticket_id, str(exc)[:200])
        gist = safe_subject  # fall back to scrubbed subject (never raw — Ax7 P0-3)

    _gist_store(cache_key, gist)
    return gist


@router.get(
    "/v1/case/{queue_id}/freshdesk-context",
    response_model=FreshdeskContextResponse,
    summary="Section 6 — prior Freshdesk tickets for the customer, with LLM gists",
)
async def freshdesk_context(
    queue_id: int,
    db: Annotated[Any, Depends(get_db)] = None,
) -> FreshdeskContextResponse:
    """Fetch summarised Freshdesk tickets for the customer associated with queue_id.

    Lookup path:
      1. queue row → customer_phone
      2. voc.complaint rows for that phone (freshdesk_ticket_id populated on webhook)
      3. LLM gist per ticket (DESCRIPTIVE — cache_control:ephemeral, 24h in-process cache)

    Falls back to empty ticket list if Freshdesk API is unavailable (pilot: webhook
    data may not yet be populated for all cases).
    """
    t0 = time.monotonic()
    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not ready.")
    queue = await _get_queue_row(queue_id, db)
    customer_phone = queue["customer_phone"]

    tickets: list[FreshdeskTicketGist] = []
    note: str | None = None

    if not customer_phone:
        note = "No customer phone on file — cannot fetch Freshdesk history."
        return FreshdeskContextResponse(queue_id=queue_id, tickets=tickets, note=note)

    # Fetch voc.complaint rows for this customer's request.
    # voc.complaint stores VOC complaint records (request_id keyed, not phone-keyed)
    # and does NOT carry Freshdesk-specific fields — pilot α surfaces what exists
    # in voc.complaint as a proxy until a dedicated freshdesk integration ships.
    request_id = queue["request_id"]
    if not request_id:
        return FreshdeskContextResponse(
            queue_id=queue_id,
            tickets=tickets,
            note="No request_id on queue row — cannot look up prior complaints.",
        )

    complaint_rows = await db.fetch(
        """
        SELECT
            vc.ticket_id,
            vc.date,
            vc.category,
            vc.subcategory,
            vc.status,
            vc.complaint_summary,
            vc.complaint_details
        FROM voc.complaint vc
        WHERE vc.request_id = $1
        ORDER BY vc.date DESC NULLS LAST
        LIMIT 10
        """,
        request_id,
    )

    if not complaint_rows:
        note = "No Freshdesk tickets found for this customer."
        return FreshdeskContextResponse(queue_id=queue_id, tickets=tickets, note=note)

    ac = _get_anthropic()
    for row in complaint_rows:
        tid_str = row["ticket_id"] or ""
        try:
            tid = int(tid_str) if tid_str.isdigit() else 0
        except (ValueError, AttributeError):
            tid = 0
        cat = row["category"] or ""
        subcat = row["subcategory"] or ""
        subject = (cat + (" · " + subcat if subcat else "")) or "(uncategorised)"
        description_snippet = row["complaint_summary"] or row["complaint_details"] or ""
        status = row["status"] or "unknown"
        created_at_raw = row["date"]

        # C2: sync LLM call off the event loop (helper hits anthropic SDK).
        gist = await asyncio.to_thread(
            _summarise_ticket_via_llm,
            subject=subject,
            description_snippet=description_snippet,
            ticket_id=tid,
            ac=ac,
        )

        created_at: datetime | None = None
        if isinstance(created_at_raw, datetime):
            created_at = created_at_raw
        elif created_at_raw is not None:
            try:
                created_at = datetime.fromisoformat(str(created_at_raw))
            except ValueError:
                pass

        tickets.append(
            FreshdeskTicketGist(
                ticket_id=tid,
                created_at=created_at,
                subject=subject,
                status=status,
                gist=gist,
            )
        )

    elapsed = (time.monotonic() - t0) * 1000
    logger.info(
        "freshdesk_context queue_id=%s tickets=%d elapsed_ms=%.1f",
        queue_id,
        len(tickets),
        elapsed,
    )
    return FreshdeskContextResponse(queue_id=queue_id, tickets=tickets)


# ===========================================================================
# § 12.3  GET /v1/case/{queue_id}/oms-timeline — Section 3 (plan calls it §7)
# ===========================================================================


class OmsEventOut(BaseModel):
    """Serialised OMS event for the case page timeline."""

    step: str
    at: datetime | None = None
    sla_due: datetime | None = None
    delayed: bool = False


class OmsTimelineResponse(BaseModel):
    """Response model for /v1/case/{queue_id}/oms-timeline."""

    queue_id: int
    request_id: str | None
    events: list[OmsEventOut]
    note: str | None = None


@router.get(
    "/v1/case/{queue_id}/oms-timeline",
    response_model=OmsTimelineResponse,
    summary="Section 3 — 12-step OMS event timeline from Snowflake",
)
async def oms_timeline(
    queue_id: int,
    db: Annotated[Any, Depends(get_db)] = None,
) -> OmsTimelineResponse:
    """Fetch the OMS event timeline for the order associated with queue_id.

    Reads request_id from nps.callback_queue, then queries Snowflake
    STAGING.PROD_ORDER_DB.LOGS and STAGING.ETS_LAB.SCHEDULER_EVENTS_FLATTENED.
    Cached at request_id grain via the standard 5-min Snowflake client cache.
    """
    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not ready.")
    queue = await _get_queue_row(queue_id, db)
    request_id = queue["request_id"]

    if not request_id:
        return OmsTimelineResponse(
            queue_id=queue_id,
            request_id=None,
            events=[],
            note="No request_id on file for this queue entry.",
        )

    events: list[OmsEventOut] = []
    note: str | None = None
    try:
        sf = _get_snowflake()
        # C2: sync Snowflake fetch off the event loop.
        sf_events: list[OmsEvent] = await asyncio.to_thread(sf.oms_timeline, request_id)
        events = [
            OmsEventOut(
                step=e.step,
                at=e.at,
                sla_due=e.sla_due,
                delayed=e.delayed,
            )
            for e in sf_events
        ]
    except SnowflakeClientError as exc:
        logger.warning("oms_timeline snowflake_error queue_id=%s: %s", queue_id, str(exc)[:300])
        note = "Snowflake unavailable — timeline not loaded."
    except Exception as exc:  # noqa: BLE001
        logger.error("oms_timeline unexpected_error queue_id=%s: %s", queue_id, str(exc)[:300])
        note = "Unexpected error fetching OMS timeline."

    return OmsTimelineResponse(
        queue_id=queue_id,
        request_id=request_id,
        events=events,
        note=note,
    )


# ===========================================================================
# § 12.4  GET /v1/case/{queue_id}/customer-record — Section 2 (plan calls it §9)
# ===========================================================================


def _paraphrase_customer_via_llm(
    prior_orders_count: int,
    first_order_at: str,
    avg_nps: float | None,
    risk_pill: str,
    ac: anthropic.Anthropic,
) -> str:
    """Generate a short customer bio line for Section 9.

    # DESCRIPTIVE — caching only, no batching
    cache_control: {"type": "ephemeral"} on system block.
    """
    cache_key = hashlib.md5(f"{prior_orders_count}:{first_order_at}:{avg_nps}:{risk_pill}".encode()).hexdigest()
    cached = _gist_cached(cache_key)
    if cached:
        return cached

    system_text = (
        "You are a concise VOC triage assistant for Northstar Operations.\n"
        "Given a customer's order history, write a single warm sentence (max 20 words) "
        "describing their relationship with NSO. Use factual numbers only. No names."
    )

    nps_str = f"avg NPS {avg_nps:.1f}" if avg_nps is not None else "NPS unknown"
    user_msg = (
        f"Orders: {prior_orders_count} since {first_order_at} | {nps_str} | risk: {risk_pill}\n"
        "One-sentence customer bio:"
    )

    try:
        # DESCRIPTIVE — caching only, no batching
        resp = ac.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=60,
            system=[
                {
                    "type": "text",
                    "text": system_text,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[{"role": "user", "content": user_msg}],
        )
        text = resp.content[0].text.strip() if resp.content else ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("customer_paraphrase_llm_error: %s", str(exc)[:200])
        text = f"Customer with {prior_orders_count} prior orders (since {first_order_at})."

    _gist_store(cache_key, text)
    return text


class CustomerRecordResponse(BaseModel):
    """Response model for /v1/case/{queue_id}/customer-record — plan §12.4."""

    queue_id: int
    prior_orders_count: int = 0
    first_order_at: str | None = None
    avg_nps: float | None = None
    prior_complaints_count: int = 0
    risk_pill: str = "unknown"
    paraphrase_text: str = ""
    note: str | None = None


@router.get(
    "/v1/case/{queue_id}/customer-record",
    response_model=CustomerRecordResponse,
    summary="Section 9 — prior orders + risk pill + LLM paraphrase for customer",
)
async def customer_record(
    queue_id: int,
    db: Annotated[Any, Depends(get_db)] = None,
) -> CustomerRecordResponse:
    """Fetch the customer record for the order associated with queue_id.

    Reads customer_phone from nps.callback_queue, hashes it for Snowflake lookup
    to avoid passing PII into query strings, then enriches with an LLM paraphrase.

    LLM paraphrase: DESCRIPTIVE — cache_control:ephemeral, 24h in-process cache.
    """
    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not ready.")
    queue = await _get_queue_row(queue_id, db)
    customer_phone = queue["customer_phone"]

    if not customer_phone:
        return CustomerRecordResponse(
            queue_id=queue_id,
            note="No customer phone on file.",
        )

    phone_hash = hashlib.md5(str(customer_phone).encode()).hexdigest()
    rec: CustomerRecord | None = None
    note: str | None = None

    try:
        sf = _get_snowflake()
        # C2: sync Snowflake fetch off the event loop.
        rec = await asyncio.to_thread(sf.customer_record, phone_hash)
    except SnowflakeClientError as exc:
        logger.warning("customer_record snowflake_error queue_id=%s: %s", queue_id, str(exc)[:300])
        note = "Snowflake unavailable — order history not loaded."
    except Exception as exc:  # noqa: BLE001
        logger.error("customer_record unexpected_error queue_id=%s: %s", queue_id, str(exc)[:300])
        note = "Unexpected error fetching customer record."

    if rec is None:
        return CustomerRecordResponse(
            queue_id=queue_id,
            note=note or "No order history found for this customer.",
        )

    first_order_str = rec.first_order_at.isoformat() if rec.first_order_at else "unknown"
    ac = _get_anthropic()
    # C2: sync LLM call off the event loop.
    paraphrase = await asyncio.to_thread(
        _paraphrase_customer_via_llm,
        prior_orders_count=rec.prior_orders_count,
        first_order_at=first_order_str,
        avg_nps=rec.avg_nps,
        risk_pill=rec.risk_pill,
        ac=ac,
    )

    return CustomerRecordResponse(
        queue_id=queue_id,
        prior_orders_count=rec.prior_orders_count,
        first_order_at=first_order_str,
        avg_nps=rec.avg_nps,
        prior_complaints_count=rec.prior_complaints_count,
        risk_pill=rec.risk_pill,
        paraphrase_text=paraphrase,
        note=note,
    )


# ===========================================================================
# § 12.4b  GET /v1/specialist/{specialist_id}/profile-metrics — Section 10b chips 1-6
# ===========================================================================


class ProfileMetricsResponse(BaseModel):
    """Response model for /v1/specialist/{specialist_id}/profile-metrics — case-page §10b
    flat-number KPI strip.

    Six chips total — three metrics × two windows (90d, lifetime):
      · Avg NPS (uses nps_p50 as proxy)
      · VPP painful pricks per 1000 orders (safety metric)
      · On-time arrival percentage

    Late arrivals + penalty events (chips 7-8 of the 8-chip strip) come from
    /v1/specialist/{id}/peer-percentile (already shipped) — they're rolling 30d
    counts, not 90d/lifetime windows, so they don't fit this projection.
    """

    specialist_id: int
    nps_p50_90d: float | None = None
    nps_p50_lifetime: float | None = None
    vpp_painful_per_1000_90d: float | None = None
    vpp_painful_per_1000_lifetime: float | None = None
    ontime_pct_90d: float | None = None
    ontime_pct_lifetime: float | None = None
    draw_count_90d: int | None = None
    draw_count_lifetime: int | None = None
    note: str | None = None


@router.get(
    "/v1/specialist/{specialist_id}/profile-metrics",
    response_model=ProfileMetricsResponse,
    summary="Section 10b chips 1-6 — flat KPIs (NPS / VPP / on-time × 90d+lifetime)",
)
async def profile_metrics(
    specialist_id: int,
) -> ProfileMetricsResponse:
    """Fetch the 6 flat KPIs for case-page §10b chips 1-6.

    Data source: specialist-360-api /v1/specialist/{id}?fields=identity,percentiles.
    specialist-360 is canonical — NO Snowflake passthrough, NO local DB fallback.

    404 when FieldSpecialist absent from specialist.master; 503 on specialist-360 5xx.
    """
    try:
        api = _get_specialist_api_client()
        m = await api.get_profile_metrics(specialist_id)
    except SpecialistNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=f"specialist_id {specialist_id} not found in specialist.master.",
        )
    except SpecialistUpstreamError as exc:
        logger.error(
            "profile_metrics specialist_360_upstream_error specialist=%s: %s",
            specialist_id,
            str(exc)[:300],
        )
        raise HTTPException(
            status_code=503,
            detail=f"upstream specialist-360 error for profile-metrics specialist_id={specialist_id}: {exc}",
        ) from exc

    return ProfileMetricsResponse(
        specialist_id=m.specialist_id,
        nps_p50_90d=m.nps_p50_90d,
        nps_p50_lifetime=m.nps_p50_lifetime,
        vpp_painful_per_1000_90d=m.vpp_painful_per_1000_90d,
        vpp_painful_per_1000_lifetime=m.vpp_painful_per_1000_lifetime,
        ontime_pct_90d=m.ontime_pct_90d,
        ontime_pct_lifetime=m.ontime_pct_lifetime,
        draw_count_90d=m.draw_count_90d,
        draw_count_lifetime=m.draw_count_lifetime,
    )


# ===========================================================================
# § 12.5  GET /v1/specialist/{specialist_id}/peer-percentile — Section 10b
# ===========================================================================


class PeerMetricOut(BaseModel):
    value: float | None = None
    peer_avg: float | None = None
    percentile: float | None = None


class PeerPercentileResponse(BaseModel):
    """Response model for /v1/specialist/{specialist_id}/peer-percentile — plan §12.5."""

    specialist_id: int
    cohort: dict = Field(default_factory=dict)
    metrics: dict[str, PeerMetricOut] = Field(default_factory=dict)
    note: str | None = None


@router.get(
    "/v1/specialist/{specialist_id}/peer-percentile",
    response_model=PeerPercentileResponse,
    summary="Section 10b — FieldSpecialist percentile vs active city cohort (3 metrics)",
)
async def peer_percentile(
    specialist_id: int,
) -> PeerPercentileResponse:
    """Compute 3-metric percentile for an FieldSpecialist vs their city's active cohort.

    Data source: specialist-360-api /v1/specialist/{id}/peer-percentile (MV-backed, 1h cache).
    specialist-360 is canonical — NO Snowflake passthrough, NO local DB fallback.

    404 when FieldSpecialist is absent from the peer_percentile_30d MV (inactive or no
    30d activity).  503 on specialist-360 5xx — no silent stale fallback.

    Per plan §12.5 + locked design 2026-05-12.
    """
    # db param kept for interface consistency (auth + request-id middleware)
    try:
        api = _get_specialist_api_client()
        pp = await api.peer_percentile(specialist_id)
    except SpecialistNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=(
                f"specialist_id {specialist_id} not found in peer_percentile_30d " "(inactive or no activity in last 30d)."
            ),
        )
    except SpecialistUpstreamError as exc:
        logger.error(
            "peer_percentile specialist_360_upstream_error specialist=%s: %s",
            specialist_id,
            str(exc)[:300],
        )
        raise HTTPException(
            status_code=503,
            detail=f"upstream specialist-360 error for peer-percentile specialist_id={specialist_id}: {exc}",
        ) from exc

    return PeerPercentileResponse(
        specialist_id=pp.specialist_id,
        cohort={
            "city": pp.city_code,
            "active_count": pp.cohort_size,
            "window_days": pp.window_days,
        },
        metrics={
            "rolling_nps": PeerMetricOut(
                value=pp.rolling_nps,
                peer_avg=None,  # specialist-360 MV doesn't expose peer_avg; UI shows percentile only
                percentile=pp.nps_pctile,
            ),
            "late_arrivals_30d": PeerMetricOut(
                value=float(pp.late_arrivals_30d) if pp.late_arrivals_30d is not None else None,
                peer_avg=None,
                percentile=pp.late_pctile,
            ),
            "penalty_events_30d": PeerMetricOut(
                value=float(pp.penalty_events_30d) if pp.penalty_events_30d is not None else None,
                peer_avg=None,
                percentile=pp.pen_pctile,
            ),
        },
    )


# ===========================================================================
# § 12.6  GET /v1/specialist/{specialist_id}/prior-capas — Section 10c
# ===========================================================================


class PriorCapaItem(BaseModel):
    """One prior CAPA record for an FieldSpecialist."""

    capa_id: int
    case_id: str | None = None  # "VOC-YYYY-NNNNN" string from queue_id prefix
    issued_at: datetime
    description: str
    status: str
    action: str | None = None  # capa_category snapshot


class PriorCapasResponse(BaseModel):
    """Response model for /v1/specialist/{specialist_id}/prior-capas — plan §12.6."""

    specialist_id: int
    capas: list[PriorCapaItem]
    window_days: int = 90


@router.get(
    "/v1/specialist/{specialist_id}/prior-capas",
    response_model=PriorCapasResponse,
    summary="Section 10c — prior CAPA tickets for an FieldSpecialist (paginated)",
)
async def prior_capas(
    specialist_id: int,
    page: int = 1,
    status: str | None = None,
) -> PriorCapasResponse:
    """Fetch prior CAPA tickets for an FieldSpecialist via specialist-360-api.

    Data source: specialist-360-api /v1/specialist/{id}/prior-capas (workbench.capa_ticket).
    specialist-360 is canonical — NO local DB fallback on 5xx.

    503 on specialist-360 5xx. Returns empty capas list for specialist not found
    (FieldSpecialist may exist in specialist.master but have no CAPA history — not a 404).

    Per plan §12.6 + locked design 2026-05-12.
    """
    try:
        api = _get_specialist_api_client()
        result = await api.prior_capas(specialist_id, page=page, status=status)
    except SpecialistNotFoundError:
        # specialist-360 404 on prior-capas means no CAPA data — return empty shape
        return PriorCapasResponse(specialist_id=specialist_id, capas=[], window_days=90)
    except SpecialistUpstreamError as exc:
        logger.error(
            "prior_capas specialist_360_upstream_error specialist=%s: %s",
            specialist_id,
            str(exc)[:300],
        )
        raise HTTPException(
            status_code=503,
            detail=f"upstream specialist-360 error for prior-capas specialist_id={specialist_id}: {exc}",
        ) from exc

    capas: list[PriorCapaItem] = []
    for item in result.results:
        # Parse issued_at from ISO string
        issued_at: datetime
        if item.issued_at:
            try:
                issued_at = datetime.fromisoformat(item.issued_at)
            except ValueError:
                issued_at = datetime.now(tz=timezone.utc)
        else:
            issued_at = datetime.now(tz=timezone.utc)

        capas.append(
            PriorCapaItem(
                capa_id=item.capa_id,
                case_id=None,  # specialist-360 doesn't surface case_id; frontend can construct
                issued_at=issued_at,
                description=item.summary or "(no description)",
                status=item.status,
                action=item.summary,  # specialist-360 uses 'summary' (= capa_category)
            )
        )

    return PriorCapasResponse(
        specialist_id=specialist_id,
        capas=capas,
        window_days=90,  # fixed 90d window — specialist-360 doesn't expose window_days on this endpoint
    )


# ===========================================================================
# § 12.6b GET /v1/specialist/{specialist_id}/violations — Section 10c penalties list
# ===========================================================================


class ViolationItem(BaseModel):
    """One penalty event for the §10c penalties list."""

    penalty_event_id: int
    penalty_date: str | None = None
    category: str | None = None
    issue_type: str | None = None
    reason: str | None = None
    points: int | None = None
    penalty_rs: int | None = None
    request_id: str | None = None


class ViolationsResponse(BaseModel):
    """Response model for /v1/specialist/{specialist_id}/violations — case-page §10c
    penalties list (replaces the dead "Prior CAPAs" link to 06-capa-detail).

    Default 90-day window — enforced server-side by filtering on penalty_date.
    """

    specialist_id: int
    window_days: int = 90
    total: int = 0
    violations: list[ViolationItem] = Field(default_factory=list)


@router.get(
    "/v1/specialist/{specialist_id}/violations",
    response_model=ViolationsResponse,
    summary="Section 10c — penalty.event list for an FieldSpecialist (default 90d)",
)
async def specialist_violations(
    specialist_id: int,
    since_days: int = 90,
    page: int = 1,
) -> ViolationsResponse:
    """Fetch penalties for an FieldSpecialist from penalty.event via specialist-360-api.

    Data source: specialist-360-api /v1/specialist/{id}/violations (penalty.event).
    Filters to last `since_days` (default 90) server-side after fetch since
    specialist-360 doesn't expose a date filter parameter — penalty.event returns
    date DESC so we paginate-and-stop once we cross the window boundary.

    503 on specialist-360 5xx. Empty list when FieldSpecialist has no violation history.
    """
    try:
        api = _get_specialist_api_client()
        result = await api.get_violations(specialist_id, page=page)
    except SpecialistUpstreamError as exc:
        logger.error(
            "specialist_violations specialist_360_upstream_error specialist=%s: %s",
            specialist_id,
            str(exc)[:300],
        )
        raise HTTPException(
            status_code=503,
            detail=f"upstream specialist-360 error for violations specialist_id={specialist_id}: {exc}",
        ) from exc

    # Filter to since_days window. specialist-360 returns date DESC so we can
    # stop as soon as we see one older than the cutoff.
    cutoff_ts = datetime.now(timezone.utc).timestamp() - since_days * 86400
    filtered: list[ViolationItem] = []
    for r in result.results:
        if r.penalty_date:
            try:
                pd_ts = datetime.fromisoformat(r.penalty_date).replace(tzinfo=timezone.utc).timestamp()
                if pd_ts < cutoff_ts:
                    break
            except ValueError:
                # Unparseable date — include defensively rather than drop silently.
                pass
        filtered.append(
            ViolationItem(
                penalty_event_id=r.penalty_event_id,
                penalty_date=r.penalty_date,
                category=r.category,
                issue_type=r.issue_type,
                reason=r.reason,
                points=r.points,
                penalty_rs=r.penalty_rs,
                request_id=r.request_id,
            )
        )

    return ViolationsResponse(
        specialist_id=specialist_id,
        window_days=since_days,
        total=len(filtered),
        violations=filtered,
    )


# ===========================================================================
# § 12.7  GET /v1/hub/{hub_id}/context — Section 10d
# ===========================================================================


def _generate_hub_context_via_llm(
    hub_name: str,
    hub_id: int,
    specialist_count: int,
    case_count_30d: int,
    ac: anthropic.Anthropic,
) -> str:
    """Generate a one-paragraph hub context narrative.

    # DESCRIPTIVE — caching only, no batching
    cache_control: {"type": "ephemeral"} on system block. Cached weekly by hub_id.
    """
    cached = _hub_cached(str(hub_id))
    if cached:
        return cached

    system_text = (
        "You are a concise VOC triage assistant for Northstar Operations.\n"
        "Given a hub's operational snapshot, write 1-2 sentences (max 40 words total) "
        "contextualising the hub's recent performance for an investigator reviewing a case. "
        "Be factual. Do not mention specific FieldSpecialist names."
    )
    user_msg = (
        f"Hub: {hub_name} (ID {hub_id})\n"
        f"Active FieldSpecialist: {specialist_count}\n"
        f"Cases last 30d: {case_count_30d}\n\n"
        "Hub context narrative:"
    )

    try:
        # DESCRIPTIVE — caching only, no batching
        resp = ac.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=100,
            system=[
                {
                    "type": "text",
                    "text": system_text,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[{"role": "user", "content": user_msg}],
        )
        text = resp.content[0].text.strip() if resp.content else ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("hub_context_llm_error hub_id=%s: %s", hub_id, str(exc)[:200])
        text = f"{hub_name} hub · {specialist_count} active FieldSpecialist · {case_count_30d} cases in last 30d."

    _hub_store(str(hub_id), text)
    return text


class HubContextResponse(BaseModel):
    """Response model for /v1/hub/{hub_id}/context — plan §12.7."""

    hub_id: int
    hub_name: str
    context_text: str
    leaderboard_url: str
    note: str | None = None


@router.get(
    "/v1/hub/{hub_id}/context",
    response_model=HubContextResponse,
    summary="Section 10d — hub context (manager + peer counts, via specialist-360)",
)
async def hub_context(
    hub_id: int,
    specialist_id: int | None = None,
) -> HubContextResponse:
    """Fetch the hub context for Section 10d of the case page.

    Data source: specialist-360-api /v1/specialist/{specialist_id}/hub-context.
    specialist_id is a required query param (frontend always has it from bootstrap).
    hub_id kept as path param for URL-compatibility with the browser.

    specialist-360 is canonical — NO local DB fallback.
    503 on specialist-360 5xx. 404 when FieldSpecialist not found or has no hub assigned.

    context_text is synthesised from hub_manager + peer counts by the LLM cache
    (DESCRIPTIVE — cache_control:ephemeral, 7-day in-process cache per hub).

    Per plan §12.7 + locked design 2026-05-12.
    """
    if specialist_id is None:
        # Cannot call specialist-360 without specialist_id — return 400 with clear message.
        raise HTTPException(
            status_code=400,
            detail="specialist_id query param is required for hub-context (specialist-360-api route).",
        )

    try:
        api = _get_specialist_api_client()
        hc = await api.hub_context(specialist_id)
    except SpecialistNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail=f"specialist_id {specialist_id} not found or has no hub assigned: {exc}",
        ) from exc
    except SpecialistUpstreamError as exc:
        logger.error(
            "hub_context specialist_360_upstream_error specialist=%s hub=%s: %s",
            specialist_id,
            hub_id,
            str(exc)[:300],
        )
        raise HTTPException(
            status_code=503,
            detail=f"upstream specialist-360 error for hub-context specialist_id={specialist_id}: {exc}",
        ) from exc

    # Build hub context text from specialist-360 data.
    # Use cached LLM narrative if available; generate from structured fields otherwise.
    resolved_hub_name = hc.hub_name or f"Hub {hub_id}"
    resolved_hub_id = hc.hub_id or hub_id

    cached = _hub_cached(str(resolved_hub_id))
    if cached:
        context_text = cached
    else:
        ac = _get_anthropic()
        # C2: sync LLM call off the event loop.
        context_text = await asyncio.to_thread(
            _generate_hub_context_via_llm,
            hub_name=resolved_hub_name,
            hub_id=resolved_hub_id,
            specialist_count=hc.hub_peer_count_active,
            case_count_30d=0,  # specialist-360 v1 doesn't expose case_count_30d; v2 TODO
            ac=ac,
        )

    leaderboard_url = f"/dashboard/07-leaderboard-v4.html?hub={resolved_hub_name}"

    return HubContextResponse(
        hub_id=resolved_hub_id,
        hub_name=resolved_hub_name,
        context_text=context_text,
        leaderboard_url=leaderboard_url,
    )
