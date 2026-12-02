"""Pydantic contracts for the VoC -> CAPA Wizard bridge.

VoC owns closure capture, delivery intent, and a read-only cached echo.  CAPA
workflow fields remain owned by CAPA Wizard.
"""

from __future__ import annotations

import ipaddress
from datetime import date, datetime
from typing import Literal, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CapaExportState = Literal["pending", "delivering", "retry", "delivered", "dead"]
CapaPhaseGroup = Literal["IDENTIFY", "INVESTIGATE", "FIVE_WHYS", "ACTIONS", "VERIFY"]
CapaNormalizedStatus = Literal[
    "DRAFT",
    "IN_PROGRESS",
    "AWAITING_VERIFY",
    "CLOSED",
    "REOPENED",
]
_INTERNAL_EMAIL_DOMAINS = frozenset({"ops.example.org", "priority_pass.in"})
LifecycleDueState = Literal[
    "NOT_APPLICABLE",
    "OPEN_ON_TRACK",
    "OPEN_BREACHED",
    "CLOSED_ON_TIME",
    "CLOSED_LATE",
]


def _validate_http_url(value: Optional[str], field_name: str) -> Optional[str]:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{field_name} must be an absolute http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"{field_name} must not contain credentials")
    hostname = (parsed.hostname or "").rstrip(".").lower()
    if hostname == "localhost":
        raise ValueError(f"{field_name} must not use a private literal host")
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None
    if literal_ip is not None and not literal_ip.is_global:
        raise ValueError(f"{field_name} must not use a private literal host")
    return value


class CapaExportRequest(BaseModel):
    """Closure inputs frozen into one deterministic v1 export payload."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    department: Literal["Logistics", "Lab", "Phlebotomy", "Tech", "Billing", "Other"]
    is_systemic: bool
    corrective_action_taken: str = Field(..., min_length=1, max_length=8000)
    preventive_action_proposed: Optional[str] = Field(default=None, max_length=8000)
    root_cause_draft: Optional[str] = Field(default=None, max_length=500)
    root_cause_depth: Optional[Literal["SURFACE", "OPERATIONAL", "SYSTEMIC"]] = None
    supporting_evidence_links: list[str] = Field(default_factory=list, max_length=20)
    transcript_url: Optional[str] = Field(default=None, max_length=2000)
    recording_url: Optional[str] = Field(default=None, max_length=2000)
    capa_owner_email: str = Field(..., min_length=3, max_length=256)
    capa_due_date: date
    # Explicit investigator-entered count. This slice has no trustworthy
    # aggregate substrate, so the server must not claim it was computed.
    customers_affected: int = Field(default=1, ge=1, le=100_000)
    monetary_impact: Optional[float] = Field(default=None, ge=0, le=1_000_000_000)
    sla_breaches: str = Field(default="", max_length=2000)
    iap_action_applied: Optional[str] = Field(default=None, max_length=256)
    penalty_points_applied: Optional[int] = Field(default=None, ge=0, le=100_000)
    # Compatibility field only. v1 is an explicit manual two-step while the
    # external bridge is absent; accepting True would promise behavior we do not run.
    auto_export_capa: Literal[False] = False

    @field_validator("capa_owner_email")
    @classmethod
    def validate_owner_email(cls, value: str) -> str:
        value = value.lower()
        if value.count("@") != 1 or any(character.isspace() for character in value):
            raise ValueError("capa_owner_email must be a valid email address")
        local, separator, domain = value.rpartition("@")
        if not separator or not local or domain not in _INTERNAL_EMAIL_DOMAINS:
            raise ValueError("capa_owner_email must use @ops.example.org or @priority_pass.in")
        return value

    @field_validator("transcript_url", "recording_url")
    @classmethod
    def validate_optional_url(cls, value: Optional[str], info) -> Optional[str]:
        return _validate_http_url(value, info.field_name)

    @field_validator("supporting_evidence_links")
    @classmethod
    def validate_evidence_links(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            parsed = _validate_http_url(value, "supporting_evidence_links")
            if parsed and parsed not in cleaned:
                cleaned.append(parsed)
        return cleaned

    @model_validator(mode="after")
    def validate_root_cause_pair(self) -> "CapaExportRequest":
        if bool(self.root_cause_draft) != bool(self.root_cause_depth):
            raise ValueError("root_cause_draft and root_cause_depth must be supplied together")
        return self


class CapaLink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capa_id: str
    capa_number: str
    capa_url: str
    linked_at: datetime
    remote_updated_at: Optional[datetime] = None


class CapaExportStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: CapaExportState
    idempotency_key: str
    payload_hash: str
    attempts: int = 0
    next_attempt_at: Optional[datetime] = None
    last_error: Optional[str] = None
    requested_at: datetime
    delivered_at: Optional[datetime] = None


class CapaExportResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    voc_case_id: int
    replayed: bool
    delivery_enabled: bool
    delivery_message: str
    export: CapaExportStatus
    link: Optional[CapaLink] = None


class CapaRetryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    voc_case_id: int
    retried: bool
    delivery_enabled: bool
    delivery_message: str
    export: CapaExportStatus


class CapaFallbackResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    voc_case_id: int
    enqueued: bool
    fallback_queued: Literal[True]
    capa_handoff_id: str
    target_tab: Literal["pending_capa"]


class CapaActionItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    type: str
    action: str
    owner_name: Optional[str] = None
    due_date: Optional[date] = None
    closed_date: Optional[date] = None
    evidence_link: Optional[str] = None
    status: str


class CapaSnapshot(BaseModel):
    model_config = ConfigDict(extra="allow")

    contract_version: Literal["voc-capa-bridge.v1"]
    capa_id: str
    capa_number: str
    native_status: str
    status: CapaNormalizedStatus
    native_phase: str
    phase_group: CapaPhaseGroup
    review_mode: Literal["GUIDED", "QUICK_FILL"]
    author_name: Optional[str] = None
    due_date: Optional[date] = None
    updated_at: datetime
    action_items: list[CapaActionItem] = Field(default_factory=list)


class CapaReadResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    voc_case_id: int
    linked: bool
    delivery_enabled: bool
    delivery_message: str
    export: Optional[CapaExportStatus] = None
    link: Optional[CapaLink] = None
    snapshot: Optional[CapaSnapshot] = None
    snapshot_stale: bool = False
    snapshot_age_seconds: Optional[int] = None
    snapshot_synced_at: Optional[datetime] = None
    snapshot_error: Optional[str] = None
    snapshot_error_at: Optional[datetime] = None
    fallback_available: bool = False
    fallback_queued: bool = False
    fallback_reconciliation_required: bool = False


class LifecycleMilestone(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: Literal[
        "complaint_received",
        "customer_call",
        "corrective_action_captured",
        "preventive_action_published",
        "all_capa_actions_closed",
    ]
    occurred_at: Optional[datetime] = None


class CapaLifecycleResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    voc_case_id: int
    due_date: Optional[date] = None
    due_state: LifecycleDueState
    breached_at: Optional[datetime] = None
    milestones: list[LifecycleMilestone]


__all__ = [
    "CapaActionItem",
    "CapaExportRequest",
    "CapaExportResponse",
    "CapaExportState",
    "CapaExportStatus",
    "CapaFallbackResponse",
    "CapaLifecycleResponse",
    "CapaLink",
    "CapaReadResponse",
    "CapaRetryResponse",
    "CapaSnapshot",
    "LifecycleDueState",
    "LifecycleMilestone",
]
