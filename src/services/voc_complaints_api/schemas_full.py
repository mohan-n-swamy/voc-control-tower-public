"""M16 Phase 1b — Pydantic models for /full + /tat + /linkages + /actions.

All panels under /full are Optional — set to None on graceful-degradation
(timeout, missing grant, source-table absent). The outer payload shape is
fixed per spec §7.1; the inner panel values may be null.

Spec: docs/plans/m16-voc-complaints-stage1.md §7.1 + §7.1a.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from src.services.voc_complaints_api.schemas import Case, CaseAction
from src.services.voc_complaints_api.schemas_capa import CapaReadResponse

# --------------------------------------------------------------------------- #
# Per-stage TAT (spec §2.2a — case_tat_v)                                       #
# --------------------------------------------------------------------------- #


class CaseTAT(BaseModel):
    model_config = ConfigDict(extra="allow")

    voc_case_id: int
    source: Optional[str] = None
    received_at: Optional[datetime] = None
    assigned_at: Optional[datetime] = None
    pre_call_enrichment_at: Optional[datetime] = None
    call_attempted_at: Optional[datetime] = None
    call_completed_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    closed_at: Optional[datetime] = None
    capa_handoff_at: Optional[datetime] = None
    capa_completed_at: Optional[datetime] = None
    tat_new_to_assigned_h: Optional[float] = None
    tat_assigned_to_prep_h: Optional[float] = None
    tat_prep_to_call_h: Optional[float] = None
    tat_call_duration_h: Optional[float] = None
    tat_call_to_resolved_h: Optional[float] = None
    tat_resolved_to_closed_h: Optional[float] = None
    tat_capa_handoff_to_complete_h: Optional[float] = None
    tat_total_lifecycle_h: Optional[float] = None


# --------------------------------------------------------------------------- #
# Enrichment panels                                                             #
# --------------------------------------------------------------------------- #


class Specialist360Panel(BaseModel):
    model_config = ConfigDict(extra="allow")

    identity: Optional[dict[str, Any]] = None
    current_hub_id: Optional[int] = None
    recent_nps: list[dict[str, Any]] = Field(default_factory=list)
    recent_violations: list[dict[str, Any]] = Field(default_factory=list)
    training_history: list[dict[str, Any]] = Field(default_factory=list)


class Customer360Panel(BaseModel):
    model_config = ConfigDict(extra="allow")

    customer: Optional[dict[str, Any]] = None
    order_patient: Optional[dict[str, Any]] = None
    recent_orders: list[dict[str, Any]] = Field(default_factory=list)


class NPSHistoryResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    feedback_uuid: Optional[str] = None
    request_id: Optional[str] = None
    nps: Optional[int] = None
    completed_at: Optional[datetime] = None
    comment: Optional[str] = None
    is_painful: Optional[bool] = None
    is_grooming_fail: Optional[bool] = None


class CustomerNPSHistory(BaseModel):
    model_config = ConfigDict(extra="allow")

    count: int = 0
    window_days: int = 365
    mean_nps: Optional[float] = None
    latest_nps: Optional[int] = None
    latest_nps_at: Optional[datetime] = None
    latest_comment: Optional[str] = None
    trend: Optional[str] = None
    responses: list[NPSHistoryResponse] = Field(default_factory=list)


class CustomerDisposition(BaseModel):
    model_config = ConfigDict(extra="allow")

    label: Optional[str] = None
    loyalty_score: Optional[float] = None
    first_order_at: Optional[datetime] = None
    lifetime_orders: Optional[int] = None
    frequent_complainer_flag: bool = False
    social_negative_count_90d: int = 0
    rationale: Optional[str] = None


class RequestJourneyPanel(BaseModel):
    model_config = ConfigDict(extra="allow")

    events: list[dict[str, Any]] = Field(default_factory=list)


class TelephonyProviderPanel(BaseModel):
    model_config = ConfigDict(extra="allow")

    call_summary: Optional[dict[str, Any]] = None
    transcript: Optional[dict[str, Any]] = None
    recording_url: Optional[str] = None


class FreshdeskCustomerSummary(BaseModel):
    model_config = ConfigDict(extra="allow")

    ticket_count_10d: int = 0
    chat_count_10d: int = 0
    latest_ticket_at: Optional[datetime] = None
    latest_status: Optional[str] = None
    open_count: int = 0
    closed_count: int = 0
    top_categories: list[dict[str, Any]] = Field(default_factory=list)
    recurring_issue_flag: bool = False
    synthesis_text: Optional[str] = None


# --------------------------------------------------------------------------- #
# Linkages (spec §7.1)                                                          #
# --------------------------------------------------------------------------- #


class LinkagesPanel(BaseModel):
    model_config = ConfigDict(extra="allow")

    capa_handoff_id: Optional[str] = None
    capa_handoff_at: Optional[datetime] = None
    capa_completed_at: Optional[datetime] = None
    capa_summary: Optional[str] = None
    capa_outcome_url: Optional[str] = None
    capa_bridge: Optional[CapaReadResponse] = None
    sheet_appended_at: Optional[datetime] = None
    sheet_appended_row: Optional[int] = None
    email_sent_at: Optional[datetime] = None
    related_cases_same_request_id: list[dict[str, Any]] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# /full top-level                                                               #
# --------------------------------------------------------------------------- #


class CaseFullResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    case: Case
    tat: Optional[CaseTAT] = None
    specialist_360: Optional[Specialist360Panel] = None
    customer_360: Optional[Customer360Panel] = None
    customer_nps_history: Optional[CustomerNPSHistory] = None
    customer_disposition: Optional[CustomerDisposition] = None
    request_journey: Optional[RequestJourneyPanel] = None
    TelephonyProvider: Optional[TelephonyProviderPanel] = None
    social_posts: list[dict[str, Any]] = Field(default_factory=list)
    freshdesk_recent: list[dict[str, Any]] = Field(default_factory=list)
    freshdesk_customer_summary: Optional[FreshdeskCustomerSummary] = None
    linkages: Optional[LinkagesPanel] = None
    actions: list[CaseAction] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# /actions paginated wrapper                                                    #
# --------------------------------------------------------------------------- #


class CaseActionsResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    voc_case_id: int
    count: int
    limit: int
    offset: int
    actions: list[CaseAction]


__all__ = [
    "CaseTAT",
    "Specialist360Panel",
    "Customer360Panel",
    "CustomerNPSHistory",
    "NPSHistoryResponse",
    "CustomerDisposition",
    "RequestJourneyPanel",
    "TelephonyProviderPanel",
    "FreshdeskCustomerSummary",
    "LinkagesPanel",
    "CaseFullResponse",
    "CaseActionsResponse",
]
