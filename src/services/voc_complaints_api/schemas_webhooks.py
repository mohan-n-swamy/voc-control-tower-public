"""M16 Phase 1c — Pydantic schemas for inbound (signed) webhook bodies.

Currently one model:
  - CapaCompletedWebhookBody — body of POST /v1/voc/webhook/capa-completed

`extra=forbid` so unknown keys raise 422 — catches CAPA Wizard schema
drift at the API boundary instead of silently swallowing fields.

Spec: docs/plans/m16-voc-complaints-stage1.md §7 line 512.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class CapaCompletedWebhookBody(BaseModel):
    """Body posted by the CAPA Wizard when a CAPA round-trip is done."""

    model_config = ConfigDict(extra="forbid")

    # Natural key — minted by voc-orchestrator on /launch-capa
    # (mutation route stamps capa_handoff_id). CAPA Wizard echoes it back.
    capa_handoff_id: str = Field(..., min_length=3, max_length=128)

    # ISO-8601 timestamp the CAPA was marked complete in the wizard.
    capa_completed_at: datetime

    # Human-readable summary (root cause + action) — capped to keep
    # case-page rendering predictable.
    capa_summary: str = Field(..., min_length=1, max_length=8000)

    # Optional deep-link to the CAPA Wizard outcome page.
    capa_outcome_url: Optional[str] = Field(default=None, max_length=2000)


__all__ = ["CapaCompletedWebhookBody"]
