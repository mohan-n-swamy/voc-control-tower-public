"""voc_complaints_api Phase 1b — Pydantic models for queue + stats endpoints.

Covers /v1/voc/kanban, /v1/voc/triage, /v1/voc/stats/by-source,
/v1/voc/stats/freshness, /v1/voc/stats/associate-load.

Per spec docs/plans/m16-voc-complaints-stage1.md §7 lines 481-488.

ConfigDict(extra='allow') so future column additions on case do not
break this read API immediately.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from src.services.voc_complaints_api.schemas import Case

# --------------------------------------------------------------------------- #
# Kanban — 6 standard lanes + optional 2 per-associate lanes                   #
# --------------------------------------------------------------------------- #


class KanbanColumn(BaseModel):
    """One kanban lane — count + first 20 case summaries."""

    model_config = ConfigDict(extra="allow")

    count: int
    cases: list[Case] = Field(default_factory=list)


class KanbanResponse(BaseModel):
    """6 base lanes; mine + available_to_claim populate when assigned_to is set."""

    model_config = ConfigDict(extra="allow")

    new: KanbanColumn
    triaged: KanbanColumn
    investigating: KanbanColumn
    resolved: KanbanColumn
    closed_today: KanbanColumn
    reopened: KanbanColumn
    mine: Optional[KanbanColumn] = None
    available_to_claim: Optional[KanbanColumn] = None


# --------------------------------------------------------------------------- #
# Triage — flat list wrapper                                                   #
# --------------------------------------------------------------------------- #


class TriageResponse(BaseModel):
    """Inbox queue — pipeline_status IN (new,triaged,investigating), desc by received_at."""

    model_config = ConfigDict(extra="allow")

    count: int
    limit: int
    cases: list[Case] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Stats — by-source                                                            #
# --------------------------------------------------------------------------- #


class SourceStatusCount(BaseModel):
    model_config = ConfigDict(extra="allow")

    source: str
    pipeline_status: str
    count: int


class StatsBySourceResponse(BaseModel):
    """Counts per (source, pipeline_status) over trailing 7d."""

    model_config = ConfigDict(extra="allow")

    window_days: int = 7
    rows: list[SourceStatusCount] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Stats — freshness                                                            #
# --------------------------------------------------------------------------- #


class FreshnessSource(BaseModel):
    model_config = ConfigDict(extra="allow")

    source: str
    last_received_at: Optional[datetime] = None
    last_run_at: Optional[datetime] = None
    last_run_status: Optional[str] = None
    last_run_rows_inserted: Optional[int] = None
    last_run_rows_updated: Optional[int] = None
    last_error: Optional[str] = None


class StatsFreshnessResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    sources: list[FreshnessSource] = Field(default_factory=list)
    sheet_write_queue_pending: int = 0
    capa_pending: int = 0


# --------------------------------------------------------------------------- #
# Stats — associate load                                                       #
# --------------------------------------------------------------------------- #


class AssociateLoadRow(BaseModel):
    model_config = ConfigDict(extra="allow")

    assigned_to: str
    open_count: int
    median_age_hours: Optional[float] = None


class StatsAssociateLoadResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    rows: list[AssociateLoadRow] = Field(default_factory=list)
