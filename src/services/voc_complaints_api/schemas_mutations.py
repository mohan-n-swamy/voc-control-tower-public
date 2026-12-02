"""M16 Phase 1b — mutation-endpoint Pydantic request models.

Kept separate from `schemas.py` (read-side) so the read API surface stays
stable as the mutation surface evolves.

Spec: docs/plans/m16-voc-complaints-stage1.md §7 + §7.1a + §7.2.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

# --------------------------------------------------------------------------- #
# Customer-sentiment enum mirrors mig 076 CHECK constraint on                  #
# voc_complaints.case.customer_sentiment_post_call.                            #
# --------------------------------------------------------------------------- #

ALLOWED_CUSTOMER_SENTIMENTS: tuple[str, ...] = (
    "positive",
    "neutral",
    "mixed",
    "negative",
    "distressed",
    "no_response",
    "wrong_person",
)


# --------------------------------------------------------------------------- #
# /assign · /unassign                                                            #
# --------------------------------------------------------------------------- #


class AssignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor_email: str = Field(..., min_length=3, max_length=256)


class UnassignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- #
# POST /case/{id}/transition — generic state-machine-guarded status change    #
# --------------------------------------------------------------------------- #


class TransitionRequest(BaseModel):
    """Drive any state_machine-allowed pipeline_status transition.

    Used by S1 drag-to-lane (kanban) and any other surface that needs to
    move a case between lanes outside the dedicated /resolve, /close,
    /reopen flows. Routes through state_machine.assert_transition_allowed
    so spec §0.1 transition rules are enforced uniformly.
    """

    model_config = ConfigDict(extra="forbid")

    target_status: str = Field(
        ...,
        description=(
            "Target pipeline_status. Must be in the allowed set "
            "(new / triaged / investigating / resolved / closed / "
            "reopened / duplicate) AND legal from the current status "
            "per state_machine._TRANSITIONS."
        ),
    )
    actor_email: str = Field(..., min_length=3, max_length=256)
    note: Optional[str] = Field(default=None, max_length=2000)


# --------------------------------------------------------------------------- #
# PATCH /case/{id}                                                              #
# --------------------------------------------------------------------------- #


class CasePatchRequest(BaseModel):
    """Generic partial PATCH — server-side allowlist enforced in route."""

    # `extra=allow` so unknown columns reach the allowlist check (which 422s);
    # rejecting at Pydantic-level would 422 with a less informative message.
    model_config = ConfigDict(extra="allow")


# --------------------------------------------------------------------------- #
# /call-attempt · /call-complete                                                #
# --------------------------------------------------------------------------- #


class CallAttemptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notes: Optional[str] = Field(default=None, max_length=4000)


class CallCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_sentiment_post_call: str = Field(...)
    customer_promised: Optional[str] = Field(default=None, max_length=4000)
    notes: Optional[str] = Field(default=None, max_length=4000)


class ClickToCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(..., min_length=1, max_length=256)


# --------------------------------------------------------------------------- #
# /resolve · /close                                                             #
# --------------------------------------------------------------------------- #


class ResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    corrective_action: str = Field(..., min_length=1, max_length=8000)
    preventive_action: Optional[str] = Field(default=None, max_length=8000)
    immediate_corrective_action: Optional[str] = Field(default=None, max_length=8000)
    summary: Optional[str] = Field(default=None, max_length=8000)


class CloseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skip_rca_reason: Optional[str] = Field(default=None, max_length=4000)


class RcaCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    disposition: Literal["rca_sufficient", "needs_detailed_capa"]


# --------------------------------------------------------------------------- #
# /launch-capa                                                                  #
# --------------------------------------------------------------------------- #


class LaunchCapaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_email: str = Field(..., min_length=3, max_length=256)
    payload: Optional[dict[str, Any]] = None


# --------------------------------------------------------------------------- #
# /finalize-verdict — pilot MVP CAPA handoff (2026-05-16)                       #
# --------------------------------------------------------------------------- #
# Decision: M22 (full auto-CAPA module) deferred 3-4 weeks; the pilot ships a   #
# minimal row-append to a "Pending CAPA" Google Sheet tab. The case-page        #
# verdict-finalize button POSTs to this endpoint, which:                        #
#   1. UPDATEs voc_complaints.case (clarity_verdict, capa_summary,              #
#      capa_handoff_at, capa_handoff_id, last_human_edit_at).                   #
#   2. Enqueues a row to voc_complaints.sheet_write_queue with                  #
#      target_tab='pending_capa' (idempotent via partial-unique index           #
#      UNIQUE(voc_case_id, target_tab) WHERE appended_at IS NULL).              #
#   3. Emits 'capa_handoff_started' audit row.                                  #
#                                                                               #
# Source: memory/project_m22_pilot_handoff_row.md                               #
# --------------------------------------------------------------------------- #

ALLOWED_CLARITY_VALUES: tuple[str, ...] = ("clear", "unclear")
ALLOWED_PENALTY_TYPES: tuple[str, ...] = (
    "Integrity",
    "Attitude",
    "Fatal",
    "Non-Fatal",
)


class FinalizeVerdictRequest(BaseModel):
    """Investigator verdict finalize request — pilot MVP CAPA handoff.

    All fields except clarity + verdict_summary are optional; the case-page
    workflow may populate penalty info incrementally. Empty penalty_type
    means "investigator hasn't classified the CoC violation yet".
    """

    model_config = ConfigDict(extra="forbid")

    clarity: str = Field(
        ...,
        description="clear | unclear (per project_post_case_three_flows)",
    )
    verdict_summary: str = Field(
        ...,
        min_length=1,
        max_length=4000,
        description="Investigator-locked 1-2 line summary of the verdict",
    )
    penalty_type: Optional[str] = Field(
        default=None,
        max_length=64,
        description="Integrity | Attitude | Fatal | Non-Fatal (CoC tier)",
    )
    penalty_amount_inr: Optional[int] = Field(
        default=None,
        ge=0,
        le=1_000_000,
        description="Penalty amount in INR (whole rupees)",
    )
    penalty_points: Optional[int] = Field(
        default=None,
        ge=0,
        le=1000,
        description="Penalty points (cumulative threshold tracking)",
    )
    evidence_excerpt: Optional[str] = Field(
        default=None,
        max_length=4000,
        description="1-3 representative quotes from the transcript",
    )


# --------------------------------------------------------------------------- #
# /llm-rerun                                                                    #
# --------------------------------------------------------------------------- #


class LlmRerunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Optional[str] = Field(default=None, max_length=2000)


# --------------------------------------------------------------------------- #
# /attach-TelephonyProvider                                                              #
# --------------------------------------------------------------------------- #


class AttachTelephonyProviderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    s3_url: str = Field(..., min_length=8, max_length=2000)


# --------------------------------------------------------------------------- #
# /link-request-id · /link-customer · /link-specialist                              #
# --------------------------------------------------------------------------- #


class LinkRequestIdRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(..., min_length=1, max_length=64)


class LinkCustomerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: int = Field(..., ge=1)


class LinkSpecialistRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    specialist_id: int = Field(..., ge=1)


__all__ = [
    "ALLOWED_CUSTOMER_SENTIMENTS",
    "ALLOWED_CLARITY_VALUES",
    "ALLOWED_PENALTY_TYPES",
    "AssignRequest",
    "UnassignRequest",
    "CasePatchRequest",
    "CallAttemptRequest",
    "CallCompleteRequest",
    "ResolveRequest",
    "CloseRequest",
    "LaunchCapaRequest",
    "FinalizeVerdictRequest",
    "LlmRerunRequest",
    "AttachTelephonyProviderRequest",
    "LinkRequestIdRequest",
    "LinkCustomerRequest",
    "LinkSpecialistRequest",
]
