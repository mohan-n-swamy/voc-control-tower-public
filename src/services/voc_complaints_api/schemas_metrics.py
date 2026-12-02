"""M28 voc_metrics Pydantic schemas — request + response shapes for the
3 v1-slim rollup read endpoints on voc-complaints-api.

Endpoints (routes_metrics.py):
  - GET /v1/metrics/volume
  - GET /v1/metrics/nps-trend
  - GET /v1/metrics/capa-closure-rate

Wide-format storage shape: one row per (window_date, dimension, dimension_value,
metric_key). Responses return the rows as a list — the API does NOT pivot
or compute; pure projection from voc_metrics.{daily,weekly,monthly}_rollup.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

# --------------------------------------------------------------------------- #
# Allowed values (canonical — keep in sync with mig 086 CHECK constraints).   #
# --------------------------------------------------------------------------- #

ALLOWED_WINDOWS = ("daily", "weekly", "monthly")
ALLOWED_DIMENSIONS = (
    "hub",
    "category",
    "subcategory",
    "channel",
    "city",
    "overall",
)
ALLOWED_METRIC_KEYS = (
    "volume",
    "volume_resolved",
    "nps_trend_avg",
    "capa_closure_rate",
    "dpmo_numerator",
)
# Iter-2 (2026-05-15) RENAME: 'dpmo' → 'dpmo_numerator'. v1-slim stores ONLY
# the numerator (defect count after exclude-categories filter); the full DPMO
# ratio == dpmo_numerator / (86 * orders_count) requires the M10 orders feed.
# Reserve 'dpmo' for v1.1 when M10 lands.


# --------------------------------------------------------------------------- #
# Row + envelope models                                                         #
# --------------------------------------------------------------------------- #


class MetricRow(BaseModel):
    """One wide-format rollup row from voc_metrics.{daily,weekly,monthly}_rollup."""

    model_config = ConfigDict(from_attributes=False, extra="forbid")

    rollup_date: date = Field(
        description=(
            "Window-start date. For window=daily this is the date itself; "
            "for weekly it is the ISO-Monday start; for monthly the 1st of month."
        ),
    )
    dimension: str = Field(
        description="One of " + ", ".join(ALLOWED_DIMENSIONS),
    )
    dimension_value: str = Field(
        description=(
            "Concrete value for the dimension (e.g. 'BLR' for city). "
            "When dimension='overall' this is the sentinel '_overall_'."
        ),
    )
    metric_key: str = Field(
        description="One of " + ", ".join(ALLOWED_METRIC_KEYS),
    )
    metric_value: Optional[float] = Field(
        default=None,
        description=(
            "Numeric scalar (count / average / rate). NULL when insufficient "
            "data (e.g. nps_trend_avg with 0 responses)."
        ),
    )
    sample_size: Optional[int] = Field(
        default=None,
        description=(
            "Denominator / row count behind the metric. NULL when "
            "denominator not joined (e.g. v1 dpmo_numerator has no orders join)."
        ),
    )
    computed_at: datetime = Field(
        description="When the rollup was last computed (UPSERT timestamp).",
    )


class VolumeResponse(BaseModel):
    """GET /v1/metrics/volume response envelope."""

    model_config = ConfigDict(extra="forbid")

    window: Literal["daily", "weekly", "monthly"]
    dimension: str
    since: Optional[date] = None
    until: Optional[date] = None
    rows: list[MetricRow] = Field(default_factory=list)
    row_count: int


class NpsTrendResponse(BaseModel):
    """GET /v1/metrics/nps-trend response envelope (only overall dimension v1)."""

    model_config = ConfigDict(extra="forbid")

    window: Literal["daily", "weekly", "monthly"]
    dimension: str
    weeks: Optional[int] = None
    months: Optional[int] = None
    since: Optional[date] = None
    until: Optional[date] = None
    rows: list[MetricRow] = Field(default_factory=list)
    row_count: int


class CapaClosureRateResponse(BaseModel):
    """GET /v1/metrics/capa-closure-rate response envelope."""

    model_config = ConfigDict(extra="forbid")

    window: Literal["daily", "weekly", "monthly"]
    dimension: str
    months: Optional[int] = None
    since: Optional[date] = None
    until: Optional[date] = None
    rows: list[MetricRow] = Field(default_factory=list)
    row_count: int
