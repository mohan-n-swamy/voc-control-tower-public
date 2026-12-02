"""Canonical VPP (Very Painful Prick) pain-tier definition — SINGLE SOURCE OF TRUTH.

The Wong-Baker needle-prick experience scale is INVERTED: only the worst-3 tiers
count as a Very Painful Prick. Mild tiers (HurtsALittle, HurtsALittleMore) and
NoPain are NOT painful.

Locked by Mohan 2026-05-29 after a 90%-false-positive incident: nps_response_sync
had drifted to include the two mild tiers in its PAINFUL set, so 6,228 of 6,925
`is_painful=TRUE` rows were false — polluting the kanban, the Customer Signal
card's "Painful prick" badge, VPP/1k metrics, and hub leaderboard rankings.

GOTCHA: "HurtsALittleMore" sounds worse than "HurtsEvenMore" but is MILD. The
painful set is EvenMore / WholeLot / Worst — never the *-Little* tiers.

Every Python consumer of "is this prick painful" MUST import from here. SQL call
sites that inline the set must cite this module in a comment and use the same
three values verbatim.
"""

from __future__ import annotations

from typing import Optional

# The only three tiers that constitute a Very Painful Prick.
VPP_PAINFUL_TIERS: frozenset[str] = frozenset(
    {
        "HurtsEvenMore",
        "HurtsWholeLot",
        "HurtsWorst",
    }
)


def is_painful_tier(tier: Optional[str]) -> bool:
    """True iff the raw needle_prick_experience tier is a Very Painful Prick."""
    return tier in VPP_PAINFUL_TIERS if tier else False
