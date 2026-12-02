import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from golden_flow.calculator import OrderJourney, compute_golden_flow
from src.shared.voc_taxonomy import VOC_FATAL_FAILURES, VocCategory, is_fatal, is_valid_pair


def test_voc_yaml_loads_and_flags_fatal_defects():
    cats = [c.value for c in VocCategory]
    assert "Field Arrival & Punctuality" in cats
    assert is_valid_pair("Field Arrival & Punctuality", "Specialist arrived >30m past promised window")
    assert is_fatal("Field Arrival & Punctuality", "Specialist arrived >30m past promised window") is True
    assert is_fatal("Billing & Refunds", "Coupon or bundle discount not applied") is False
    assert len(VOC_FATAL_FAILURES) == 6


def test_golden_flow_zero_deviation_math():
    res = compute_golden_flow([
        OrderJourney("1", completed=True),
        OrderJourney("2", completed=True, rework_count=1),
        OrderJourney("3", completed=False),
        OrderJourney("4", completed=True),
    ])
    assert res["total_cases"] == 4
    assert res["completed_golden"] == 2
    assert res["golden_flow_pct"] == 50.0


def test_voc_demo_cli_runs_cleanly():
    p = subprocess.run([sys.executable, str(REPO / "bin" / "voc-demo.py")], capture_output=True, text=True, check=True)
    assert '"golden_flow_pct": 50.0' in p.stdout
