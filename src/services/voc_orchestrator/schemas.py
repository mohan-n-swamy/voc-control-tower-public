"""
Pydantic v2 schemas for voc-orchestrator — per LLD §2.4.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# --------------------------------------------------------------------------- #
# Pipeline run request / response                                               #
# --------------------------------------------------------------------------- #


class PipelineRunRequest(BaseModel):
    """
    Shared request body for all pipeline trigger endpoints.
    Fields used selectively per pipeline (e.g. `rules` only for patterns/scan).
    Per LLD §2.4.
    """

    since: datetime | None = None
    until: datetime | None = None
    days: int = Field(default=7, ge=1, le=90)
    dry_run: bool = True
    specialist_filter: list[int] | None = None
    rules: list[str] | None = None
    backfill: bool = False


class PipelineRunResponse(BaseModel):
    """Per LLD §2.4."""

    run_id: int
    pipeline: str
    rows_processed: int
    errors: list[str] = Field(default_factory=list)
    started_at: datetime
    finished_at: datetime | None
    status: Literal["running", "ok", "partial", "error", "locked_out"]


# Per-worker request schemas — pipeline endpoints added 2026-05-12 to support
# llm_extract_worker / stt_worker / cdr_import / voc_sheet_sync live exercise.
# Generic PipelineRunRequest above is retained for time-window workers
# (nps_callback / specialist_sync / voc_sync).


class WorkerQueueRunRequest(BaseModel):
    """Queue-scoped workers — stt_worker, llm_extract_worker. Per LLD §6/§7."""

    queue_id: int | None = Field(
        default=None,
        ge=1,
        description="Specific queue_id to process. Omit for batch mode (worker scans).",
    )
    dry_run: bool = True
    provider: str | None = None  # stt_worker only — 'groq'/'openai'
    lang_hint: str | None = None  # stt_worker only


class CdrImportRunRequest(BaseModel):
    """cdr_import worker — LLD §5."""

    csv_path: str | None = Field(
        default=None,
        description="Absolute path to CDR CSV inside container (mounted /var/cdr). Mutually exclusive with bulk.",
    )
    bulk: bool = False
    no_fetch_recordings: bool = False
    limit: int | None = Field(default=None, ge=1, le=10000)
    dry_run: bool = True


class SheetSyncRunRequest(BaseModel):
    """voc_sheet_sync worker — LLD §9."""

    mode: Literal["append", "reconcile"]
    extraction_id: int | None = Field(default=None, ge=1)
    since: datetime | None = None
    dry_run: bool = True


# --------------------------------------------------------------------------- #
# Queue state                                                                   #
# --------------------------------------------------------------------------- #


class QueueState(BaseModel):
    """
    Aggregate snapshot of nps.callback_queue.
    Per LLD §2.4.
    """

    queue_size: int
    by_status: dict[str, int]  # status → count
    in_flight: int  # non-terminal rows within SLA window
    blocked: int  # non-terminal rows past SLA window
    last_run: datetime | None


# --------------------------------------------------------------------------- #
# Queue transition                                                              #
# --------------------------------------------------------------------------- #


class QueueTransitionRequest(BaseModel):
    """
    Manual state transition request.
    to_status must be a valid 18-state enum (per LLD §2.2).
    Per LLD §2.4.
    """

    to_status: Literal[
        "pending",
        "queued",
        "dialed",
        "no_answer",
        "requeue",
        "wrong_person",
        "completed_call",
        "recording_received",
        "transcribed",
        "extracted",
        "capture_issue",
        "case_intake_done",
        "ready_to_call",  # state #19 added 2026-05-12 (case page §11 gating)
        "ticket_drafted",
        "email_dispatched",
        "done",
        "skipped_dup",
        "failed",
        "done_no_callback",
    ]
    reason: str = Field(max_length=500)
    by_actor: str = Field(max_length=100)


class QueueTransitionResponse(BaseModel):
    """Returned by POST /v1/queue/{queue_id}/transition."""

    queue_id: int
    from_status: str
    to_status: str
    at: datetime


# --------------------------------------------------------------------------- #
# Queue row (for GET /v1/pipelines/queue/nps_callback)                         #
# --------------------------------------------------------------------------- #


class QueueRow(BaseModel):
    queue_id: int
    feedback_uuid: str
    specialist_id: int | None
    # PII strip (pass-3 P0 2026-05-14): last-4 only on list endpoint.
    # Full phone via POST /v1/case/{queue_id}/reveal-pii (audit-gated).
    customer_phone_last4: str | None
    nps: int | None
    is_vpp: bool | None
    scheduled_at: datetime | None
    status: str
    inserted_at: datetime
    updated_at: datetime


class QueueListResponse(BaseModel):
    rows: list[QueueRow]


# --------------------------------------------------------------------------- #
# Reviewer queue (drives Screen 04)                                             #
# --------------------------------------------------------------------------- #


class ReviewerQueueRow(BaseModel):
    """Joined row of nps.callback_queue + workbench.case_summary_current.

    Drives the Screen 04 reviewer queue — apex / priority / standard sections.
    All synthesis fields can be NULL for queue rows that have no synthesis yet.
    """

    case_id: int  # = queue_id (FK convention)
    queue_status: str | None = None
    feedback_uuid: str | None = None
    specialist_id: int | None = None
    # PII strip (pass-3 P0 2026-05-14): last-4 only on list endpoint.
    # Full phone via POST /v1/case/{queue_id}/reveal-pii (audit-gated).
    customer_phone_last4: str | None = None
    nps: int | None = None
    is_vpp: bool | None = None
    # VPP (Wong-Baker pain) — inverted: 5=best (mildest), 1=worst (severe).
    # `vpp_label` is the raw vpp_text from nps.callback_queue (e.g. "HurtsALittle").
    # `vpp_pct_of_cohort` is the % of all VPP responses at this level (cohort
    # baseline, used by Screen 04 chip to surface "how rare is this pain rating").
    vpp_score: int | None = None
    vpp_label: str | None = None
    vpp_pct_of_cohort: float | None = None
    queue_inserted_at: datetime | None = None
    # 2026-05-12-pm: when the customer submitted feedback in the FieldSpecialist app
    # (SPECIALIST_FEEDBACK_RESPONSES.CREATED_AT). Distinct from queue_inserted_at
    # (queued-at). Nullable for legacy rows pre-2026-05-12-pm.
    feedback_created_at: datetime | None = None

    # Synthesis (NULL when no case_summary exists yet)
    version: int | None = None
    synthesis_text: str | None = None
    synthesis_action: str | None = None
    synthesis_confidence: float | None = None
    synthesis_severity: int | None = None
    voc_category: str | None = None
    voc_subcategory: str | None = None
    is_llm_generated: bool | None = None
    edited_by: str | None = None
    edited_at: datetime | None = None
    llm_model: str | None = None
    cost_usd: float | None = None
    diff_summary: str | None = None


class ReviewerQueueResponse(BaseModel):
    rows: list[ReviewerQueueRow]
    total: int
    fatal_count: int  # synthesis_severity >= 4
    capture_issue_count: int  # confidence < 0.70
    unclaimed_count: int  # placeholder until reviewer-claim model lands


# --------------------------------------------------------------------------- #
# Pipeline list (GET /v1/pipelines/state)                                       #
# --------------------------------------------------------------------------- #


class PipelineRunSummary(BaseModel):
    run_id: int
    pipeline: str
    started_at: datetime
    finished_at: datetime | None
    started_by: str
    status: str
    rows_processed: int | None
    errors: int


class PipelineStateResponse(BaseModel):
    runs: list[PipelineRunSummary]


# --------------------------------------------------------------------------- #
# CAPA — Screen 06 family (Path A in-Postgres ticket store)                     #
# --------------------------------------------------------------------------- #


class CapaIssueRequest(BaseModel):
    """Reviewer-side: POST /v1/capa/{queue_id}/issue."""

    capa_severity: int = Field(ge=1, le=5)
    capa_category: str | None = Field(default=None, max_length=200)
    capa_subcategory: str | None = Field(default=None, max_length=200)
    is_fatal: bool = False
    by_actor: str = Field(max_length=100)


class CapaAcknowledgeRequest(BaseModel):
    """FieldSpecialist-side: POST /v1/capa/{queue_id}/acknowledge."""

    note: str | None = Field(default=None, max_length=800)
    by_actor: str = Field(default="specialist-self-service", max_length=100)


class CapaDisputeRequest(BaseModel):
    """FieldSpecialist-side: POST /v1/capa/{queue_id}/dispute."""

    reason: Literal[
        "not-me",
        "misclassified",
        "provocation",
        "outside-control",
        "other",
    ]
    note: str = Field(min_length=40, max_length=800)
    by_actor: str = Field(default="specialist-self-service", max_length=100)


class CapaRuleRequest(BaseModel):
    """Admin-side: POST /v1/capa/{queue_id}/rule (review path)."""

    ruling: Literal["upheld", "overturned"]
    note: str | None = Field(default=None, max_length=800)
    by_actor: str = Field(max_length=100)


class CapaTicketResponse(BaseModel):
    """Returned by GET /v1/capa/{queue_id} + POST endpoints. Drives Screen 06a SLA banner."""

    capa_id: int
    queue_id: int
    specialist_id: int | None
    capa_severity: int
    capa_category: str | None
    capa_subcategory: str | None
    is_fatal: bool
    status: str
    issued_at: datetime
    sla_due_at: datetime
    sla_window_hours: int
    acknowledged_at: datetime | None
    disputed_at: datetime | None
    ruled_at: datetime | None
    closed_at: datetime | None
    breached_at: datetime | None
    issued_by_actor: str
    ack_note: str | None
    dispute_reason: str | None
    dispute_note: str | None
    ruling: str | None
    ruling_note: str | None
    ruled_by_actor: str | None
    # Derived for the UI
    sla_remaining_seconds: int  # negative if breached


# --------------------------------------------------------------------------- #
# Case page bootstrap — GET /v1/case/{queue_id}                                #
# Per LLD §2.3a + plan §12.1                                                   #
# Added 2026-05-12 for the 14-section case page rewrite.                       #
# --------------------------------------------------------------------------- #


class CaseHeaderSpecialist(BaseModel):
    """FieldSpecialist identity fields inside the case header strip (Section 2)."""

    name: str
    emp_id: str | None
    hub: str | None
    tenure_days: int | None
    lifetime_visits: int | None


class CaseHeader(BaseModel):
    """Section 2 — case header strip."""

    specialist: CaseHeaderSpecialist
    complaint_at: datetime | None  # timestamp the feedback/complaint was raised
    nps: int | None


class CaseInlineRow(BaseModel):
    """Section 3 — always-visible 6-field inline data row."""

    request_id: str | None
    city: str | None
    hub: str | None
    nps: int | None
    vpp_text: str | None  # raw VPP verbatim text from callback_queue
    grooming_fail: bool | None


class CustomerSignal(BaseModel):
    """Section 5 — customer signal card."""

    score: int | None
    verbatim_quote: str | None  # raw NPS comment (no scrubbing on customer's own words)
    churn_risk_text: str | None  # LLM-generated insight (from case_summary if available)


class ViolationSummary(BaseModel):
    """One matched CoC violation for a case (Section 14 multi-violation list).

    Emitted by the issue-capa endpoint after match_violations() + INSERT into
    workbench.case_violation.  renderSection14 already consumes this shape.

    penalty_rs / penalty_points are None for Integrity-tier violations
    (those carry Termination as the action instead of a ₹/points penalty).
    """

    coc_violation_id: str
    type_of_issue: str  # Integrity | Attitude | Fatal | Non-Fatal
    penalty_rs: int | None
    penalty_points: int | None
    confidence: float | None  # 0.0-1.0; None for investigator-added
    evidence_quote: str | None = None
    iap_action: str | None = None
    label: str | None = None
    domain: str | None = None


class ExtractionSummary(BaseModel):
    """Section 13a snapshot — LLM understanding 6-card grid.

    Null when no extraction exists yet (recording not yet processed).
    All values are from nps.extraction — the latest row for this queue_id.

    violations is an optional list of matched CoC violations (added C12).
    Existing call sites that don't pass violations continue to work.
    """

    violation_domain: str | None
    violation_specific: str | None
    type_of_issue: str | None
    iap_action: str | None
    penalty_rs: int | None
    confidence_overall: float | None
    extraction_id: int | None  # for re-run / edit endpoints

    # C12: multi-violation list (optional — old call sites omit, renderSection14 handles)
    violations: list[ViolationSummary] = Field(default_factory=list)


class SegmentStats(BaseModel):
    """One segment's exposure stats (pediatric or geriatric, 90d window).

    Phase B placeholder: all fields may be null until Phase A populates the
    specialist-360 /v1/specialist/{id}/segments endpoint.
    """

    draws: int | None = None
    vpp_pct: float | None = None
    nps_avg: float | None = None
    refreshed_at: datetime | None = None


class SegmentExposure90d(BaseModel):
    """FieldSpecialist's exposure to pediatric + geriatric segments over the last 90d.

    Rendered as the §10a 2-row mini-strip under the identity block.
    Both rows may be null when the FieldSpecialist has no segment data yet
    (Phase A unblocks; in Phase B both will be null).
    """

    pediatric: SegmentStats | None = None
    geriatric: SegmentStats | None = None


class SpecialistProfileHeader(BaseModel):
    """Section 10a — FieldSpecialist identity card."""

    name: str | None
    emp_id: str | None
    hub: str | None
    hub_id: int | None  # int FK — needed by /v1/hub/{hub_id}/context (Section 10d)
    city: str | None
    status: str | None  # active / probation / abscond / leaver
    doj: str | None  # ISO date string
    tenure_days: int | None
    # Phase B (2026-05-12) — pediatric/geriatric exposure strip.
    # Null when Phase A (specialist-360 /segments endpoint) hasn't populated yet.
    segment_exposure_90d: SegmentExposure90d | None = None


class CustomerRecordBootstrap(BaseModel):
    """Section 9 — customer record fields available at bootstrap time.

    Only the per-case bootstrap fields live here (cheap PG read from
    orders.b2c_demographics). The richer Section-9 payload (prior orders,
    paraphrase, risk_pill) is still hydrated async via
    GET /v1/case/{queue_id}/customer-record.

    Phase B (2026-05-12): patient_age + segment introduced for the
    pediatric/geriatric §9 chip. Both null until Phase A populates
    orders.b2c_demographics.
    """

    patient_age: int | None = None
    # segment is computed server-side from patient_age:
    #   age < 12  → "pediatric"
    #   age > 65  → "geriatric"
    #   else      → "adult"
    #   age None  → None
    segment: str | None = None


class CaseBootstrapResponse(BaseModel):
    """
    Full bootstrap payload for the 14-section case page.

    GET /v1/case/{queue_id} → this model.
    Per LLD §2.3a and plan §12.1.

    Hydration strategy:
      - Sections 2, 3, 5:  hydrated synchronously from Postgres (cheap).
      - Section 10a header: hydrated synchronously from specialist.master.
      - Section 13a extraction: hydrated if nps.extraction row exists.
      - Sections 6, 7, 8, 9, 10b, 10c, 10d: null here; frontend calls
        per-section endpoints (C6 parallel slice) for heavy / LLM data.
      - section_states: backend source of truth (G-6 guard).
    """

    queue_id: int
    specialist_id: (
        int | None
    )  # surfaced from queue row — needed by /v1/specialist/{id}/peer-percentile (10b) + /prior-capas (10c)
    case_id: str  # "VOC-{queue_id}" display string
    version_badge: str  # "V4.2" — synthesis version tag

    case_header: CaseHeader | None
    inline_row: CaseInlineRow | None
    customer_signal: CustomerSignal | None

    # Sections 6/7 — null at bootstrap; call per-section endpoints (C6)
    freshdesk_chats: None = None  # GET /v1/case/{id}/freshdesk-context
    oms_timeline: None = None  # GET /v1/case/{id}/oms-timeline
    # Section 9 — Phase B partial: bootstrap surfaces patient_age + segment for the
    # pediatric/geriatric chip; the richer Section 9 payload (prior orders, paraphrase,
    # risk_pill) is still hydrated async via GET /v1/case/{id}/customer-record.
    customer_record: CustomerRecordBootstrap | None = None

    # Section 10 — header synchronous; percentile/capas/hub via per-section (C6)
    specialist_profile_header: SpecialistProfileHeader | None

    # Section 13a — populated if extraction exists
    extraction: ExtractionSummary | None

    # Section states — backend source of truth (G-6 guard, HLD §5.1a)
    # Keys: "2", "3", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14"
    # Values: "pending" | "active" | "done"
    section_states: dict[str, str]

    # Partial-payload flag — True if any Postgres sub-fetch failed (Snowflake unreachable etc.)
    partial: bool = False
    partial_reason: str | None = None
