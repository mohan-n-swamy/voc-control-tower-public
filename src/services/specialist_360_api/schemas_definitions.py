"""Wire types for V2-DEFS (spec 217, pack/V2-DEFS/lld.md §2).

Field names are entity 28's needs list verbatim (ENTITY-MODEL.md:762-770) and
are mirrored snake_case in frontend/src/api/definitions.ts. Do not rename
here or in the screen.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from pydantic import BaseModel, Field


class DefinitionEntry(BaseModel):
    metric_id: str
    display_name: str
    family: str
    display_order: int
    rule: str
    numerator: str
    denominator: str
    exclusions: str
    sql_literal: str
    source_tables: list[str]
    grains: list[str]
    dimensions: list[str]
    divergences: list[str]
    unit: str
    precision: int
    state_code: int
    issue_count_open: int


class DefinitionsResponse(BaseModel):
    entries: list[DefinitionEntry]
    sentence_slots: dict[str, Any]
    as_of: Optional[datetime] = None
    test_excluded: dict[str, int]


class ReconciliationRow(BaseModel):
    iso_week: str
    metric_id: str
    dimension: str
    app_value: Optional[int | float] = None
    sheet_value: Optional[int | float] = None
    golden_flow_value: Optional[int | float] = None
    live_vs_bucketed: str
    status: str
    open_issue_ids: list[int]


class GuardState(BaseModel):
    guard: str
    label: str
    state: str
    last_run_at: Optional[datetime] = None
    detail: Optional[str] = None


class RestatementEntry(BaseModel):
    restated_on: date
    rule_ref: str
    per_tab: dict[str, dict[str, Any]]


class OpenIssueRow(BaseModel):
    """One open issue (C4b list). Additive to lld §2 — the panel needs text and
    dates, and no lld §2 shape carried them (recon rows carry ids only)."""

    issue_id: int
    metric_id: str
    description: str
    opened_by: str
    opened_at: datetime
    guard_state: str = "not-computed"


class ReconciliationResponse(BaseModel):
    rows: list[ReconciliationRow]
    guards: list[GuardState]
    restatements: list[RestatementEntry]
    as_of: Optional[datetime] = None
    open_issues: list[OpenIssueRow] = Field(default_factory=list)
    # Honest reason when the by-week rows are not computable (lld §6); None when computed.
    blocked_on: list[str] = Field(default_factory=list)


class OpenIssueBody(BaseModel):
    description: str = Field(min_length=1, max_length=2000)


class OpenIssueResponse(BaseModel):
    issue_id: int
    metric_id: str
    opened_at: datetime
    opened_by: str


class CloseIssueResponse(BaseModel):
    issue_id: int
    closed_at: datetime
    closed_by: str
    guard_state: str
