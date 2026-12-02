"""
Pydantic v2 schemas for freshdesk-webhook — per LLD §1.3.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class FreshdeskWebhookEvent(BaseModel):
    """
    Outer envelope of a Freshdesk webhook payload (subset).
    extra='allow' tolerates Freshdesk schema drift without rejecting payloads.
    Per LLD §1.3.
    """

    model_config = ConfigDict(extra="allow")

    freshdesk_webhook: dict  # the actual ticket dict — preserved verbatim
    event_type: Literal["ticket_created", "ticket_updated", "note_added"]
    triggered_at: datetime


class WebhookAck(BaseModel):
    """
    Response envelope for POST /v1/webhooks/freshdesk.
    Per LLD §1.3 + §1.2 contract: {event_id, accepted: true}.
    """

    event_id: int
    accepted: bool = True
    received_at: datetime


class WebhookEventDetail(BaseModel):
    """
    Full envelope returned by GET /v1/webhooks/{event_id}.
    Matches webhook.event table columns per LLD §1.1.
    """

    event_id: int
    source: str
    event_type: str
    external_id: str
    received_at: datetime
    payload: dict
    signature: str | None
    processing_status: str
    processed_at: datetime | None
    error: str | None


# RFC-7807 Problem-JSON error model (per LLD §Conventions)
class ProblemDetail(BaseModel):
    type: str = "about:blank"
    title: str
    status: int
    detail: str
    instance: str | None = None
    fields: dict | None = None
