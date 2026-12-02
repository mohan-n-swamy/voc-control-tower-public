"""freshdesk_recent_api Pydantic response models.

Spec: docs/plans/freshdesk-recent-spec.md §6.

PII note (per spec §11 #4 + DESIGN-PRINCIPLES §P6):
- `fd_subject` is returned RAW. Subject text may occasionally contain
  customer-typed name / phone in chat-originated tickets — consumer
  surfaces (case-page LLM synthesis) run `pii_scrubber.scrub()` before
  display. Stored raw for audit trail.
- No customer PII columns (mobile / address / etc.) on these models.
  The `customer_id` is an integer PK reference into customer_360.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class FreshdeskInteraction(BaseModel):
    """One Freshdesk ticket snapshot, as fetched by W3.

    Mirrors columns in `freshdesk_recent.interaction` (mig 067).
    """

    ticket_id: int
    triggered_by_queue_id: Optional[int] = None

    # FD metadata
    fd_group_name: Optional[str] = None
    fd_status: Optional[str] = None
    fd_priority: Optional[str] = None
    fd_source: Optional[str] = None
    fd_subject: Optional[str] = None
    fd_type: Optional[str] = None
    fd_intent: Optional[str] = None

    # FD lifecycle timestamps
    fd_created_at: datetime
    fd_updated_at: datetime
    fd_first_response_at: Optional[datetime] = None
    fd_resolved_at: Optional[datetime] = None
    fd_closed_at: Optional[datetime] = None

    # voc-ct audit
    fetched_at: datetime
    snapshot_at: datetime


class RecentTicketsResponse(BaseModel):
    """GET /v1/customer/{customer_id}/recent-tickets response."""

    customer_id: int
    window_days: int = 10
    count: int
    fetched_at: Optional[datetime] = Field(
        default=None,
        description="Most-recent `fetched_at` across the returned rows; null if no rows.",
    )
    tickets: list[FreshdeskInteraction]


class StatsBucket(BaseModel):
    """One bucket in the stats aggregate (e.g. by group or status)."""

    key: str
    count: int


class RecentTicketsStatsResponse(BaseModel):
    """GET /v1/customer/{customer_id}/recent-tickets/_stats response."""

    customer_id: int
    window_days: int = 10
    total: int
    open_count: int
    by_group: list[StatsBucket]
    by_source: list[StatsBucket]
    by_status: list[StatsBucket]
    last_fetched_at: Optional[datetime] = None


class FetchLogRow(BaseModel):
    """One row from `freshdesk_recent.fetch_log` — debug surface."""

    log_id: int
    customer_id: Optional[int] = None
    triggered_by_queue_id: Optional[int] = None
    mode: str
    pass1_count: int
    pass2_count: int
    pass2_rejected_count: int
    final_count: int
    skipped_reason: Optional[str] = None
    error_detail: Optional[str] = None
    took_ms: Optional[int] = None
    fetched_at: datetime


class FetchLogResponse(BaseModel):
    """GET /v1/customer/{customer_id}/fetch-log debug response."""

    customer_id: int
    count: int
    log_rows: list[FetchLogRow]
