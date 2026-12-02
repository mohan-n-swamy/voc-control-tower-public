"""V2-WAVES C13 — role gate for the cohort screen.

Wave writes (create · confirm · not-select · roster · close) need the G-9
`training_team` tier (rank 18) or above; ranks are LOCKED in
specs/217-specialist-360-v2/decisions-G9-R6-R49-LOCKED.md §G-9 and live in
src/shared/auth_gate.TIER_ORDER. Rank gates write CAPABILITY only; read visibility is nationwide for every tier.

The gate composes the shared `require_tier`, so a caller below the floor gets
the same 403 shape every other v2 write route emits. Internal-key-only
callers resolve to `voc_agent` (ctx.py) and are therefore rejected on writes
— fail closed, never fall back to allowed.
"""

from __future__ import annotations

from typing import Any

from src.shared.auth_gate import TIER_ORDER, AccessContext, require_tier

WAVE_WRITE_TIER = "training_team"

require_wave_writer = require_tier(WAVE_WRITE_TIER)


def can_write(ctx: AccessContext | None) -> bool:
    """True when the caller's tier reaches the wave-writer floor."""
    if ctx is None:
        return False
    return TIER_ORDER.get(ctx.tier, 0) >= TIER_ORDER[WAVE_WRITE_TIER]


def ctx_email(ctx: Any) -> str:
    return getattr(ctx, "email", None) or "specialist-360-api-internal"


__all__ = ["WAVE_WRITE_TIER", "require_wave_writer", "can_write", "ctx_email"]
