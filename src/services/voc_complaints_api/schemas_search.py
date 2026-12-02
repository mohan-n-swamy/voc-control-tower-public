"""voc_complaints_api Phase 2 — Pydantic models for M25 search endpoints.

Covers 6 direct-lookup paths over voc_complaints.case + customer_360.customer_safe.
No FTS, no facets, no ranking — those land in v1.1+.

Spec: docs/plans/module-rebuild-canon-2026-05-13.md row 25 (M25 search).
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from src.services.voc_complaints_api.schemas import Case

# --------------------------------------------------------------------------- #
# Match-mode enum — surfaces which lookup path produced the result            #
# --------------------------------------------------------------------------- #

ALLOWED_SEARCH_MODES: tuple[str, ...] = (
    "case_id",
    "request_id",
    "mobile_last4",
    "mobile_full",
    "ticket_id",
    "social_post_id",
    "customer_name",
    "emp_code",
)


# --------------------------------------------------------------------------- #
# Customer match summary — used by mobile_last4 + customer_name lookups       #
# --------------------------------------------------------------------------- #


class CustomerMatch(BaseModel):
    """A safe-view customer row paired with its case count for the window."""

    model_config = ConfigDict(extra="allow")

    customer_id: int
    mobile_last4: Optional[str] = None
    customer_name: Optional[str] = None
    case_count: int = 0


# --------------------------------------------------------------------------- #
# Response wrappers                                                            #
# --------------------------------------------------------------------------- #


class SearchSingleResponse(BaseModel):
    """One-case responses — case_id / ticket_id / social_post_id."""

    model_config = ConfigDict(extra="allow")

    mode: str
    query: str
    case: Case


class SearchCasesResponse(BaseModel):
    """N-case responses — request_id / customer_name / mobile_last4."""

    model_config = ConfigDict(extra="allow")

    mode: str
    query: str
    window_days: Optional[int] = None
    count: int
    cases: list[Case] = Field(default_factory=list)


class SearchByMobileResponse(BaseModel):
    """mobile_last4 fans out to N customers, each with their N cases."""

    model_config = ConfigDict(extra="allow")

    mode: str = "mobile_last4"
    query: str
    window_days: int
    customers: list[CustomerMatch] = Field(default_factory=list)
    cases: list[Case] = Field(default_factory=list)


class SearchByNameResponse(BaseModel):
    """customer_name ILIKE returns N customers + their cases in the window."""

    model_config = ConfigDict(extra="allow")

    mode: str = "customer_name"
    query: str
    window_days: int
    limit: int
    customers: list[CustomerMatch] = Field(default_factory=list)
    cases: list[Case] = Field(default_factory=list)


class SpecialistMatch(BaseModel):
    """FieldSpecialist master-row summary used by emp_code lookup."""

    model_config = ConfigDict(extra="allow")

    specialist_id: int
    emp_id: Optional[str] = None
    name_canonical: Optional[str] = None
    status: Optional[str] = None
    hub_id: Optional[int] = None
    doj: Optional[str] = None


class SearchByEmpCodeResponse(BaseModel):
    """emp_id lookup → specialist master row + recent cases on that specialist_id."""

    model_config = ConfigDict(extra="allow")

    mode: str = "emp_code"
    query: str
    window_days: int
    specialist: Optional[SpecialistMatch] = None
    cases: list[Case] = Field(default_factory=list)
