"""voc_complaints_api Pydantic models.

All TIMESTAMPTZ fields → datetime. Mirror voc_complaints.case + case_action
columns from mig 076. ConfigDict(extra='allow') so future columns added
via subsequent migrations don't break this read API immediately.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

# --------------------------------------------------------------------------- #
# Source enum — checked at route level for by-source path                     #
# --------------------------------------------------------------------------- #
ALLOWED_SOURCES: tuple[str, ...] = (
    "nps_flagged",
    "social",
    "adhoc",
    "TelephonyProvider",
    "freshdesk_webhook",
    "legacy_sheet",
)

ALLOWED_PIPELINE_STATUSES: tuple[str, ...] = (
    "new",
    "triaged",
    "investigating",
    "resolved",
    "closed",
    "duplicate",
    "reopened",
)


# --------------------------------------------------------------------------- #
# Case — mirrors voc_complaints.case (50+ cols)                                #
# --------------------------------------------------------------------------- #


class Case(BaseModel):
    """Bare row of voc_complaints.case — all 50+ columns from mig 076."""

    model_config = ConfigDict(extra="allow")

    # PK + source linkage
    voc_case_id: int
    source: str
    source_pk: str

    # Join keys
    request_id: Optional[str] = None
    customer_id: Optional[int] = None
    specialist_id: Optional[int] = None
    ticket_id: Optional[str] = None
    legacy_complaint_id: Optional[int] = None

    # Time
    received_at: datetime

    # Classification
    voc_category: Optional[str] = None
    voc_subcategory: Optional[str] = None
    voc_category_source: Optional[str] = None
    voc_category_confidence: Optional[float] = None
    sentiment: Optional[str] = None
    summary: Optional[str] = None

    # Flags
    fatal_flag: Optional[bool] = None
    error_flag: Optional[bool] = None
    flagged_reasons: list[str] = Field(default_factory=list)

    # Pipeline state
    pipeline_status: str
    assigned_to: Optional[str] = None
    assigned_at: Optional[datetime] = None

    # Pre-call enrichment + call workflow
    pre_call_enrichment_at: Optional[datetime] = None
    call_attempted_at: Optional[datetime] = None
    call_completed_at: Optional[datetime] = None

    # Investigator inputs
    investigation_notes: Optional[str] = None
    customer_sentiment_post_call: Optional[str] = None
    corrective_action: Optional[str] = None
    preventive_action: Optional[str] = None
    immediate_corrective_action: Optional[str] = None
    rca_complete_at: Optional[datetime] = None
    rca_disposition: Optional[str] = None
    customer_promised: Optional[str] = None

    # CAPA round-trip
    capa_handoff_id: Optional[str] = None
    capa_handoff_at: Optional[datetime] = None
    capa_completed_at: Optional[datetime] = None
    capa_summary: Optional[str] = None

    # Durable VoC -> CAPA Wizard closure/export inputs (mig 145)
    capa_department: Optional[str] = None
    capa_is_systemic: bool = False
    capa_root_cause_draft: Optional[str] = None
    capa_root_cause_depth: Optional[str] = None
    capa_supporting_evidence_links: list[str] = Field(default_factory=list)
    capa_owner_email: Optional[str] = None
    capa_due_date: Optional[date] = None
    capa_customers_affected: int = 1
    capa_monetary_impact: Optional[float] = None
    capa_sla_breaches: str = ""
    capa_iap_action_applied: Optional[str] = None
    capa_penalty_type: Optional[str] = None
    capa_penalty_amount_inr: Optional[int] = None
    capa_penalty_points_applied: Optional[int] = None
    capa_evidence_excerpt: Optional[str] = None
    capa_auto_export: bool = False
    capa_corrective_action_captured_at: Optional[datetime] = None

    # Manual entry (S3 paste etc.)
    manual_TelephonyProvider_s3_url: Optional[str] = None
    manual_request_id_entered_at: Optional[datetime] = None
    manual_customer_id_entered_at: Optional[datetime] = None
    manual_specialist_id_entered_at: Optional[datetime] = None

    # Clarity verdict (Flow B vs Flow C)
    clarity_verdict: Optional[str] = None
    clarity_decided_at: Optional[datetime] = None
    clarity_decided_by: Optional[str] = None

    # Structured customer-promise items (Flow A)
    customer_promise_items: Optional[Any] = None

    # LLM cost telemetry
    llm_cost_usd_total: Optional[float] = None
    llm_model: Optional[str] = None
    llm_provider: Optional[str] = None

    # Capture-issue flag (workflow Stage 4)
    capture_issue_flag: bool = False
    capture_issue_reasons: list[str] = Field(default_factory=list)

    # Send-undo timer
    email_send_undo_until: Optional[datetime] = None

    # Lifecycle terminals
    resolved_at: Optional[datetime] = None
    closed_at: Optional[datetime] = None
    email_sent_at: Optional[datetime] = None

    # Source-supplied helper context
    city: Optional[str] = None
    channel: Optional[str] = None
    complaint_source_label: Optional[str] = None

    # Sheet write-back terminal
    sheet_appended_at: Optional[datetime] = None
    sheet_appended_row: Optional[int] = None

    # Sticky-edit invariant
    last_human_edit_at: Optional[datetime] = None

    # Audit
    last_action_at: Optional[datetime] = None
    inserted_at: datetime
    refreshed_at: datetime
    version: int = 1

    # Direct-link slug
    case_url_slug: Optional[str] = None


# --------------------------------------------------------------------------- #
# CaseAction — mirrors voc_complaints.case_action                              #
# --------------------------------------------------------------------------- #


class CaseAction(BaseModel):
    model_config = ConfigDict(extra="allow")

    action_id: int
    voc_case_id: int
    action_type: str
    action_at: datetime
    actor: str
    from_value: Optional[Any] = None
    to_value: Optional[Any] = None
    notes: Optional[str] = None
    external_event_id: Optional[str] = None
    external_source: Optional[str] = None
    actor_role: Optional[str] = None


# --------------------------------------------------------------------------- #
# Response wrappers                                                             #
# --------------------------------------------------------------------------- #


class CaseListResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    count: int
    limit: int
    offset: int
    cases: list[Case]


class RequestCasesResponse(BaseModel):
    """Wraps 0..N cases for one request_id (across all sources)."""

    model_config = ConfigDict(extra="allow")

    request_id: str
    count: int
    cases: list[Case]
