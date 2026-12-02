"""voc_complaints_api — Pydantic schemas for M20 stakeholder_routing endpoints.

Models 4 read/write surfaces:
  - RoutingRuleCreate / RoutingRuleRow / RoutingRuleListResponse
  - NotificationLogRow / NotificationLogListResponse
  - UnmatchedEventRow  / UnmatchedEventListResponse

Per spec docs/plans/m20-stakeholder-routing-stage1.md (post-iter-2 lock).

Iter-2 v1 omissions (vs original spec):
  - NO confirmation_token / confirmed_at / confirmed_by on NotificationLogRow.
  - NO RoutingConfirmRequest / RoutingConfirmResponse — endpoint dropped.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, conint

# --------------------------------------------------------------------------- #
# Enums                                                                         #
# --------------------------------------------------------------------------- #

# Mirror CHECK constraint in mig 088 routing_rule.event_type.
ALLOWED_ROUTING_EVENT_TYPES: tuple[str, ...] = (
    "case_resolved",
    "case_closed",
    "capa_handoff_started",
    "capa_completed",
    "escalated_to_supervisor",
    "penalty_imposed",
    "pip_issued",
    "bip_issued",
    "specialist_terminated",
    "training_assigned",
    "status_changed",
    "manual",
)

# Status values on notification_log.status (mirror mig 088 CHECK).
ALLOWED_NOTIFICATION_STATUSES: tuple[str, ...] = (
    "pending",
    "dispatched",
    "failed",
    "expired",
)

# Reason values on unmatched_event.reason (mirror mig 088 CHECK).
ALLOWED_UNMATCHED_REASONS: tuple[str, ...] = (
    "no_rule_match",
    "all_rules_inactive",
    "empty_recipient_list",
)


# --------------------------------------------------------------------------- #
# routing_rule                                                                  #
# --------------------------------------------------------------------------- #


class RoutingRuleCreate(BaseModel):
    """POST /v1/routing/rules body."""

    model_config = ConfigDict(extra="forbid")

    event_type: str = Field(..., description="One of ALLOWED_ROUTING_EVENT_TYPES")
    voc_category: Optional[str] = Field(None, max_length=128)
    voc_subcategory: Optional[str] = Field(None, max_length=256)
    city: Optional[str] = Field(None, max_length=64)
    channel: Optional[str] = Field(None, max_length=32)
    recipient_emails: list[str] = Field(..., min_length=1, max_length=10)
    cc_emails: Optional[list[str]] = Field(None, max_length=10)
    priority: conint(ge=0, le=1000) = 100  # type: ignore[valid-type]
    active: bool = True
    notes: Optional[str] = Field(None, max_length=2000)


class RoutingRuleRow(BaseModel):
    """One row from stakeholder_routing.routing_rule."""

    model_config = ConfigDict(extra="allow")

    rule_id: int
    event_type: str
    voc_category: Optional[str] = None
    voc_subcategory: Optional[str] = None
    city: Optional[str] = None
    channel: Optional[str] = None
    recipient_emails: list[str] = Field(default_factory=list)
    cc_emails: Optional[list[str]] = None
    priority: int = 100
    active: bool = True
    created_by: str
    inserted_at: datetime
    notes: Optional[str] = None


class RoutingRuleListResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    count: int
    rules: list[RoutingRuleRow] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# notification_log                                                              #
# --------------------------------------------------------------------------- #


class NotificationLogRow(BaseModel):
    """One row from stakeholder_routing.notification_log.

    v1 omits confirmation_token / confirmed_at / confirmed_by (deferred to v1.1
    per iter-2 delta #1).
    """

    model_config = ConfigDict(extra="allow")

    notif_id: int
    voc_case_id: int
    event_type: str
    event_source_action_id: int
    rule_id: Optional[int] = None
    recipient_emails: list[str] = Field(default_factory=list)
    dispatched_at: datetime
    status: str
    last_error: Optional[str] = None
    inserted_at: datetime


class NotificationLogListResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    count: int
    notifications: list[NotificationLogRow] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# unmatched_event                                                               #
# --------------------------------------------------------------------------- #


class UnmatchedEventRow(BaseModel):
    """One row from stakeholder_routing.unmatched_event."""

    model_config = ConfigDict(extra="allow")

    unmatched_id: int
    voc_case_id: int
    event_type: str
    event_source_action_id: int
    dimensional_tuple: dict
    attempted_at: datetime
    reason: str


class UnmatchedEventListResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    count: int
    unmatched: list[UnmatchedEventRow] = Field(default_factory=list)


__all__ = [
    "ALLOWED_ROUTING_EVENT_TYPES",
    "ALLOWED_NOTIFICATION_STATUSES",
    "ALLOWED_UNMATCHED_REASONS",
    "RoutingRuleCreate",
    "RoutingRuleRow",
    "RoutingRuleListResponse",
    "NotificationLogRow",
    "NotificationLogListResponse",
    "UnmatchedEventRow",
    "UnmatchedEventListResponse",
]
