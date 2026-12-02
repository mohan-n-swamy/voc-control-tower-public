"""voc_complaints_api Phase 1b — Pydantic models for lookup endpoints.

Covers /v1/voc/stakeholders, /v1/voc/taxonomy, /v1/voc/taxonomy/flat.

Per spec docs/plans/m16-voc-complaints-stage1.md §7 lines 489-491
+ §2.3a stakeholder matrix.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

# --------------------------------------------------------------------------- #
# Stakeholder dropdown                                                          #
# --------------------------------------------------------------------------- #

ALLOWED_STAKEHOLDER_ROLES: tuple[str, ...] = (
    "capa_owner",
    "preventive_action_lead",
    "escalation_lead",
    "classification_reviewer",
    "vpp_email_cc",
    "rude_email_cc",
    "hygiene_email_cc",
    "deroster_email_cc",
    "training_email_cc",
    "city_logistics_manager",
    "city_head",
    "trainer",
    "hmo_manager",
    "escalation_review",
    "quality_lead",
)

ALLOWED_TAXONOMY_FLAT_LEVELS: tuple[str, ...] = (
    "subcategory",
    "stage",
    "category",
)


class StakeholderRow(BaseModel):
    """One stakeholder candidate returned by /v1/voc/stakeholders."""

    model_config = ConfigDict(extra="allow")

    owner_email: str
    owner_name: Optional[str] = None
    role: str
    voc_category: Optional[str] = None
    voc_subcategory: Optional[str] = None
    city: Optional[str] = None
    channel: Optional[str] = None
    priority: int = 100


class StakeholderResponse(BaseModel):
    """Top-5 ordered most-specific first."""

    model_config = ConfigDict(extra="allow")

    role: str
    count: int
    candidates: list[StakeholderRow] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Taxonomy — hierarchical                                                       #
# --------------------------------------------------------------------------- #


class TaxonomyFailurePoint(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    fatal: bool = False


class TaxonomyStage(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    failure_points: list[TaxonomyFailurePoint] = Field(default_factory=list)


class TaxonomyCategory(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    stages: list[TaxonomyStage] = Field(default_factory=list)


class TaxonomyResponse(BaseModel):
    """3-level voc_taxonomy.yaml as JSON tree."""

    model_config = ConfigDict(extra="allow")

    categories: list[TaxonomyCategory] = Field(default_factory=list)
    source_path: Optional[str] = None
    cached_at: Optional[str] = None
    expires_at: Optional[str] = None


# --------------------------------------------------------------------------- #
# Taxonomy — flat for autocomplete                                              #
# --------------------------------------------------------------------------- #


class TaxonomyFlatRow(BaseModel):
    model_config = ConfigDict(extra="allow")

    category: str
    stage: Optional[str] = None
    subcategory: Optional[str] = None
    fatal: bool = False


class TaxonomyFlatResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    level: str
    count: int
    rows: list[TaxonomyFlatRow] = Field(default_factory=list)
