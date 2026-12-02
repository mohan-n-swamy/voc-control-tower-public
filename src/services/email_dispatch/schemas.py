"""
Pydantic v2 schemas for email-dispatch — per LLD §3.3.

EmailDispatchRequest references ExtractionResult from src.shared.extraction_schema
(Agent-D's deliverable; import path is canonical per LLD §3.3).
"""

from pydantic import BaseModel, Field

from src.shared.extraction_schema import ExtractionResult  # noqa: F401 — used in request body

# --------------------------------------------------------------------------- #
# Request / response                                                            #
# --------------------------------------------------------------------------- #


class EmailDispatchRequest(BaseModel):
    """
    Body for POST /v1/dispatch and POST /v1/preview.
    Per LLD §3.3.

    extraction_payload carries the FULL frozen ExtractionResult schema (§7.3).
    specialist_payload carries name, hub, hub_manager_email, etc. for template rendering.
    """

    case_seed_id: str = Field(
        ...,
        description="feedback_uuid in Stage 1; case_id in Stage 3+",
    )
    rule_id: str = Field(
        ...,
        description="email_routing.yaml entry id, validated server-side against rules_engine",
    )
    extraction_payload: ExtractionResult
    specialist_payload: dict = Field(
        default_factory=dict,
        description="name, hub, hub_manager_email, city_code, etc. for template rendering",
    )
    dedupe_key: str = Field(..., max_length=200)
    dry_run: bool = True


class EmailDispatchResponse(BaseModel):
    """
    Response from POST /v1/dispatch.
    Per LLD §3.3.
    """

    log_id: int
    sent: bool
    dedupe_hit: bool = False
    gmail_message_id: str | None
    rendered_subject: str
    rendered_to: list[str]
    rendered_cc: list[str]
    error: str | None
    stage: int


# --------------------------------------------------------------------------- #
# Log entry (GET /v1/log/{log_id} and GET /v1/log list items)                  #
# --------------------------------------------------------------------------- #


class EmailLogEntry(BaseModel):
    """
    Mirrors email.log table columns per LLD §3.1.
    """

    log_id: int
    case_seed_id: str | None
    rule_id: str | None
    to_addrs: list[str]
    cc_addrs: list[str]
    bcc_addrs: list[str]
    subject: str
    body_html: str | None
    body_text: str | None
    dedupe_key: str
    sent: bool
    sent_at: str | None  # ISO datetime string (UTC)
    gmail_message_id: str | None
    error: str | None
    dry_run: bool
    stage_at_send: int
    capture_issue_flag: bool
    capture_issue_reasons: list[str]
    inserted_at: str  # ISO datetime string (UTC)


class EmailLogListResponse(BaseModel):
    """Cursor-paginated list per LLD §Conventions."""

    items: list[EmailLogEntry]
    next_cursor: str | None = None


# --------------------------------------------------------------------------- #
# Rules reload response                                                         #
# --------------------------------------------------------------------------- #


class RulesReloadResponse(BaseModel):
    """Response from POST /v1/rules/reload."""

    rules_loaded: int
    errors: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# DL audit response (GET /v1/dl/audit)                                         #
# --------------------------------------------------------------------------- #


class RecipientAuditEntry(BaseModel):
    addr: str
    last_sent: str | None  # ISO datetime string (UTC)
    count: int


class DLAuditResponse(BaseModel):
    """Per LLD §3.2 — shows all distinct recipient addresses seen in email.log."""

    recipients_seen: list[RecipientAuditEntry]


# --------------------------------------------------------------------------- #
# RFC-7807 Problem-JSON error model (per LLD §Conventions)                     #
# --------------------------------------------------------------------------- #


class ProblemDetail(BaseModel):
    type: str = "about:blank"
    title: str
    status: int
    detail: str
    instance: str | None = None
    fields: dict | None = None
