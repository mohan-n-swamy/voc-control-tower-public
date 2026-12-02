"""V2-SCORECARD learning leg (C5).

The S1 manager_email attribution probe has NOT landed, so Learning ships BLOCKED:
every learning cell is an em dash with state="blocked" and the table header
carries the tag "blocked pending probe". After the probe, partial coverage marks
uncovered cells "not_attributable" — never a guessed percentage, never 0%.

Two streams never blend (R66): MPLE (online, TrainingAcademy mirror) and in-person
(training_offline, written only by V2-LOG). No pass-mark threshold — pass/fail
is the trainer's call (R61). This module never writes TrainingAcademy.* (R52/R66).
"""

from __future__ import annotations

from enum import Enum
from typing import Any


class LearningState(str, Enum):
    live = "live"
    blocked_pending_probe = "blocked_pending_probe"
    partial = "partial"


# Flip only after probe evidence lands in the pack (pack C5 §2).
S1_PROBED = False

STREAM_MPLE = "MPLE"
STREAM_IN_PERSON = "in-person"

LEARNING_METRICS = ("learning-completion", "learning-never-started", "learning-overdue")

BLOCKED_HEADER_TAG = "blocked pending probe"


def learning_state() -> LearningState:
    return LearningState.live if S1_PROBED else LearningState.blocked_pending_probe


def learning_header_tag() -> str | None:
    return None if S1_PROBED else BLOCKED_HEADER_TAG


def blocked_learning_cells() -> dict[str, dict[str, Any]]:
    return {
        metric_id: {
            "metric_id": metric_id,
            "value": None,
            "n_num": None,
            "n_den": None,
            "state": "blocked",
            "peer_avg": None,
            "gap": None,
            "stream": None,
        }
        for metric_id in LEARNING_METRICS
    }


def learning_cells_for_hmo(_conn: Any, _hmo_specialist_id: int, _city: str) -> dict[str, dict[str, Any]]:
    """Post-probe: join compliance_service.ComplianceTeamRow grain (city,
    manager_email) to people.employee.company_email where specialist_id =
    hub.hmo_specialist_id; partial coverage → state="not_attributable" per cell.
    Until then: blocked, no number."""
    if not S1_PROBED:
        return blocked_learning_cells()
    return blocked_learning_cells()
