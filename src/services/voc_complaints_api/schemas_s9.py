"""S9 fresh-SQL endpoints — Pydantic response schemas.

12 endpoints split across routes_wbr.py / routes_mbr.py / routes_dpmo.py /
routes_tat.py. Wires into voc-complaints-api main app (port :8019).

Spec: docs/plans/s9-fresh-sql-endpoints-spec.md.
Stress-test: .stress-test-temp/2026-05-15-s9-endpoints/iteration-1.md.

DPMO denominator gracefully degrades: when orders_count rollup empty,
`ratio` fields ship as None (JSON `null`) rather than 0/0 NaN or 500.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

# --------------------------------------------------------------------------- #
# Module-wide constants (mirrored in route bodies as helpers)                  #
# --------------------------------------------------------------------------- #

# voc-dashboard EXCLUDE set — LOCKED 2026-05-15 (Mohan).
# Lift unchanged across every DPMO/defect numerator query. Two case-mixed
# variants ("negative rating"+"Negative Rating", "RNR"+"rnr") preserve
# voc-dashboard's existing duplication so we match its row counts byte-for-byte.
DPMO_EXCLUDE: tuple[str, ...] = (
    "Not A Complaint",
    "Testing Ticket",
    "Suggestion",
    "Negative Rating",
    "negative rating",
    "RNR",
    "rnr",
)

# DPMO denominator multiplier per voc-dashboard parity.
DPMO_OPPORTUNITIES: int = 86


# --------------------------------------------------------------------------- #
# Common envelope pieces                                                        #
# --------------------------------------------------------------------------- #


class WeekWindow(BaseModel):
    """Resolved IST week bounds + offset echo for cache-key / client display."""

    model_config = ConfigDict(extra="forbid")

    since_ist: date
    until_ist: date
    week_offset: Optional[int] = None
    weeks: Optional[int] = None


class MonthWindow(BaseModel):
    """Resolved IST month bounds + offset echo."""

    model_config = ConfigDict(extra="forbid")

    since_ist: date
    until_ist: date
    month_offset: Optional[int] = None
    months: Optional[int] = None


# --------------------------------------------------------------------------- #
# WBR endpoints (routes_wbr.py)                                                 #
# --------------------------------------------------------------------------- #


class TopCatRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    voc_category: str
    complaint_count: int


class TopCatsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: list[TopCatRow] = Field(default_factory=list)
    window: WeekWindow
    count: int


class TopSubRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    voc_subcategory: str
    complaint_count: int


class TopSubsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: list[TopSubRow] = Field(default_factory=list)
    window: WeekWindow
    count: int


class DefectWeekRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    week_start_ist: date
    defects: int


class DefectsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: list[DefectWeekRow] = Field(default_factory=list)
    window: WeekWindow
    count: int


# --------------------------------------------------------------------------- #
# MBR endpoints (routes_mbr.py)                                                 #
# --------------------------------------------------------------------------- #


class MbrDashboardResponse(BaseModel):
    """L2 §B.4 fan-out. Sub-queries that fail degrade to null / empty dicts."""

    model_config = ConfigDict(extra="forbid")

    filter: dict[str, Any]
    record_count: int
    by_category: Optional[dict[str, int]] = None
    by_subcategory: Optional[dict[str, int]] = None
    by_city: Optional[dict[str, int]] = None
    by_channel: Optional[dict[str, int]] = None
    by_source: Optional[dict[str, int]] = None
    dpmo_by_category: Optional[dict[str, Optional[float]]] = None  # null when orders missing
    top10_subcats: Optional[list[dict[str, Any]]] = None
    top_issue_by_city: Optional[dict[str, dict[str, Any]]] = None
    monthly_trend: Optional[list[dict[str, Any]]] = None
    nps_monthly_trend: Optional[list[dict[str, Any]]] = None
    meta: dict[str, Any] = Field(default_factory=dict)


class MbrKpiRowResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    total_complaints: int
    total_orders: int
    overall_dpmo: Optional[float] = None  # NULL when orders == 0
    avg_nps: Optional[float] = None
    p90_tat_hours: Optional[float] = None
    window: MonthWindow


class CategoryDonutRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    voc_category: str
    complaint_count: int


class CategoryDonutResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: list[CategoryDonutRow] = Field(default_factory=list)
    window: MonthWindow
    count: int


class CatChannelHeatmapResponse(BaseModel):
    """Counts (NOT DPMO ratio) cross-tab. Server pivots for client convenience."""

    model_config = ConfigDict(extra="forbid")
    categories: list[str]
    channels: list[str]
    matrix: dict[str, dict[str, int]]  # matrix[category][channel] = count
    window: MonthWindow


class SubcatMonthCell(BaseModel):
    model_config = ConfigDict(extra="forbid")
    voc_subcategory: str
    month_start_ist: date
    defects: int
    orders: Optional[int] = None
    ratio: Optional[float] = None  # dpmo per million; null when orders empty


class HeatmapSubcatMonthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    months: int
    subcategories: list[str]  # top-N subcats present in cells
    cells: list[SubcatMonthCell] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# DPMO endpoints (routes_dpmo.py)                                               #
# --------------------------------------------------------------------------- #


class DpmoCell(BaseModel):
    model_config = ConfigDict(extra="forbid")
    num: int
    orders: Optional[int] = None
    ratio: Optional[float] = None  # dpmo per million; null when orders missing


class CatChannelMatrixResponse(BaseModel):
    """7 cats × 5 channels DPMO over trailing weeks (default 6)."""

    model_config = ConfigDict(extra="forbid")
    weeks: int
    categories: list[str]
    channels: list[str]
    # matrix[channel][category] = DpmoCell. Mirrors L2 §B.3.
    matrix: dict[str, dict[str, DpmoCell]]
    meta: dict[str, Any] = Field(default_factory=dict)


class SubcatWeekCell(BaseModel):
    model_config = ConfigDict(extra="forbid")
    voc_subcategory: str
    week_start_ist: date
    complaints: int
    orders: Optional[int] = None
    dpmo: Optional[float] = None  # null when orders missing


class SubcatWeekHeatmapResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    weeks: int
    top: int
    subcategories: list[str]
    cells: list[SubcatWeekCell] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# TAT endpoints (routes_tat.py)                                                 #
# --------------------------------------------------------------------------- #


class TatWeekRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    week_start_ist: date
    resolved_count: int
    p50_hours: Optional[float] = None
    p90_hours: Optional[float] = None
    sla_pct_24h: Optional[float] = None  # 0-100 percent


class TatResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: list[TatWeekRow] = Field(default_factory=list)
    window: WeekWindow
    count: int


class TatByAgentRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assigned_agent_name: str
    resolved_count: int
    p50_hours: Optional[float] = None
    p90_hours: Optional[float] = None
    sla_pct_24h: Optional[float] = None


class TatByAgentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: list[TatByAgentRow] = Field(default_factory=list)
    window: WeekWindow
    page: int
    page_size: int
    count: int
