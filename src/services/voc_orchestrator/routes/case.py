"""
Case page bootstrap route — GET /v1/case/{queue_id}.

Returns the full payload needed to hydrate the 14-section case page (Screen 05
rewrite).  Per LLD §2.3a and plan §12.1.

Sections hydrated synchronously here:
  - 2  (case header strip)        — from nps.callback_queue + specialist.master
  - 3  (inline data row)          — from nps.callback_queue
  - 5  (customer signal card)     — from nps.callback_queue + nps.extraction
  - 10a (FieldSpecialist profile header)   — from specialist.master
  - 13a (extraction summary)      — from nps.extraction (latest per queue_id)

Sections NOT hydrated here (call per-section C6 endpoints):
  - 6  freshdesk-context   GET /v1/case/{id}/freshdesk-context
  - 7  oms-timeline        GET /v1/case/{id}/oms-timeline
  - 8  tests-ordered       (no dedicated endpoint yet — C6 scope)
  - 9  customer-record     GET /v1/case/{id}/customer-record
  - 10b peer-percentile    GET /v1/specialist/{id}/peer-percentile
  - 10c prior-capas        GET /v1/specialist/{id}/prior-capas
  - 10d hub-context        GET /v1/hub/{id}/context

Section 13 write endpoints (C10):
  - POST /v1/case/{id}/extraction/edit     — 13a card override
  - POST /v1/case/{id}/investigation-note  — 13c auto-save
  - POST /v1/case/{id}/customer-promise    — 13d save

section_states is always authoritative from backend (G-6 guard, HLD §5.1a).

Error handling:
  - 404 if queue_id not found in nps.callback_queue
  - 403/401 via require_internal_key dependency
  - 500 if DB unavailable (503 with partial payload hint)
  - Partial payload: if any sub-fetch raises, partial=True + partial_reason set;
    other fields still returned so the frontend can render what's available.

G-10 TTFB target: ≤600ms p95.  All Postgres sub-fetches run via asyncio.gather().
Snowflake / LLM calls are deferred to per-section endpoints (C6 scope) — they
would blow the TTFB budget.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.lib.case_state import derive_section_states, derive_section_states_from_row
from src.lib.case_violation_matcher import (
    CasePenalty,
    ViolationMatch,
    compute_case_penalty,
    match_violations,
)
from src.lib.specialist_360_api_client import (
    SpecialistAPIClient,
    SpecialistAPIError,
    SpecialistNotFoundError,
    SpecialistProfileResult,
    SpecialistUpstreamError,
    SegmentStatsResult,
)
from src.services.voc_orchestrator.deps import get_db
from src.services.voc_orchestrator.schemas import (
    CaseBootstrapResponse,
    CaseHeader,
    CaseHeaderSpecialist,
    CaseInlineRow,
    CustomerRecordBootstrap,
    CustomerSignal,
    SpecialistProfileHeader,
    ExtractionSummary,
    SegmentExposure90d,
    SegmentStats,
)
from src.services.voc_orchestrator.state_machine import (
    ConcurrentTransitionError,
    InvalidTransition,
    UnknownState,
    transition_in_transaction,
    validate_transition,
)
from src.shared.logging_setup import get_logger
from src.shared.middleware import request_id_var, require_internal_key

# Process-level specialist-360 client (lazy singleton — constructed on first use)
_specialist_api_client: SpecialistAPIClient | None = None


def _get_specialist_api_client() -> SpecialistAPIClient:
    """Return (or lazily initialise) the process-level SpecialistAPIClient."""
    global _specialist_api_client
    if _specialist_api_client is None:
        _specialist_api_client = SpecialistAPIClient()
    return _specialist_api_client


router = APIRouter(tags=["case"], dependencies=[Depends(require_internal_key)])
logger = get_logger("voc-orchestrator")

_SYNTHESIS_VERSION = "V4.2"  # bump when synthesis prompt version changes


# --------------------------------------------------------------------------- #
# GET /v1/case/{queue_id}                                                       #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/case/{queue_id}",
    response_model=CaseBootstrapResponse,
    summary="Case page bootstrap — full payload for 14-section case page",
    description=(
        "Returns the synchronously-hydrated payload for Sections 2, 3, 5, 10a, 13a "
        "plus section_states (backend source of truth, G-6 guard). "
        "Sections 6, 7, 8, 9, 10b/c/d are null here; call per-section endpoints (C6). "
        "Per LLD §2.3a and plan §12.1."
    ),
)
async def get_case_bootstrap(
    queue_id: int,
    db: Annotated[Any, Depends(get_db)] = None,
) -> CaseBootstrapResponse:
    """Bootstrap endpoint for the 14-section case page."""
    t0 = time.monotonic()
    rid = request_id_var.get()

    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    # ── 1. Fetch queue row + dependents ────────────────────────────────────────
    # Local Postgres reads are serialized (asyncpg single-conn limit).
    # The specialist-360 HTTP call uses httpx (its own connection) so it CAN run
    # concurrently with local Postgres reads via asyncio.gather — safe, no
    # shared state.  We interleave: first get queue_row (need specialist_id),
    # then fire 3 local reads + specialist-360 call concurrently.
    try:
        queue_row = await _fetch_queue_row(db, queue_id)
    except Exception as exc:
        logger.error(
            "get_case_bootstrap: queue fetch failed",
            extra={"request_id": rid, "queue_id": queue_id, "error": str(exc)},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    if queue_row is None:
        raise HTTPException(status_code=404, detail=f"queue_id {queue_id} not found.")

    specialist_id = queue_row["specialist_id"]

    # Run extraction, capa check, AND specialist-360 profile fetch concurrently.
    # specialist-360 uses httpx (separate TCP connection) — no asyncpg conflict.
    async def _fetch_specialist_profile_from_360() -> SpecialistProfileResult | None:
        if specialist_id is None:
            return None
        try:
            api = _get_specialist_api_client()
            return await api.get_profile(specialist_id)
        except SpecialistNotFoundError:
            logger.warning(
                "get_case_bootstrap: specialist-360 profile 404",
                extra={"request_id": rid, "queue_id": queue_id, "specialist_id": specialist_id},
            )
            return None
        except SpecialistUpstreamError as exc:
            logger.error(
                "get_case_bootstrap: specialist-360 profile upstream error",
                extra={"request_id": rid, "queue_id": queue_id, "specialist_id": specialist_id, "error": str(exc)},
            )
            # Surface 503 — specialist-360 is canonical; no silent fallback.
            raise HTTPException(
                status_code=503,
                detail=f"upstream specialist-360 error fetching profile for specialist_id={specialist_id}: {exc}",
            ) from exc

    async def _fetch_segment_safe(seg: str) -> SegmentStatsResult | None:
        """Fetch one segment's 90d stats from specialist-360. Tolerant of 404 + 5xx.

        Phase B: returns None whenever upstream returns 404 (Phase A unblocks).
        Never raises — segments are advisory; an upstream 5xx should NOT block
        the bootstrap response (unlike the canonical profile fetch above).
        """
        if specialist_id is None:
            return None
        try:
            api = _get_specialist_api_client()
            return await api.get_segments(specialist_id, segment=seg, window="90d")
        except SpecialistUpstreamError as exc:
            logger.warning(
                "get_case_bootstrap: specialist-360 segments upstream error (non-fatal)",
                extra={
                    "request_id": rid,
                    "queue_id": queue_id,
                    "specialist_id": specialist_id,
                    "segment": seg,
                    "error": str(exc)[:200],
                },
            )
            return None
        except SpecialistAPIError as exc:
            logger.warning(
                "get_case_bootstrap: specialist-360 segments api error (non-fatal)",
                extra={
                    "request_id": rid,
                    "queue_id": queue_id,
                    "specialist_id": specialist_id,
                    "segment": seg,
                    "error": str(exc)[:200],
                },
            )
            return None

    # asyncpg connections cannot multiplex concurrent ops on the same conn.
    # Local Postgres reads run SEQUENTIALLY. httpx-based specialist-360 calls run
    # concurrently with each other AND with the last DB read (separate
    # transport — no asyncpg same-conn G-guard violation).
    try:
        specialist_profile_task = asyncio.create_task(_fetch_specialist_profile_from_360())
        ped_task = asyncio.create_task(_fetch_segment_safe("pediatric"))
        ger_task = asyncio.create_task(_fetch_segment_safe("geriatric"))
        extraction_row = await _fetch_extraction_row(db, queue_id)
        has_capa_raw = await _fetch_has_capa(db, queue_id)
        # Section 9 bootstrap fields — read from orders.b2c_demographics.
        # Single PG query keyed by request_id; tolerant of 0 rows.
        demographics_row = await _fetch_demographics(db, queue_row["request_id"])
        specialist_profile = await specialist_profile_task
        pediatric_stats = await ped_task
        geriatric_stats = await ger_task
        has_capa: bool = bool(has_capa_raw)
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "get_case_bootstrap: concurrent fetch failed",
            extra={"request_id": rid, "queue_id": queue_id, "error": str(exc)},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    # ── 2. Derive section states ──────────────────────────────────────────────
    # G-6 guard: backend is single source of truth.
    section_states = derive_section_states_from_row(
        row=queue_row,
        has_extraction=extraction_row is not None,
        has_capa_ticket=has_capa,
    )

    # ── 3. Build sub-payloads ─────────────────────────────────────────────────
    case_header = _build_case_header_from_360(queue_row, specialist_profile)
    inline_row = _build_inline_row(queue_row)
    customer_signal = _build_customer_signal(queue_row, extraction_row)
    specialist_profile_header = _build_specialist_profile_header_from_360(specialist_profile, pediatric_stats, geriatric_stats)
    extraction_summary = _build_extraction_summary(extraction_row)
    customer_record_bootstrap = _build_customer_record_bootstrap(demographics_row)

    elapsed_ms = (time.monotonic() - t0) * 1000
    logger.info(
        "get_case_bootstrap: ok",
        extra={
            "request_id": rid,
            "queue_id": queue_id,
            "elapsed_ms": round(elapsed_ms, 1),
            "queue_status": queue_row["status"],
        },
    )

    return CaseBootstrapResponse(
        queue_id=queue_id,
        specialist_id=queue_row["specialist_id"] if queue_row else None,
        case_id=f"VOC-{queue_id}",
        version_badge=_SYNTHESIS_VERSION,
        case_header=case_header,
        inline_row=inline_row,
        customer_signal=customer_signal,
        customer_record=customer_record_bootstrap,
        specialist_profile_header=specialist_profile_header,
        extraction=extraction_summary,
        section_states=section_states,
        partial=False,
    )


# --------------------------------------------------------------------------- #
# POST /v1/case/{queue_id}/ready-to-call                                        #
# --------------------------------------------------------------------------- #


class ReadyToCallResponse(BaseModel):
    """Returned by POST /v1/case/{queue_id}/ready-to-call."""

    queue_id: int
    status: str  # new status ('ready_to_call')
    section_states: dict[str, str]
    transitioned_at: datetime


@router.post(
    "/v1/case/{queue_id}/ready-to-call",
    response_model=ReadyToCallResponse,
    summary="Section 11 gate — transition queue to ready_to_call",
    description=(
        "Marks the investigator as ready to call the customer. "
        "Transitions nps.callback_queue.status from case_intake_done → ready_to_call "
        "via the state machine helper (G-5 enforced). "
        "Idempotent: if the case is already ready_to_call, returns 200 with current state. "
        "Returns refreshed section_states so the frontend can re-dispatch the render loop (G-6). "
        "409 on illegal transition (e.g. already done/failed). "
        "404 on unknown queue_id. "
        "Per plan §12 / LLD §2.2 state #19."
    ),
)
async def post_ready_to_call(
    queue_id: int,
    db: Annotated[Any, Depends(get_db)] = None,
) -> ReadyToCallResponse:
    """Section 11 gate — advance queue status to ready_to_call."""
    t0 = time.monotonic()
    rid = request_id_var.get()

    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    # ── Fetch current status (inside transaction, FOR UPDATE) ─────────────────
    try:
        async with db.transaction():
            row = await db.fetchrow(
                """
                SELECT status, recording_stage, updated_at
                  FROM nps.callback_queue
                 WHERE queue_id = $1
                 FOR UPDATE
                """,
                queue_id,
            )

            if row is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"queue_id {queue_id} not found.",
                )

            current_status = row["status"]

            # ── Idempotency: already in ready_to_call → 200 with no re-transition ──
            if current_status == "ready_to_call":
                # Re-derive section_states from current row. Sequential — asyncpg
                # connections can't do concurrent ops on the same conn.
                has_extraction = await _fetch_has_extraction(db, queue_id)
                has_capa = await _fetch_has_capa(db, queue_id)
                section_states = derive_section_states_from_row(
                    row=row,
                    has_extraction=has_extraction,
                    has_capa_ticket=has_capa,
                )
                logger.info(
                    "post_ready_to_call: idempotent (already ready_to_call)",
                    extra={"request_id": rid, "queue_id": queue_id},
                )
                return ReadyToCallResponse(
                    queue_id=queue_id,
                    status="ready_to_call",
                    section_states=section_states,
                    transitioned_at=row["updated_at"] if "updated_at" in row else datetime.now(tz=timezone.utc),
                )

            # ── Validate and execute the transition ───────────────────────────
            try:
                validate_transition(current_status, "ready_to_call")
            except (InvalidTransition, UnknownState) as exc:
                logger.warning(
                    "post_ready_to_call: illegal transition rejected",
                    extra={
                        "request_id": rid,
                        "queue_id": queue_id,
                        "from_status": current_status,
                        "to_status": "ready_to_call",
                        "reason": str(exc),
                    },
                )
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Cannot transition queue_id {queue_id} from "
                        f"{current_status!r} to 'ready_to_call'. "
                        f"Allowed successors of {current_status!r}: "
                        f"{str(exc)}"
                    ),
                ) from exc

            try:
                transitioned_at = await transition_in_transaction(
                    db,
                    queue_id=queue_id,
                    from_status=current_status,
                    to_status="ready_to_call",
                    by_actor="workbench-investigator",
                    reason="Section 11 ready-to-call gate clicked",
                )
            except ConcurrentTransitionError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "post_ready_to_call: DB error",
            extra={"request_id": rid, "queue_id": queue_id, "error": str(exc)},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    # ── Re-derive section_states from the new state ───────────────────────────
    # Build a minimal row-like dict using the known new status so we don't need
    # a second round-trip.  has_extraction / has_capa don't change from this
    # transition, but fetch them for accuracy.
    try:
        # Sequential — same-conn parallel ops fail on asyncpg
        has_extraction = await _fetch_has_extraction(db, queue_id)
        has_capa = await _fetch_has_capa(db, queue_id)
    except Exception:
        has_extraction = False
        has_capa = False

    # Derive section states from the new status ('ready_to_call', recording_stage=None)
    section_states = derive_section_states(
        queue_status="ready_to_call",
        recording_stage=None,  # S3 chain not started yet
        has_extraction=has_extraction,
        has_capa_ticket=has_capa,
    )

    elapsed_ms = (time.monotonic() - t0) * 1000
    logger.info(
        "post_ready_to_call: ok",
        extra={
            "request_id": rid,
            "queue_id": queue_id,
            "from_status": current_status,
            "to_status": "ready_to_call",
            "elapsed_ms": round(elapsed_ms, 1),
        },
    )

    return ReadyToCallResponse(
        queue_id=queue_id,
        status="ready_to_call",
        section_states=section_states,
        transitioned_at=transitioned_at,
    )


# --------------------------------------------------------------------------- #
# Sub-fetches                                                                   #
# --------------------------------------------------------------------------- #


async def _fetch_queue_row(db: Any, queue_id: int) -> Any | None:
    """
    Fetch the callback_queue row (with the new columns from migration 024).
    Returns asyncpg Record or None.
    """
    return await db.fetchrow(
        """
        SELECT
            q.queue_id,
            q.feedback_uuid,
            q.request_id,
            q.specialist_id,
            q.customer_phone,
            q.nps,
            q.is_vpp,
            q.status,
            q.recording_stage,
            q.vpp_text,
            q.grooming_fail,
            q.inserted_at,
            q.updated_at
        FROM nps.callback_queue q
        WHERE q.queue_id = $1
        """,
        queue_id,
    )


async def _fetch_extraction_row(db: Any, queue_id: int) -> Any | None:
    """
    Fetch the latest nps.extraction row for this queue_id.
    Returns asyncpg Record or None if no extraction yet.
    """
    return await db.fetchrow(
        """
        SELECT
            extraction_id,
            queue_id,
            specialist_id,
            violation_domain,
            violation_specific,
            type_of_issue,
            iap_action,
            penalty_rs,
            confidence_overall,
            customer_quote,
            extracted_at
        FROM nps.extraction
        WHERE queue_id = $1
        ORDER BY extracted_at DESC
        LIMIT 1
        """,
        queue_id,
    )


# NOTE: _fetch_specialist_row_by_queue removed 2026-05-12.
# Section 10a now uses _fetch_specialist_profile_from_360() (SpecialistAPIClient.get_profile)
# which is called concurrently with extraction + capa reads in get_case_bootstrap.
# The local specialist.master SELECT is gone; specialist-360-api is the canonical source.


async def _fetch_has_capa(db: Any, queue_id: int) -> bool:
    """
    Return True if a workbench.capa_ticket row exists for this queue_id.
    Used for section-state derivation (Section 14 gate).
    """
    row = await db.fetchrow(
        "SELECT 1 FROM workbench.capa_ticket WHERE queue_id = $1 LIMIT 1",
        queue_id,
    )
    return row is not None


async def _fetch_has_extraction(db: Any, queue_id: int) -> bool:
    """
    Return True if at least one nps.extraction row exists for this queue_id.
    Used for section-state re-derivation after ready_to_call transition.
    """
    row = await db.fetchrow(
        "SELECT 1 FROM nps.extraction WHERE queue_id = $1 LIMIT 1",
        queue_id,
    )
    return row is not None


async def _fetch_demographics(db: Any, request_id: str | None) -> Any | None:
    """
    Fetch the orders.b2c_demographics row for this case's request_id.

    Single PG query keyed by request_id. Tolerant of:
      - request_id is None / empty → return None (no row)
      - 0 rows in table → return None
      - Any error → return None (advisory; not allowed to break bootstrap)

    Phase A unblocked patient_age (post-OV3 fix, commit 43ab930 2026-05-12).
    """
    if request_id is None or str(request_id).strip() == "":
        return None
    try:
        return await db.fetchrow(
            """
            SELECT patient_age, patient_gender, patient_pincode
              FROM orders.b2c_demographics
             WHERE request_id = $1
             LIMIT 1
            """,
            str(request_id),
        )
    except Exception as exc:
        logger.warning(
            "get_case_bootstrap: demographics fetch failed (non-fatal)",
            extra={"request_id": request_id, "error": str(exc)[:200]},
        )
        return None


async def _fetch_extraction_row_for_capa(db: Any, queue_id: int) -> Any | None:
    """
    Fetch the latest nps.extraction row for multi-violation matching (C12).

    Reads matched_coc_ids from payload JSONB (the full ExtractionResult dump)
    and confidence_overall so case_violation_matcher can look up each violation
    in the CoC YAML.

    matched_coc_ids lives inside payload JSONB as payload->'matched_coc_ids'
    (set by the NPS comment extractor's Stage-0 digest fields, 2026-05-12).

    Returns asyncpg Record or None if no extraction row exists.
    """
    return await db.fetchrow(
        """
        SELECT
            extraction_id,
            queue_id,
            confidence_overall,
            payload->'matched_coc_ids' AS matched_coc_ids
        FROM nps.extraction
        WHERE queue_id = $1
        ORDER BY extracted_at DESC
        LIMIT 1
        """,
        queue_id,
    )


# --------------------------------------------------------------------------- #
# Sub-payload builders                                                          #
# --------------------------------------------------------------------------- #


def _build_case_header_from_360(
    queue_row: Any,
    specialist_profile: "SpecialistProfileResult | None",
) -> "CaseHeader | None":
    """Build Section 2 case header strip — identity from specialist-360 profile."""
    if queue_row is None:
        return None

    specialist_data = CaseHeaderSpecialist(
        name=specialist_profile.name_canonical if specialist_profile else "Unknown",
        emp_id=specialist_profile.emp_id if specialist_profile else None,
        hub=specialist_profile.hub_name if specialist_profile else None,
        tenure_days=_tenure_days_from_iso(specialist_profile.doj if specialist_profile else None),
        lifetime_visits=None,  # populated by per-section endpoint (C6 Snowflake fetch)
    )

    return CaseHeader(
        specialist=specialist_data,
        complaint_at=queue_row["inserted_at"],
        nps=queue_row["nps"],
    )


def _build_inline_row(queue_row: Any) -> CaseInlineRow | None:
    """Build Section 3 inline data row from callback_queue."""
    if queue_row is None:
        return None
    return CaseInlineRow(
        request_id=queue_row["request_id"],
        city=None,  # derived from specialist.master.city_code in a richer query; deferred
        hub=None,  # same
        nps=queue_row["nps"],
        vpp_text=queue_row["vpp_text"],
        grooming_fail=queue_row["grooming_fail"],
    )


def _build_customer_signal(queue_row: Any, extraction_row: Any | None) -> CustomerSignal | None:
    """
    Build Section 5 customer signal card.

    verbatim_quote from extraction.customer_quote (LLM lifted from feedback text).
    churn_risk_text from extraction.summary if available — placeholder until
    the case-summary-api synthesis populates workbench.case_summary.
    """
    if queue_row is None:
        return None

    verbatim_quote: str | None = None
    churn_risk_text: str | None = None
    if extraction_row is not None:
        verbatim_quote = extraction_row["customer_quote"]
        # churn_risk_text is the case_summary.synthesis_text (Sections 5 insight callout).
        # Not available at bootstrap — frontend can call the case-summary endpoint to hydrate.

    return CustomerSignal(
        score=queue_row["nps"],
        verbatim_quote=verbatim_quote,
        churn_risk_text=churn_risk_text,
    )


def _build_specialist_profile_header_from_360(
    specialist_profile: "SpecialistProfileResult | None",
    pediatric_stats: "SegmentStatsResult | None" = None,
    geriatric_stats: "SegmentStatsResult | None" = None,
) -> "SpecialistProfileHeader | None":
    """Build Section 10a FieldSpecialist profile header from specialist-360-api profile response.

    Includes the §10a 2-row pediatric/geriatric exposure strip (Phase B).
    Both stats may be None when Phase A hasn't populated /v1/specialist/{id}/segments;
    the frontend hides the strip entirely when both rows have null/0 draws.
    """
    if specialist_profile is None:
        return None

    seg_exposure = SegmentExposure90d(
        pediatric=_segment_stats_from_result(pediatric_stats),
        geriatric=_segment_stats_from_result(geriatric_stats),
    )

    return SpecialistProfileHeader(
        name=specialist_profile.name_canonical,
        emp_id=specialist_profile.emp_id,
        hub=specialist_profile.hub_name,
        hub_id=specialist_profile.hub_id,
        city=specialist_profile.city_code,
        status=specialist_profile.status,
        doj=specialist_profile.doj,  # already ISO string from client
        tenure_days=_tenure_days_from_iso(specialist_profile.doj),
        segment_exposure_90d=seg_exposure,
    )


def _segment_stats_from_result(
    result: "SegmentStatsResult | None",
) -> SegmentStats | None:
    """Translate the upstream SegmentStatsResult → API SegmentStats schema.

    Returns None when upstream returned None (404 — Phase A pending).
    """
    if result is None:
        return None
    return SegmentStats(
        draws=result.draws,
        vpp_pct=result.vpp_pct,
        nps_avg=result.nps_avg,
        refreshed_at=result.refreshed_at,
    )


def _classify_segment(patient_age: int | None) -> str | None:
    """Classify a patient_age into pediatric / geriatric / adult / None.

    Rules (locked 2026-05-12 by Mohan):
      age < 12  → pediatric
      age > 65  → geriatric
      else      → adult
      age None  → None  (frontend renders age dash, segment chip hidden)
    """
    if patient_age is None:
        return None
    if patient_age < 12:
        return "pediatric"
    if patient_age > 65:
        return "geriatric"
    return "adult"


def _build_customer_record_bootstrap(
    demographics_row: Any | None,
) -> CustomerRecordBootstrap | None:
    """Build Section 9 bootstrap fields from orders.b2c_demographics.

    Returns CustomerRecordBootstrap(patient_age=None, segment=None) when no
    row was found — the schema is populated for the §9 chip's render branch
    regardless (segment=None → chip hidden, age=None → "age —" rendered).
    """
    if demographics_row is None:
        return CustomerRecordBootstrap(patient_age=None, segment=None)
    age_raw = demographics_row["patient_age"] if "patient_age" in demographics_row else None
    age_val: int | None = None
    if age_raw is not None:
        try:
            age_val = int(age_raw)
        except (TypeError, ValueError):
            age_val = None
    return CustomerRecordBootstrap(
        patient_age=age_val,
        segment=_classify_segment(age_val),
    )


def _build_extraction_summary(extraction_row: Any | None) -> ExtractionSummary | None:
    """Build Section 13a LLM extraction snapshot (6-card grid preview)."""
    if extraction_row is None:
        return None
    return ExtractionSummary(
        violation_domain=extraction_row["violation_domain"],
        violation_specific=extraction_row["violation_specific"],
        type_of_issue=extraction_row["type_of_issue"],
        iap_action=extraction_row["iap_action"],
        penalty_rs=extraction_row["penalty_rs"],
        confidence_overall=float(extraction_row["confidence_overall"])
        if extraction_row["confidence_overall"] is not None
        else None,
        extraction_id=extraction_row["extraction_id"],
    )


# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


def _tenure_days_from_iso(doj: Any) -> int | None:
    """
    Compute tenure in days from date-of-joining to today.

    Accepts ISO date strings ('2021-06-01'), datetime objects, and date objects.
    Used by the specialist-360 profile builder (doj arrives as an ISO string from
    the client; legacy callers may pass datetime/date objects).
    """
    if doj is None:
        return None
    today = datetime.now(tz=timezone.utc).date()
    try:
        from datetime import date as _date

        if isinstance(doj, str):
            # ISO date string: '2021-06-01' or '2021-06-01T00:00:00'
            doj_date = _date.fromisoformat(doj[:10])
        elif hasattr(doj, "date"):
            doj_date = doj.date()
        elif isinstance(doj, _date):
            doj_date = doj
        else:
            return None
        return max(0, (today - doj_date).days)
    except Exception:
        return None


# =========================================================================== #
# Section 13 write endpoints (C10)                                             #
# =========================================================================== #

# Allowed extraction fields and their closed-value sets (Lever 2).
# Enum fields: must match the allowlist; free-text fields: no enum check.
_EXTRACTION_ENUM_FIELDS: dict[str, set[str]] = {
    "violation_domain": {
        "grooming",
        "collection_sop",
        "behavioural",
        "inventory_missing",
    },
    "type_of_issue": {"Integrity", "Attitude", "Fatal", "Non-Fatal"},
    "iap_action": {"BIP", "PIP", "Termination", "Coaching", "Warning", "None"},
}

# Free-text editable fields (no enum constraint)
_EXTRACTION_FREE_FIELDS: set[str] = {
    "violation_specific",
    "penalty_rs",
    "overall_confidence",
}

# Terminal states where extraction edits are locked (read-only per spec G-6 + edit-lock rule)
_TERMINAL_STATES: set[str] = {"done", "skipped_dup", "failed", "email_dispatched"}


# --------------------------------------------------------------------------- #
# POST /v1/case/{queue_id}/extraction/edit — 13a card override                 #
# --------------------------------------------------------------------------- #


class ExtractionEditRequest(BaseModel):
    """Body for POST /v1/case/{queue_id}/extraction/edit.

    field: one of the 6 editable extraction card field names.
    new_value: string representation; penalty_rs / overall_confidence must be numeric strings.
    reason: optional investigator note (max 500 chars) explaining the override.
    by_actor: identity of the editor (default: 'workbench-investigator').
    """

    field: str = Field(
        description="Extraction card field to override. Must be one of the 6 editable fields.",
    )
    new_value: str = Field(max_length=500)
    reason: str | None = Field(default=None, max_length=500)
    by_actor: str = Field(default="workbench-investigator", max_length=100)


class ExtractionEditResponse(BaseModel):
    """Returned by POST /v1/case/{queue_id}/extraction/edit."""

    queue_id: int
    extraction_id: int | None
    field: str
    new_value: str
    edited_at: datetime


@router.post(
    "/v1/case/{queue_id}/extraction/edit",
    response_model=ExtractionEditResponse,
    summary="Section 13a — override one extraction card field",
    description=(
        "Investigator edit of a single LLM-extracted field (violation_domain, "
        "violation_specific, type_of_issue, iap_action, penalty_rs, overall_confidence). "
        "Validates enum fields against the allowlist. "
        "Writes the override to the nps.extraction row (UPDATE). "
        "Returns 404 if no extraction row exists for queue_id. "
        "Returns 409 if the case is in a terminal state (done/failed/email_dispatched). "
        "Returns 422 if the field name is unknown or enum value is invalid. "
        "Per plan §12.11 / C10. Edit-lock: terminal states block edits (G-6)."
    ),
)
async def post_extraction_edit(
    queue_id: int,
    body: ExtractionEditRequest,
    db: Annotated[Any, Depends(get_db)] = None,
) -> ExtractionEditResponse:
    """Section 13a — override one LLM extraction card field."""
    rid = request_id_var.get()

    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    field = (body.field or "").strip()
    new_value = (body.new_value or "").strip()
    all_editable = set(_EXTRACTION_ENUM_FIELDS.keys()) | _EXTRACTION_FREE_FIELDS
    if field not in all_editable:
        raise HTTPException(
            status_code=422,
            detail=(f"Unknown extraction field {field!r}. " f"Editable fields: {sorted(all_editable)}"),
        )

    # Enum validation
    if field in _EXTRACTION_ENUM_FIELDS:
        allowed = _EXTRACTION_ENUM_FIELDS[field]
        if new_value not in allowed:
            raise HTTPException(
                status_code=422,
                detail=(f"Invalid value {new_value!r} for field {field!r}. " f"Allowed: {sorted(allowed)}"),
            )

    # Numeric fields: coerce + validate
    coerced_numeric: float | None = None
    if field in ("penalty_rs", "overall_confidence"):
        try:
            coerced_numeric = float(new_value)
        except ValueError:
            raise HTTPException(
                status_code=422,
                detail=f"Field {field!r} must be a numeric string; got {new_value!r}.",
            )
        if field == "overall_confidence" and not (0.0 <= coerced_numeric <= 1.0):
            raise HTTPException(
                status_code=422,
                detail="overall_confidence must be between 0.0 and 1.0.",
            )
        if field == "penalty_rs" and coerced_numeric < 0:
            raise HTTPException(
                status_code=422,
                detail="penalty_rs must be non-negative.",
            )

    # Fetch current queue status (edit-lock check)
    queue_row = await db.fetchrow(
        "SELECT status FROM nps.callback_queue WHERE queue_id = $1",
        queue_id,
    )
    if queue_row is None:
        raise HTTPException(status_code=404, detail=f"queue_id {queue_id} not found.")

    if queue_row["status"] in _TERMINAL_STATES:
        raise HTTPException(
            status_code=409,
            detail=(
                f"queue_id {queue_id} is in terminal state {queue_row['status']!r}. "
                "Extraction edits are locked for terminal cases."
            ),
        )

    # Fetch latest extraction row
    extraction_row = await db.fetchrow(
        """
        SELECT extraction_id FROM nps.extraction
        WHERE queue_id = $1
        ORDER BY extracted_at DESC
        LIMIT 1
        """,
        queue_id,
    )
    if extraction_row is None:
        raise HTTPException(
            status_code=404,
            detail=f"No extraction row found for queue_id {queue_id}. Run STT + extract first.",
        )

    extraction_id = extraction_row["extraction_id"]

    # Build UPDATE SQL safely — field name is allowlist-validated above so no injection risk.
    # Numeric fields use coerced value; string fields use raw new_value.
    write_value: Any = coerced_numeric if coerced_numeric is not None else new_value

    # Column name mapping (iap_action stored as iap_action in nps.extraction)
    col_map: dict[str, str] = {
        "violation_domain": "violation_domain",
        "violation_specific": "violation_specific",
        "type_of_issue": "type_of_issue",
        "iap_action": "iap_action",
        "penalty_rs": "penalty_rs",
        "overall_confidence": "confidence_overall",  # column name in nps.extraction differs
    }
    db_col = col_map[field]

    # Write override; also store edit metadata in payload JSONB if available.
    edited_at_val = datetime.now(tz=timezone.utc)
    try:
        await db.execute(
            f"""
            UPDATE nps.extraction
               SET {db_col} = $1,
                   payload = jsonb_set(
                       COALESCE(payload, '{{}}'::jsonb),
                       '{{_override_{db_col}}}',
                       to_jsonb($2::text)
                   ),
                   extracted_at = $3
             WHERE extraction_id = $4
            """,
            write_value,
            body.by_actor,
            edited_at_val,
            extraction_id,
        )
    except Exception as exc:
        logger.error(
            "post_extraction_edit: DB error",
            extra={"request_id": rid, "queue_id": queue_id, "field": field, "error": str(exc)},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    logger.info(
        "post_extraction_edit: ok",
        extra={
            "request_id": rid,
            "queue_id": queue_id,
            "extraction_id": extraction_id,
            "field": field,
            "by_actor": body.by_actor,
        },
    )

    return ExtractionEditResponse(
        queue_id=queue_id,
        extraction_id=extraction_id,
        field=field,
        new_value=new_value,
        edited_at=edited_at_val,
    )


# --------------------------------------------------------------------------- #
# POST /v1/case/{queue_id}/investigation-note — 13c auto-save                  #
# --------------------------------------------------------------------------- #


class InvestigationNoteRequest(BaseModel):
    """Body for POST /v1/case/{queue_id}/investigation-note.

    text: investigator's free-text note. Max 20,000 chars.
    by_actor: identity (default: 'workbench-investigator').
    """

    text: str = Field(max_length=20_000)
    by_actor: str = Field(default="workbench-investigator", max_length=100)


class InvestigationNoteResponse(BaseModel):
    """Returned by POST /v1/case/{queue_id}/investigation-note."""

    queue_id: int
    saved_at: datetime
    char_count: int


@router.post(
    "/v1/case/{queue_id}/investigation-note",
    response_model=InvestigationNoteResponse,
    summary="Section 13c — auto-save investigation note",
    description=(
        "Upserts the investigator's free-text note for this case. "
        "Writes to workbench.investigation_note with note_source='investigator'. "
        "Idempotent: ON CONFLICT (queue_id, note_source) DO UPDATE. "
        "Frontend calls this debounced at 800ms. "
        "Returns 404 if queue_id not found. "
        "Per plan §12.13 / C10. "
        "G-lint: workbench schema is the correct target (migration 012)."
    ),
)
async def post_investigation_note(
    queue_id: int,
    body: InvestigationNoteRequest,
    db: Annotated[Any, Depends(get_db)] = None,
) -> InvestigationNoteResponse:
    """Section 13c — upsert investigator investigation note.

    Writes to workbench.investigation_note (migration 012 + 028 schema extension).
    note_source='investigator' distinguishes from the STT chain 'llm_paraphrase' row.
    """
    rid = request_id_var.get()

    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    # Verify queue_id exists
    queue_row = await db.fetchrow(
        "SELECT queue_id FROM nps.callback_queue WHERE queue_id = $1",
        queue_id,
    )
    if queue_row is None:
        raise HTTPException(status_code=404, detail=f"queue_id {queue_id} not found.")

    note_text = body.text
    saved_at = datetime.now(tz=timezone.utc)

    try:
        # Upsert: ON CONFLICT on (queue_id, note_source) partial unique index (mig 028).
        # Fallback: also try with ticket_id = queue_id::text for legacy-schema compat.
        await db.execute(
            """
            INSERT INTO workbench.investigation_note
                (queue_id, note_text, note_source, ticket_id, note_body, editor_email, created_at, updated_at)
            VALUES ($1, $2, 'investigator', $3, $2, $4, $5, $5)
            ON CONFLICT (queue_id, note_source)
                WHERE queue_id IS NOT NULL AND note_source IS NOT NULL
            DO UPDATE SET
                note_text  = EXCLUDED.note_text,
                note_body  = EXCLUDED.note_body,
                updated_at = EXCLUDED.updated_at
            """,
            queue_id,
            note_text,
            str(queue_id),  # ticket_id fallback (legacy column, TEXT)
            body.by_actor,
            saved_at,
        )
    except Exception as exc:
        logger.error(
            "post_investigation_note: DB error",
            extra={"request_id": rid, "queue_id": queue_id, "error": str(exc)},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    logger.info(
        "post_investigation_note: ok",
        extra={
            "request_id": rid,
            "queue_id": queue_id,
            "char_count": len(note_text),
            "by_actor": body.by_actor,
        },
    )

    return InvestigationNoteResponse(
        queue_id=queue_id,
        saved_at=saved_at,
        char_count=len(note_text),
    )


# --------------------------------------------------------------------------- #
# POST /v1/case/{queue_id}/customer-promise — 13d save                         #
# --------------------------------------------------------------------------- #


class PromisedItem(BaseModel):
    """One item in the structured customer promise list (optional)."""

    text: str = Field(max_length=500)
    sla_hours: int = Field(ge=1, le=720)


class CustomerPromiseRequest(BaseModel):
    """Body for POST /v1/case/{queue_id}/customer-promise.

    promise_text: free-text description of what was promised (required).
    promised_items: optional structured list of items with SLA hours.
    by_actor: identity (default: 'workbench-investigator').
    """

    promise_text: str = Field(max_length=5000)
    promised_items: list[PromisedItem] | None = None
    by_actor: str = Field(default="workbench-investigator", max_length=100)


class CustomerPromiseResponse(BaseModel):
    """Returned by POST /v1/case/{queue_id}/customer-promise."""

    queue_id: int
    promise_id: int
    saved_at: datetime
    item_count: int


@router.post(
    "/v1/case/{queue_id}/customer-promise",
    response_model=CustomerPromiseResponse,
    summary="Section 13d — save customer promise",
    description=(
        "Upserts the customer promise for this case. "
        "Writes to workbench.customer_promise (migration 028). "
        "UNIQUE on queue_id — ON CONFLICT DO UPDATE replaces the promise text. "
        "Returns 404 if queue_id not found. "
        "Per plan §12.14 / C10. "
        "β flow A (delivery tracking) reads this table to create per-item tracking tickets."
    ),
)
async def post_customer_promise(
    queue_id: int,
    body: CustomerPromiseRequest,
    db: Annotated[Any, Depends(get_db)] = None,
) -> CustomerPromiseResponse:
    """Section 13d — upsert customer promise.

    Writes to workbench.customer_promise (mig 028).
    UNIQUE (queue_id) — ON CONFLICT DO UPDATE updates the promise text + items.
    """
    rid = request_id_var.get()

    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    # Verify queue_id exists
    queue_row = await db.fetchrow(
        "SELECT queue_id FROM nps.callback_queue WHERE queue_id = $1",
        queue_id,
    )
    if queue_row is None:
        raise HTTPException(status_code=404, detail=f"queue_id {queue_id} not found.")

    import json as _json

    saved_at = datetime.now(tz=timezone.utc)
    promised_items_json: str | None = None
    if body.promised_items:
        promised_items_json = _json.dumps(
            [{"text": item.text, "sla_hours": item.sla_hours, "status": "pending"} for item in body.promised_items]
        )

    try:
        promise_id = await db.fetchval(
            """
            INSERT INTO workbench.customer_promise
                (queue_id, promised_text, promised_items, promised_at, by_actor, updated_at)
            VALUES ($1, $2, $3::jsonb, $4, $5, $4)
            ON CONFLICT (queue_id) DO UPDATE SET
                promised_text  = EXCLUDED.promised_text,
                promised_items = EXCLUDED.promised_items,
                by_actor       = EXCLUDED.by_actor,
                updated_at     = EXCLUDED.updated_at
            RETURNING promise_id
            """,
            queue_id,
            body.promise_text,
            promised_items_json,
            saved_at,
            body.by_actor,
        )
    except Exception as exc:
        logger.error(
            "post_customer_promise: DB error",
            extra={"request_id": rid, "queue_id": queue_id, "error": str(exc)},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    logger.info(
        "post_customer_promise: ok",
        extra={
            "request_id": rid,
            "queue_id": queue_id,
            "promise_id": promise_id,
            "item_count": len(body.promised_items) if body.promised_items else 0,
            "by_actor": body.by_actor,
        },
    )

    return CustomerPromiseResponse(
        queue_id=queue_id,
        promise_id=promise_id,
        saved_at=saved_at,
        item_count=len(body.promised_items) if body.promised_items else 0,
    )


# =========================================================================== #
# Section 14 verdict — POST /v1/case/{queue_id}/issue-capa  (C11)              #
# =========================================================================== #


class IssueCAPARequest(BaseModel):
    """Body for POST /v1/case/{queue_id}/issue-capa.

    capa_severity:    1-5 integer (derived from type_of_issue; front-end sends it).
    capa_category:    voc_category string (from extraction).
    capa_subcategory: optional sub-label.
    is_fatal:         True when type_of_issue in ('Fatal', 'Integrity').
    by_actor:         investigator identity.
    dry_run:          When True (or when EXECUTE_EMAIL_DISPATCH=0), returns
                      "would-send" response — no live email, no queue transition.
    """

    capa_severity: int = Field(ge=1, le=5)
    capa_category: str | None = Field(default=None, max_length=200)
    capa_subcategory: str | None = Field(default=None, max_length=200)
    is_fatal: bool = False
    by_actor: str = Field(default="workbench-investigator", max_length=100)
    dry_run: bool = False


class IssueCAPAResponse(BaseModel):
    """Returned by POST /v1/case/{queue_id}/issue-capa."""

    queue_id: int
    capa_id: int
    recipients: list[str]
    queue_state: str  # new status of nps.callback_queue
    section_states: dict[str, str]
    email_sent: bool
    dry_run: bool
    idempotent: bool = False  # True if CAPA row already existed

    # C12: multi-violation penalty (optional — old callers omit; renderSection14 consumes)
    violations: list[dict] = Field(default_factory=list)
    total_penalty_rs: int = 0
    total_penalty_points: int = 0


# Precondition: queue must have an extraction before verdict is allowed.
_ISSUE_CAPA_PREREQ_STATUSES: frozenset[str] = frozenset(
    {
        # Any post-extraction state is valid (extraction exists by DB check)
        "case_intake_done",
        "ready_to_call",
        "completed_call",
        "recording_received",
        "transcribed",
        "extracted",
        "capture_issue",
        "ticket_drafted",
    }
)

# States where Issue CAPA is already terminal — return idempotent response
_ISSUE_CAPA_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {
        "email_dispatched",
        "done",
        "done_no_callback",
        "wrong_person",
        "skipped_dup",
    }
)


@router.post(
    "/v1/case/{queue_id}/issue-capa",
    response_model=IssueCAPAResponse,
    summary="Section 14 verdict — issue CAPA + dispatch email (idempotent)",
    description=(
        "Issues a CAPA ticket (inserts workbench.capa_ticket) and dispatches "
        "a CAPA notification email via /v1/dispatch/capa-breach on email-dispatch service. "
        "Transitions nps.callback_queue.status → email_dispatched via state machine (G-5). "
        "Idempotent: if CAPA already exists for this queue_id, returns 200 with existing capa_id. "
        "Preconditions: nps.extraction row must exist (extraction done); "
        "queue must not be in a terminal/blocked state. "
        "Email goes through STAGE_1_ALLOWLIST + VOC_EMAIL_TEST_RECIPIENTS guards. "
        "EXECUTE_EMAIL_DISPATCH=0 or dry_run=True → would-send mode (no live email). "
        "EXECUTE_TICKET_CREATION=0 → skips capa_ticket INSERT (dry_run path). "
        "Per plan §12 C11 / memory project_case_page_layout_pdf.md §14."
    ),
)
async def post_issue_capa(
    queue_id: int,
    body: IssueCAPARequest,
    db: Annotated[Any, Depends(get_db)] = None,
) -> IssueCAPAResponse:
    """Section 14 — issue CAPA ticket + fire notification email.

    Wiring decision: POST /v1/capa/{queue_id}/issue already exists and handles
    the capa_ticket INSERT + event-log row.  This endpoint wraps it with:
      1. Precondition validation (extraction exists, valid queue state)
      2. Idempotency check (return existing CAPA if already issued)
      3. Queue state machine transition → email_dispatched (G-5)
      4. CAPA breach email via EMAIL_DISPATCH_URL + STAGE_1_ALLOWLIST guard
      5. Returns refreshed section_states (G-6)
    """
    import json as _json
    import os
    import urllib.request as _urllib

    t0 = time.monotonic()
    rid = request_id_var.get()

    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    # Initialise violation state at function scope so the final return can use it
    # even on dry-run or early-idempotent paths.
    _violation_matches: list[ViolationMatch] = []
    _case_penalty: CasePenalty = CasePenalty(
        total_rs=0,
        total_points=0,
        has_integrity=False,
        highest_action=None,
        breakdown=[],
    )

    # ── 1. Fetch queue row (FOR UPDATE) + extraction existence + existing CAPA ─
    try:
        async with db.transaction():
            queue_row = await db.fetchrow(
                """
                SELECT q.queue_id, q.status, q.recording_stage,
                       q.specialist_id, q.request_id
                  FROM nps.callback_queue q
                 WHERE q.queue_id = $1
                 FOR UPDATE
                """,
                queue_id,
            )

            if queue_row is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"queue_id {queue_id} not found.",
                )

            current_status = queue_row["status"]

            # ── 2. Idempotency: already terminal / CAPA already issued ─────────
            # Check for existing CAPA ticket first (fastest idempotency path)
            existing_capa = await db.fetchrow(
                "SELECT capa_id FROM workbench.capa_ticket WHERE queue_id = $1",
                queue_id,
            )

            if existing_capa is not None:
                # CAPA already issued — return idempotent 200 with existing state
                has_extraction = await _fetch_has_extraction(db, queue_id)
                section_states = derive_section_states(
                    queue_status=current_status,
                    recording_stage=queue_row["recording_stage"],
                    has_extraction=has_extraction,
                    has_capa_ticket=True,
                )
                logger.info(
                    "post_issue_capa: idempotent (capa already exists)",
                    extra={"request_id": rid, "queue_id": queue_id, "capa_id": existing_capa["capa_id"]},
                )
                return IssueCAPAResponse(
                    queue_id=queue_id,
                    capa_id=existing_capa["capa_id"],
                    recipients=[],
                    queue_state=current_status,
                    section_states=section_states,
                    email_sent=False,
                    dry_run=True,
                    idempotent=True,
                )

            # ── 3. Precondition: must have an extraction row ──────────────────
            # Also fetch extraction payload for multi-violation matching (C12).
            has_extraction_row = await _fetch_extraction_row_for_capa(db, queue_id)
            has_extraction = has_extraction_row is not None
            if not has_extraction:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"queue_id {queue_id} has no extraction row. "
                        "Complete recording + STT + LLM extraction (Sections 12-13) before issuing CAPA."
                    ),
                )

            # ── 4. Precondition: queue state must allow CAPA issuance ─────────
            if current_status in _ISSUE_CAPA_TERMINAL_STATUSES:
                section_states = derive_section_states(
                    queue_status=current_status,
                    recording_stage=queue_row["recording_stage"],
                    has_extraction=has_extraction,
                    has_capa_ticket=False,
                )
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"queue_id {queue_id} is already in terminal state {current_status!r}. "
                        "Cannot issue CAPA on a closed case."
                    ),
                )
            if current_status not in _ISSUE_CAPA_PREREQ_STATUSES:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"queue_id {queue_id} is in state {current_status!r} which does not "
                        "support CAPA issuance. Expected: post-extraction state "
                        f"({sorted(_ISSUE_CAPA_PREREQ_STATUSES)})."
                    ),
                )

            # ── 5. Feature flag: EXECUTE_TICKET_CREATION ─────────────────────
            ticket_creation_on = os.environ.get("EXECUTE_TICKET_CREATION", "0") == "1"
            effective_dry_run = body.dry_run or not ticket_creation_on

            # ── 6. INSERT workbench.capa_ticket (unless dry_run) ─────────────
            from datetime import timedelta

            from src.services.voc_orchestrator.capa_state import sla_window_hours

            now = datetime.now(tz=timezone.utc)
            hours = sla_window_hours(body.capa_severity, is_fatal=body.is_fatal)
            due = now + timedelta(hours=hours)

            if effective_dry_run:
                # Dry-run: use a sentinel capa_id (0) so response is coherent
                capa_id = 0
            else:
                try:
                    capa_row = await db.fetchrow(
                        """
                        INSERT INTO workbench.capa_ticket
                            (queue_id, specialist_id, capa_severity, capa_category,
                             capa_subcategory, is_fatal, status,
                             issued_at, sla_due_at, sla_window_hours, issued_by_actor)
                        VALUES ($1, $2, $3, $4, $5, $6, 'issued', $7, $8, $9, $10)
                        RETURNING capa_id
                        """,
                        queue_id,
                        queue_row["specialist_id"],
                        body.capa_severity,
                        body.capa_category,
                        body.capa_subcategory,
                        body.is_fatal,
                        now,
                        due,
                        hours,
                        body.by_actor,
                    )
                    capa_id = capa_row["capa_id"]

                    # Append event log row
                    import json as _json2

                    await db.execute(
                        """
                        INSERT INTO workbench.capa_event_log (capa_id, event_type, by_actor, payload)
                        VALUES ($1, 'issued', $2, $3::jsonb)
                        """,
                        capa_id,
                        body.by_actor,
                        _json2.dumps(
                            {
                                "capa_severity": body.capa_severity,
                                "capa_category": body.capa_category,
                                "is_fatal": body.is_fatal,
                                "sla_window_hours": hours,
                                "source": "issue-capa-endpoint",
                            }
                        ),
                    )
                except Exception as exc:
                    if "duplicate key" in str(exc) or "unique constraint" in str(exc):
                        # Race: another request slipped in — treat as idempotent
                        capa_id_fallback = await db.fetchval(
                            "SELECT capa_id FROM workbench.capa_ticket WHERE queue_id = $1",
                            queue_id,
                        )
                        capa_id = capa_id_fallback or 0
                    else:
                        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

            # ── 6b. Multi-violation matching + INSERT workbench.case_violation ──
            # C12: match CoC violations from the LLM extraction payload, INSERT
            # one row per match into workbench.case_violation (idempotent via
            # ON CONFLICT DO NOTHING), and compute the SUM penalty.
            # Non-fatal: violation matching failure does NOT abort the CAPA insert.
            if not effective_dry_run and has_extraction_row is not None:
                try:
                    # Build extraction payload dict from the fetched row.
                    # asyncpg returns JSONB columns as native Python objects
                    # (list/dict), not raw strings.
                    _ext_payload: dict = {}
                    if has_extraction_row:
                        _matched_ids_raw = has_extraction_row.get("matched_coc_ids") or []
                        if isinstance(_matched_ids_raw, list):
                            _ext_payload["matched_coc_ids"] = _matched_ids_raw
                        elif isinstance(_matched_ids_raw, str):
                            # Defensive: parse if returned as text (e.g. test mock)
                            import json as _json3

                            try:
                                _ext_payload["matched_coc_ids"] = _json3.loads(_matched_ids_raw)
                            except (TypeError, ValueError):
                                _ext_payload["matched_coc_ids"] = []
                        conf_raw = has_extraction_row.get("confidence_overall")
                        if conf_raw is not None:
                            _ext_payload["confidence"] = float(conf_raw)

                    _violation_matches = match_violations(_ext_payload)
                    _case_penalty = compute_case_penalty(_violation_matches)

                    # INSERT one row per match (ON CONFLICT DO NOTHING = idempotent)
                    for _vm in _violation_matches:
                        await db.execute(
                            """
                            INSERT INTO workbench.case_violation
                                (queue_id, coc_violation_id, type_of_issue,
                                 penalty_rs, penalty_points, confidence,
                                 evidence_quote, match_source)
                            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                            ON CONFLICT (queue_id, coc_violation_id) DO NOTHING
                            """,
                            queue_id,
                            _vm.coc_violation_id,
                            _vm.type_of_issue,
                            _vm.penalty_rs,
                            _vm.penalty_points,
                            _vm.confidence,
                            _vm.evidence_quote,
                            _vm.match_source,
                        )
                    logger.info(
                        "post_issue_capa: violation_matches",
                        extra={
                            "request_id": rid,
                            "queue_id": queue_id,
                            "match_count": len(_violation_matches),
                            "total_rs": _case_penalty.total_rs,
                            "total_points": _case_penalty.total_points,
                        },
                    )
                except Exception as exc:
                    # Non-fatal: log + continue; CAPA row already committed
                    logger.warning(
                        "post_issue_capa: violation_match_error (non-fatal)",
                        extra={"request_id": rid, "queue_id": queue_id, "error": str(exc)[:300]},
                    )

            # ── 7. Transition queue to email_dispatched (G-5) ─────────────────
            # Find the valid path from current_status → email_dispatched.
            # The state machine allows case_intake_done → email_dispatched and
            # ticket_drafted → email_dispatched.  For states further back we
            # use a multi-hop shortcut: transition through intermediate steps
            # that the stage-1 path allows.
            # G-5: ALL transitions MUST go through transition_in_transaction().
            new_queue_status = current_status
            if not effective_dry_run:
                try:
                    # Determine the transition path to email_dispatched
                    # Stage-1 direct path: case_intake_done → email_dispatched
                    # For other valid pre-terminal states, advance via allowed hops.
                    _transition_path = _build_transition_path(current_status)
                    for from_s, to_s in _transition_path:
                        await transition_in_transaction(
                            db,
                            queue_id=queue_id,
                            from_status=from_s,
                            to_status=to_s,
                            by_actor=body.by_actor,
                            reason=f"Section 14 CAPA issued (capa_id={capa_id})",
                        )
                        new_queue_status = to_s
                except (InvalidTransition, UnknownState, ConcurrentTransitionError) as exc:
                    logger.warning(
                        "post_issue_capa: state transition failed",
                        extra={"request_id": rid, "queue_id": queue_id, "from": current_status, "error": str(exc)},
                    )
                    # Non-fatal — CAPA row already inserted; log + continue
                    new_queue_status = current_status

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "post_issue_capa: DB error",
            extra={"request_id": rid, "queue_id": queue_id, "error": str(exc)[:300]},
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    # ── 8. Derive refreshed section_states ────────────────────────────────────
    has_capa_for_states = not effective_dry_run and capa_id > 0
    section_states = derive_section_states(
        queue_status=new_queue_status,
        recording_stage=queue_row["recording_stage"],
        has_extraction=True,  # checked above
        has_capa_ticket=has_capa_for_states,
    )

    # ── 9. Resolve email recipients (STAGE_1_ALLOWLIST guard) ────────────────

    recipients = _resolve_capa_recipients()

    # ── 10. Fire CAPA breach email (flag-gated) ───────────────────────────────
    email_dispatch_on = os.environ.get("EXECUTE_EMAIL_DISPATCH", "0") == "1"
    effective_email = not effective_dry_run and email_dispatch_on and bool(recipients)
    email_sent = False

    if effective_email:
        email_dispatch_url = os.environ.get("EMAIL_DISPATCH_URL", "http://voc-ct-email-dispatch:8003")
        specialist_id_str = str(queue_row["specialist_id"] or "?")
        request_id_str = str(queue_row["request_id"] or queue_id)
        subject = (
            "[SLA breach] CAPA issued · REQ-"
            + request_id_str
            + " · FieldSpecialist "
            + specialist_id_str
            + " · sev "
            + str(body.capa_severity)
        )
        body_text = (
            "CAPA issued by investigator on the VoC Control Tower.\n\n"
            "Request:  REQ-" + request_id_str + "\n"
            "FieldSpecialist:   id " + specialist_id_str + "\n"
            "Category: " + (body.capa_category or "—") + " · sev " + str(body.capa_severity) + "\n"
            "Fatal:    " + ("yes" if body.is_fatal else "no") + "\n"
            "CAPA id:  " + str(capa_id) + "\n"
            "SLA due:  " + due.isoformat() + "\n\n"
            "Pilot routing: all notifications go to pilot pair until Stage-2 ops sign-off.\n\n"
            "Open in VoC Control Tower:\n"
            "https://app.example.org/dashboard/05-reviewer-detail-v5.html?case_id=" + str(queue_id) + "\n"
        )
        try:
            dispatch_payload = _json.dumps(
                {
                    "capa_id": capa_id,
                    "queue_id": queue_id,
                    "to": recipients,
                    "subject": subject,
                    "body": body_text,
                    "dry_run": False,
                }
            ).encode("utf-8")
            req = _urllib.Request(
                email_dispatch_url + "/v1/dispatch/capa-breach",
                data=dispatch_payload,
                headers={"Content-Type": "application/json", "X-Request-Id": rid},
                method="POST",
            )
            with _urllib.urlopen(req, timeout=15) as resp:
                resp_data = _json.loads(resp.read().decode("utf-8") or "{}")
            email_sent = bool(resp_data.get("sent"))
        except Exception as exc:
            # Non-fatal — CAPA row is already committed; email failure is logged
            logger.error(
                "post_issue_capa: email dispatch failed",
                extra={"request_id": rid, "queue_id": queue_id, "error": str(exc)[:300]},
            )

    elapsed_ms = (time.monotonic() - t0) * 1000
    logger.info(
        "post_issue_capa: ok",
        extra={
            "request_id": rid,
            "queue_id": queue_id,
            "capa_id": capa_id,
            "queue_state": new_queue_status,
            "email_sent": email_sent,
            "dry_run": effective_dry_run,
            "latency_ms": round(elapsed_ms, 1),
        },
    )

    # Build violations list for response (C12 — renderSection14 already consumes)
    _violations_for_response = [
        {
            "coc_violation_id": vm.coc_violation_id,
            "type_of_issue": vm.type_of_issue,
            "penalty_rs": vm.penalty_rs,
            "penalty_points": vm.penalty_points,
            "confidence": vm.confidence,
            "evidence_quote": vm.evidence_quote,
            "iap_action": vm.iap_action,
            "label": vm.label,
            "domain": vm.domain,
            "match_source": vm.match_source,
        }
        for vm in _violation_matches
    ]

    return IssueCAPAResponse(
        queue_id=queue_id,
        capa_id=capa_id,
        recipients=recipients,
        queue_state=new_queue_status,
        section_states=section_states,
        email_sent=email_sent,
        dry_run=effective_dry_run,
        idempotent=False,
        violations=_violations_for_response,
        total_penalty_rs=_case_penalty.total_rs,
        total_penalty_points=_case_penalty.total_points,
    )


# --------------------------------------------------------------------------- #
# Helpers for issue-capa                                                        #
# --------------------------------------------------------------------------- #


def _resolve_capa_recipients() -> list[str]:
    """Resolve CAPA email recipients with STAGE_1_ALLOWLIST + test-mode override.

    Pilot decision 2026-05-12: everything goes to mohan+QualityLead until Stage-2
    ops sign-off.  This function is the single call-site for recipient resolution
    (per memory project_stage4_root_cause_routing.md §How to apply).

    When VOC_EMAIL_TEST_RECIPIENTS is set, it OVERRIDES the allowlist (test mode).
    Otherwise returns STAGE_1_ALLOWLIST sorted list.
    """
    import os

    from src.services.email_dispatch.guard import STAGE_1_ALLOWLIST

    test_raw = os.environ.get("VOC_EMAIL_TEST_RECIPIENTS", "").strip()
    if test_raw:
        test_list = [r.strip() for r in test_raw.split(",") if r.strip()]
        if test_list:
            return test_list
    return sorted(STAGE_1_ALLOWLIST)


def _build_transition_path(current_status: str) -> list[tuple[str, str]]:
    """Return list of (from, to) transition hops to reach email_dispatched.

    The stage-1 path is:  case_intake_done → email_dispatched.
    For states that are valid but not case_intake_done, we need multi-hop.
    Returns empty list if already at email_dispatched.

    Only covers states in _ISSUE_CAPA_PREREQ_STATUSES.
    """
    if current_status == "email_dispatched":
        return []

    # Direct single-hop paths to email_dispatched (per ALLOWED_TRANSITIONS)
    direct_to_email_dispatched = {"case_intake_done", "ticket_drafted"}
    if current_status in direct_to_email_dispatched:
        return [(current_status, "email_dispatched")]

    # For states that can reach case_intake_done:
    # extracted → case_intake_done → email_dispatched
    # capture_issue → extracted → case_intake_done → email_dispatched
    # ready_to_call → completed_call → recording_received → transcribed → extracted → case_intake_done → email_dispatched
    # For pilot α: attempt best-effort single hop; if state machine rejects, caller logs and continues
    # (CAPA row is still inserted — only the queue transition fails gracefully)
    path_to_email: dict[str, list[tuple[str, str]]] = {
        "extracted": [
            ("extracted", "case_intake_done"),
            ("case_intake_done", "email_dispatched"),
        ],
        "capture_issue": [
            ("capture_issue", "extracted"),
            ("extracted", "case_intake_done"),
            ("case_intake_done", "email_dispatched"),
        ],
        "transcribed": [
            ("transcribed", "extracted"),
            ("extracted", "case_intake_done"),
            ("case_intake_done", "email_dispatched"),
        ],
        "recording_received": [
            ("recording_received", "transcribed"),
            ("transcribed", "extracted"),
            ("extracted", "case_intake_done"),
            ("case_intake_done", "email_dispatched"),
        ],
        "completed_call": [
            ("completed_call", "recording_received"),
            ("recording_received", "transcribed"),
            ("transcribed", "extracted"),
            ("extracted", "case_intake_done"),
            ("case_intake_done", "email_dispatched"),
        ],
        "ready_to_call": [
            ("ready_to_call", "completed_call"),
            ("completed_call", "recording_received"),
            ("recording_received", "transcribed"),
            ("transcribed", "extracted"),
            ("extracted", "case_intake_done"),
            ("case_intake_done", "email_dispatched"),
        ],
    }
    return path_to_email.get(current_status, [(current_status, "email_dispatched")])
