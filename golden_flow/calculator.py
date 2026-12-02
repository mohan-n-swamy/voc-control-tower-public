"""Golden Flow critical-path completion calculator: % of orders completing end-to-end with zero deviations."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OrderJourney:
    order_id: str
    completed: bool
    rescheduled: bool = False
    sla_breached: bool = False
    rework_count: int = 0
    support_escalated: bool = False

    @property
    def is_golden(self) -> bool:
        return (
            self.completed
            and not self.rescheduled
            and not self.sla_breached
            and self.rework_count == 0
            and not self.support_escalated
        )


def compute_golden_flow(journeys: list[OrderJourney]) -> dict:
    total = len(journeys)
    if total == 0:
        return {"total_cases": 0, "completed_golden": 0, "golden_flow_pct": 0.0, "disruption_breakdown": {}}
    golden = sum(1 for j in journeys if j.is_golden)
    breakdown = {
        "incomplete": sum(1 for j in journeys if not j.completed),
        "rescheduled": sum(1 for j in journeys if j.rescheduled),
        "sla_breached": sum(1 for j in journeys if j.sla_breached),
        "rework": sum(1 for j in journeys if j.rework_count > 0),
        "support_escalated": sum(1 for j in journeys if j.support_escalated),
    }
    return {
        "total_cases": total,
        "completed_golden": golden,
        "golden_flow_pct": round((golden / total) * 100.0, 2),
        "disruption_breakdown": breakdown,
    }
