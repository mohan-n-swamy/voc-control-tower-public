#!/usr/bin/env python3
"""voc-demo.py — Zero-credential demo of Dual-Axis VoC Taxonomy + Golden Flow SLA Control Tower."""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from golden_flow.calculator import OrderJourney, compute_golden_flow  # noqa: E402
from src.shared.voc_taxonomy import VOC_FATAL_FAILURES, VocCategory, is_fatal  # noqa: E402

sample_journeys = [
    OrderJourney("ORD-1001", completed=True),
    OrderJourney("ORD-1002", completed=True),
    OrderJourney("ORD-1003", completed=True, sla_breached=True),
    OrderJourney("ORD-1004", completed=True, rescheduled=True, support_escalated=True),
]

print(json.dumps({
    "taxonomy_categories": [c.value for c in VocCategory],
    "fatal_failure_points_count": len(VOC_FATAL_FAILURES),
    "sample_fatal_check": is_fatal("Field Arrival & Punctuality", "Specialist arrived >30m past promised window"),
    "golden_flow_metrics": compute_golden_flow(sample_journeys),
}, indent=2))
