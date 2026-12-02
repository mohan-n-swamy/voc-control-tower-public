"""
src/shared/case_summary_schema.py

Pydantic schema for the Case Summary Synthesis service.
Per docs/plans/case-summary-synthesis.md (v0 design 2026-05-09) +
db/migrations/017_case_summary.sql.

Two surfaces:
  - CaseSummaryLLMOutput — what Sonnet returns via tool-use (pre-DB)
  - CaseSummaryRecord    — what's persisted in workbench.case_summary
                            (matches SQL columns 1:1)

The synthesizer (`src/lib/case_summary_synthesizer.py`, not yet built) calls
Sonnet with a tool schema derived from CaseSummaryLLMOutput, then extends
with provenance + version metadata to produce a CaseSummaryRecord for INSERT.

Doctrine: docs/DESIGN-PRINCIPLES.md
  - Principle 1 (synthesis-first): synthesis_action is the LEAD field
  - Principle 3 (editable+auditable): is_llm_generated + edited_by + version
  - Principle 4 (canonical taxonomy): voc_category type-checked against VocCategory
  - Principle 5 (cost discipline): cache_*_tokens + cost_usd captured for telemetry
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from src.shared.voc_taxonomy import VocCategory

# ---------------------------------------------------------------------------
# Sonnet tool-use output (what the LLM returns)
# ---------------------------------------------------------------------------


class CaseSummaryLLMOutput(BaseModel):
    """The schema Sonnet produces via the synthesize_case_summary tool.

    Anchors (the 5 narrative points the LLM must structure synthesis_text on):
      1. Context — who, when, where
      2. What happened — customer experience
      3. What failed — root-cause hypothesis
      4. Pattern — one-off vs persona-consistent (uses specialist.event history)
      5. Recommendation — concrete next step

    synthesis_action is the 1-line "what should I do" for the top card.
    synthesis_text is the markdown narrative for the body.
    """

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    # The action — leads every UI surface that consumes this (Principle 1)
    synthesis_action: str = Field(
        ...,
        min_length=10,
        max_length=200,
        description=(
            "1-line recommended action. Imperative voice. "
            "Example: 'Issue BIP for repeat Multiple-Prick (3+) — FieldSpecialist Sample A · ₹1000.'"
        ),
    )

    # The narrative — markdown, anchored on 5 points
    synthesis_text: str = Field(
        ...,
        min_length=50,
        max_length=4000,
        description=(
            "Markdown narrative covering: context, what happened, what failed, "
            "pattern, recommendation. ~3-6 short paragraphs."
        ),
    )

    # Quality + routing signals
    synthesis_confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description=(
            "Overall synthesis confidence. < 0.7 triggers capture-issue review. "
            "Anchored on input completeness + signal strength + ambiguity."
        ),
    )
    synthesis_severity: int = Field(
        ...,
        ge=1,
        le=5,
        description=(
            "1=minor / 5=safety+legal+integrity. Anchored on customer harm. "
            "Auto-escalates if matched failure_point is fatal-marked in voc_taxonomy.yaml."
        ),
    )

    # Customer-language axis (Principle 4 — canonical taxonomy)
    voc_category: Optional[VocCategory] = Field(
        None,
        description=(
            "OMIT if no category fits cleanly — synthesis can still be useful "
            "without a clean category match (associate adds it on edit)."
        ),
    )
    voc_subcategory: Optional[str] = Field(
        None,
        max_length=200,
        description="Verbatim from voc_taxonomy.yaml allowlist for picked category.",
    )

    # LLM rationale (visible in audit; surfaced on hover in UI)
    rationale: str = Field(
        ...,
        max_length=1000,
        description="Brief justification for synthesis_action + severity pick.",
    )


# ---------------------------------------------------------------------------
# Persisted record (matches workbench.case_summary 1:1)
# ---------------------------------------------------------------------------


class CaseSummaryRecord(BaseModel):
    """Matches the workbench.case_summary table per mig 017.

    Used by the synthesizer to build the INSERT payload, and by the API GET
    path to render to the client.
    """

    model_config = ConfigDict(frozen=False, str_strip_whitespace=True)

    # PK + FK
    case_summary_id: Optional[int] = None  # populated post-INSERT
    case_id: int  # = nps.callback_queue.queue_id
    version: int = Field(..., ge=1)

    # Synthesis content (subset of CaseSummaryLLMOutput, plus the action)
    synthesis_text: str
    synthesis_action: str
    synthesis_confidence: float = Field(..., ge=0.0, le=1.0)
    synthesis_severity: Optional[int] = Field(None, ge=1, le=5)
    voc_category: Optional[str] = None  # serialized as the enum value
    voc_subcategory: Optional[str] = None

    # Provenance / audit
    is_llm_generated: bool = True
    edited_by: str = Field(..., min_length=1)
    edited_at: Optional[datetime] = None  # NOW() at INSERT if not set

    # LLM provenance (None on associate edits)
    llm_model: Optional[str] = None
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    cache_read_tokens: Optional[int] = None
    cache_write_tokens: Optional[int] = None
    cost_usd: Optional[float] = None

    # Diff vs prior version (None for version=1)
    diff_summary: Optional[str] = None

    # Free-form metadata for forward-compat
    extra: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# API surface schemas
# ---------------------------------------------------------------------------


class CaseSummarySynthesizeRequest(BaseModel):
    """POST /v1/case-summary/{case_id}/synthesize body."""

    model_config = ConfigDict(frozen=True)

    force_resynthesize: bool = Field(
        default=False,
        description=(
            "If True, generate new version even if a current one exists. "
            "Used for re-extraction (Decision F2 analog)."
        ),
    )


class CaseSummaryEditRequest(BaseModel):
    """PATCH /v1/case-summary/{case_id} body — associate edit."""

    model_config = ConfigDict(frozen=True)

    synthesis_text: str = Field(..., min_length=50, max_length=4000)
    synthesis_action: str = Field(..., min_length=10, max_length=200)
    synthesis_confidence: Optional[float] = Field(None, ge=0.0, le=1.0)
    voc_category: Optional[str] = None
    voc_subcategory: Optional[str] = None
    edit_reason: Optional[str] = Field(None, max_length=300)


class CaseSummaryResponse(BaseModel):
    """GET /v1/case-summary/{case_id} response — flattened for UI consumption.

    UI top-card reads this; surfaces synthesis_action + synthesis_text +
    confidence indicator + (collapsible) full provenance.
    """

    model_config = ConfigDict(frozen=True)

    case_id: int
    version: int
    synthesis_action: str
    synthesis_text: str
    synthesis_confidence: float
    synthesis_severity: Optional[int]
    voc_category: Optional[str]
    voc_subcategory: Optional[str]
    is_llm_generated: bool
    edited_by: str
    edited_at: datetime
    llm_model: Optional[str] = None
    cost_usd: Optional[float] = None
    diff_summary: Optional[str] = None
