"""
src/lib/extractors/base.py

Extractor framework ABI — Protocol + envelope shape.

Per docs/plans/extractor-modules-v0.md §4 "Module interface (the ABI)".

Every extractor module:
  1. Receives an ExtractorContext (join keys + signal metadata from the webhook payload).
  2. Returns an ExtractorResult (frozen envelope: provenance + summary + structured + hints).
  3. Declares its cost class, timeout, and version via class attributes.

The Protocol is @runtime_checkable so orchestrators can do
`isinstance(module, ExtractorModule)` without importing concrete classes.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, field_validator

# ---------------------------------------------------------------------------
# ExtractorContext
# ---------------------------------------------------------------------------


class ExtractorContext(BaseModel):
    """Thin frozen context passed to every module's fetch().

    Contains all join keys available at webhook time so each module can pick
    the key(s) that match its upstream source.

    Per extractor-modules-v0.md §4 (ExtractCtx shape).
    """

    model_config = ConfigDict(frozen=True)

    ticket_id: str
    request_id: Optional[str] = None
    specialist_id: Optional[int] = None
    mobile_number: Optional[str] = None
    nps_score: Optional[int] = None
    created_at: datetime

    # Forward-compat: any extra fields the webhook payload grows in future
    # stages land here without requiring a schema bump.
    extras: dict[str, Any] = {}


# ---------------------------------------------------------------------------
# ExtractorResult
# ---------------------------------------------------------------------------


class ExtractorResult(BaseModel):
    """Frozen envelope every extractor module returns.

    All four downstream consumers (LLM context, drawer UI, CAPA pre-fill,
    pgvector embed) read from this one shape.

    Per extractor-modules-v0.md §4 (ExtractorResult schema).
    """

    model_config = ConfigDict(frozen=True)

    # Provenance
    module_name: str
    version: str
    ticket_id: str
    fetched_at: datetime
    duration_ms: int
    status: Literal["ok", "timeout", "error", "partial"]

    # Output — LLM-injectable, drawer-displayable
    summary: str  # truncated to 500 chars by validator below

    # Per-module structured payload (typed further by each module's subclass)
    structured: dict[str, Any] = {}

    # Consumer routing hints: drawer_accordion_label, capa_prefill_targets, etc.
    surface_hints: dict[str, Any] = {}

    # Error detail (populated when status != 'ok')
    error_message: Optional[str] = None

    @field_validator("summary", mode="before")
    @classmethod
    def _truncate_summary(cls, v: Any) -> str:
        """Truncate summary to 500 chars to keep it LLM-injectable."""
        s = str(v)
        return s[:500]


# ---------------------------------------------------------------------------
# ExtractorModule Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class ExtractorModule(Protocol):
    """Duck-type contract every extractor module must satisfy.

    Declaring class attributes + one async method is the full ABI.
    @runtime_checkable lets the orchestrator use isinstance() checks
    at registration time without importing concrete module classes.

    Per extractor-modules-v0.md §4.
    """

    name: str
    version: str
    timeout_s: float
    cost_class: Literal["cheap-cached", "medium", "heavy"]

    async def fetch(self, ctx: ExtractorContext) -> ExtractorResult:
        """Pull data for the given context and return a frozen result envelope."""
        ...
