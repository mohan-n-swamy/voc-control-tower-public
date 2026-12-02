"""M16 Phase 1b — voc_complaints state machine.

Allowed transitions from spec §0.1. Single source of truth for the API
mutation guards. Every mutation endpoint that flips `pipeline_status`
MUST call `assert_transition_allowed(curr, next)` before opening the TX.

Spec: docs/plans/m16-voc-complaints-stage1.md §0.1 + §7.2.
"""

from __future__ import annotations

from typing import Optional

from fastapi import HTTPException

# pipeline_status values that EXIST in DB (mig 076 CHECK)
ALLOWED_STATUSES: frozenset[str] = frozenset(
    {"new", "triaged", "investigating", "resolved", "closed", "duplicate", "reopened"}
)

# Allowed transitions, per spec §0.1:
#   new          → triaged | closed | duplicate
#   triaged      → investigating | new | duplicate
#   investigating→ resolved | triaged | duplicate
#   resolved     → closed | investigating (rollback) | duplicate
#   closed       → reopened | duplicate
#   reopened     → triaged | duplicate
#   duplicate    → terminal (admin only — not exposed via API)
_TRANSITIONS: dict[str, frozenset[str]] = {
    "new": frozenset({"triaged", "closed", "duplicate"}),
    "triaged": frozenset({"investigating", "new", "duplicate"}),
    "investigating": frozenset({"resolved", "triaged", "duplicate"}),
    "resolved": frozenset({"closed", "investigating", "duplicate"}),
    "closed": frozenset({"reopened", "duplicate"}),
    "reopened": frozenset({"triaged", "duplicate"}),
    "duplicate": frozenset(),  # terminal
}


def is_transition_allowed(curr: str, nxt: str) -> bool:
    """Pure check; no exception."""
    if curr == nxt:
        return True  # idempotent no-op
    if curr not in _TRANSITIONS:
        return False
    return nxt in _TRANSITIONS[curr]


def assert_transition_allowed(curr: str, nxt: str) -> None:
    """Raise 409 on disallowed transition (per spec §7.2)."""
    if not is_transition_allowed(curr, nxt):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Invalid pipeline_status transition: {curr!r} → {nxt!r}. "
                f"Allowed from {curr!r}: {sorted(_TRANSITIONS.get(curr, frozenset()))}"
            ),
        )


# Per-mutation precondition rules (spec §7.2)
def assert_assignable(pipeline_status: str, assigned_to: Optional[str]) -> None:
    """POST /assign: requires status IN (new, reopened, triaged) OR assigned_to IS NULL."""
    if pipeline_status not in {"new", "reopened", "triaged"} and assigned_to is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Cannot assign in pipeline_status={pipeline_status!r} with assignee already set. "
                "Unassign first or call from new/reopened/triaged."
            ),
        )


def assert_resolvable(pipeline_status: str, corrective_action: Optional[str]) -> None:
    """POST /resolve: requires status IN (triaged, investigating) + corrective_action non-null."""
    if pipeline_status not in {"triaged", "investigating"}:
        raise HTTPException(
            status_code=409,
            detail=(f"Cannot resolve from pipeline_status={pipeline_status!r}. " "Required: triaged or investigating."),
        )
    if not corrective_action or not corrective_action.strip():
        raise HTTPException(
            status_code=422,
            detail="corrective_action is required to transition to 'resolved'.",
        )


def assert_closable(
    pipeline_status: str,
    corrective_action: Optional[str],
    rca_complete_at: Optional[object] = None,
    rca_disposition: Optional[str] = None,
    skip_rca_reason: Optional[str] = None,
) -> None:
    """POST /close: status='resolved' + corrective_action + RCA gate (066)."""
    if pipeline_status != "resolved":
        raise HTTPException(
            status_code=409,
            detail=(f"Cannot close from pipeline_status={pipeline_status!r}. " "Required: resolved."),
        )
    if not corrective_action or not corrective_action.strip():
        raise HTTPException(
            status_code=422,
            detail="corrective_action must be set before close.",
        )
    if (rca_complete_at is None or rca_disposition is None) and not (skip_rca_reason or "").strip():
        raise HTTPException(
            status_code=422,
            detail=(
                "RCA gate: complete the why-chain AND set disposition "
                "(rca_sufficient | needs_detailed_capa), or provide skip_rca_reason."
            ),
        )


def assert_capa_launchable(pipeline_status: str) -> None:
    """POST /launch-capa: requires status IN (investigating, resolved, closed)."""
    if pipeline_status not in {"investigating", "resolved", "closed"}:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Cannot launch CAPA from pipeline_status={pipeline_status!r}. "
                "Required: investigating, resolved, or closed."
            ),
        )


__all__ = [
    "ALLOWED_STATUSES",
    "is_transition_allowed",
    "assert_transition_allowed",
    "assert_assignable",
    "assert_resolvable",
    "assert_closable",
    "assert_capa_launchable",
]
