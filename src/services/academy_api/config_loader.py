"""TrainingAcademy course-config loader and certification-ladder constants.

Single source of truth for the ladder score thresholds and the validity
"Expiring Soon" window. `ladder_service`, capability SQL, API schema builders,
CSV footers, and frontend legend responses consume `CourseConfig`, so displayed
rules cannot drift from computed rules (PRD §5; LLD §2 + §11).

Thresholds are versioned config constants. They are NOT env-driven: a threshold
change is a PR-reviewed code/config change, applied retroactively because ladder
levels are computed at read time.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


class CourseConfig:
    """Single source of ladder thresholds + course metadata."""

    # Locked four-tier mastery threshold (PRD section 5).
    EXPERT_CERTIFIED_MIN_SCORE = 95

    # Every assessment must be completed and clear the 0.95 score ratio.
    # DISTINCTION_MIN_SCORE was 80; no longer used.
    EXPIRING_WINDOW_DAYS = 30

    # Stale-data guard (PRD F31): last sync older than this → banner + ops alert.
    STALE_SYNC_THRESHOLD_HOURS = 36

    # Learner search cap (LLD §1.5: "top 20").
    LEARNER_SEARCH_LIMIT = 20

    # Tier floors. Verified against src/shared/auth_gate.py TIER_ORDER.
    TIER_ORG_VIEWER = "org_viewer"
    TIER_VOC_AGENT = "voc_agent"
    TIER_RBAC_ADMIN = "rbac_admin"

    @classmethod
    def load_from_yaml(cls, path: str | Path) -> dict[str, Any]:
        """Load course_config.yaml for startup validation / DB seeding.

        C5 only defines the loader contract. Later components own validation
        and writes to `TrainingAcademy.course_config`; this method deliberately returns
        parsed data without side effects.
        """
        with Path(path).open(encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        if not isinstance(data, dict):
            raise ValueError("course config yaml must contain a mapping")
        return data

    @classmethod
    def legend_text(cls) -> dict[str, str]:
        """Generate per-level legend descriptions from lld.md L3 table (TASTE-BRIEF.md)."""
        return {
            "expert_certified": f"Scored {cls.EXPERT_CERTIFIED_MIN_SCORE}%+ on every assessment — the mastery bar",
            "completed": f"Finished every module without qualifying for {cls.EXPERT_CERTIFIED_MIN_SCORE}% mastery",
            "incomplete": "Started but 1+ modules pending",
            "not_started": "Assigned but never opened",
        }

    # Ladder levels best→base with sort order (LLD §1.13 LadderLevelLegendItem).
    # Descriptions generated from legend_text() so display cannot drift from
    # computed thresholds (PRD §5).
    @classmethod
    def ladder_levels(cls) -> list[dict]:
        text = cls.legend_text()
        order = [
            ("expert_certified", "#17A578"),  # ORG green (TASTE-BRIEF.md)
            ("completed", "#F7941D"),  # brand orange
            ("incomplete", "#F57C00"),  # amber
            ("not_started", "#98A0A6"),  # grey
        ]
        return [
            {"key": lvl, "label": lvl.replace("_", " ").title(), "explainer": text[lvl], "color": color}
            for i, (lvl, color) in enumerate(order)
        ]

    # Back-compat aliases for route call sites (formerly shadow config.py).
    @classmethod
    def legend_levels(cls) -> list[dict]:
        return cls.ladder_levels()


__all__ = ["CourseConfig"]
