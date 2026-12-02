"""voc_complaints_api M23 — Pydantic models for incident_intelligence endpoints.

Three read endpoints under /v1/intel/*:
  GET /v1/intel/similar-cases/{voc_case_id}?limit=10
  GET /v1/intel/cluster/{cluster_id}
  GET /v1/intel/clusters/by-specialist/{specialist_id}

Spec: docs/plans/module-rebuild-canon-2026-05-13.md row 23.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class SimilarCase(BaseModel):
    voc_case_id: int
    similarity: float = Field(ge=-1.0, le=1.0, description="Cosine similarity (1.0 = identical).")
    voc_category: Optional[str] = None
    summary: Optional[str] = Field(
        default=None,
        description="Truncated to 240 chars for the dropdown surface.",
    )
    received_at: Optional[datetime] = None


class SimilarCasesResponse(BaseModel):
    voc_case_id: int = Field(description="Anchor case the K-NN query ran from.")
    model: Optional[str] = Field(
        default=None,
        description="Model that produced the anchor embedding (bge-m3 etc).",
    )
    items: list[SimilarCase] = Field(default_factory=list)
    has_embedding: bool = Field(
        default=False,
        description="False when the anchor case has no row in case_embedding yet.",
    )


class ClusterMember(BaseModel):
    voc_case_id: int
    similarity: Optional[float] = None
    voc_category: Optional[str] = None
    summary: Optional[str] = None
    received_at: Optional[datetime] = None


class ClusterDetail(BaseModel):
    cluster_id: int
    label: Optional[str] = None
    voc_category: Optional[str] = None
    member_count: int = 0
    first_seen_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    computed_at: Optional[datetime] = None
    members: list[ClusterMember] = Field(
        default_factory=list,
        description="Up to 20 highest-similarity members.",
    )


class ClusterSummary(BaseModel):
    cluster_id: int
    label: Optional[str] = None
    voc_category: Optional[str] = None
    member_count: int = 0
    specialist_member_count: int = Field(
        default=0,
        description="How many of this cluster's cases tie to the queried specialist_id.",
    )
    last_seen_at: Optional[datetime] = None


class ClustersBySpecialistResponse(BaseModel):
    specialist_id: int
    top_clusters: list[ClusterSummary] = Field(
        default_factory=list,
        description="Top-3 clusters by specialist_member_count DESC, last_seen_at DESC.",
    )
    cases_with_embeddings: int = Field(
        default=0,
        description="Total specialist cases that already have embeddings in case_embedding.",
    )
