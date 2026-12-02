"""Single source for the hematoma wire state and its covered-rows metric.

WHY THIS MODULE EXISTS
----------------------
`SCREEN-LIST.md` (V2-specialist): *"The record's own heat-map row reuses
`V2-HEATMAP`'s cell component with the same filters, so the number on the grid
and the number on the record cannot differ."*  They differed.  Three surfaces
had each hand-rolled their own wire predicate:

===========================  ==========================================  ==================
surface                      predicate                                   failure mode
===========================  ==========================================  ==================
routes/heatmap.py            (none — ``wire_state`` hardcoded "live")    dark rows counted
                                                                         as non-events, so
                                                                         an unwired period
                                                                         renders as a rate
routes/specialist_record.py      ``BOOL_AND(wire = 'live')`` over all rows   permanently dark
scorecard_agg.py             ``BOOL_AND(wire = 'live')`` over all rows   permanently dark
routes/rows.py               ``EXISTS(wire = 'live')`` table-wide        ignores scope
===========================  ==========================================  ==================

``BOOL_AND`` is permanently false for any window that touches "now".  The MEA-4
wire (``src/workers/specialist_wbr_hematoma_wire.py``) caps its stamp at
``MAX(voc.complaint.date)`` on purpose — *"'live' is never stamped past the
source's own coverage"* — so the most recent days always carry
``needs_live_wire``.  Requiring **every** row in scope to be live therefore
means hematoma can never render on any current window, forever.  Observed on
prod 2026-08-31 for FieldSpecialist 1304 / 90d: grid served 2.6 (1/378, "live"); the
record served ``needs_live_wire``; the report screen served "not wired" for
BLR/DEL/MUM/NOA/PNQ and 0.0 for HYD in the same W35 row.

THE ONE RULE — scoped coverage
------------------------------
Aggregate over the rows the wire can actually speak for:

* ``covered_den`` — completed rows in scope with ``hematoma_wire_state='live'``
* ``covered_num`` — of those, the ones with ``is_hematoma``

and then:

* no completed rows in scope at all      -> ``no_draws`` (not a wire problem)
* completed rows, but none covered       -> ``needs_live_wire`` (genuinely dark)
* some covered                           -> ``live``; rate over ``covered_den``

The denominator is the **covered** count, never the full count.  Counting an
unwired row in the denominator asserts it was not a hematoma — exactly the
"an unwired period can never render as zero" shape the MEA-4 worker docstring
bans, and at partial coverage it silently halves a patient-harm rate.

DV VPP uses the same scoped-coverage principle below. Its denominator is only
the DV-flagged completed orders covered by MEA-5, with the separate R46 floor
of 20. Coverage of ordinary completed orders distinguishes a real zero-DV
population from a missing flag feed. MEA-6 reschedule state remains separate.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

__all__ = [
    "HEMATOMA_WIRE_COLUMN",
    "WIRE_LIVE",
    "WIRE_NEEDS",
    "covered_den_expr",
    "covered_num_expr",
    "covered_row_predicate",
    "hematoma_defect_predicate",
    "resolve_hematoma",
    "HematomaCell",
    "DV_VPP_FLOOR",
    "dv_covered_predicate",
    "dv_order_predicate",
    "dv_painful_predicate",
    "resolve_dv_vpp",
]

HEMATOMA_WIRE_COLUMN = "hematoma_wire_state"
WIRE_LIVE = "live"
WIRE_NEEDS = "needs_live_wire"
DV_VPP_FLOOR = 20  # spec217 R46, distinct from the general100-order floor


def _q(alias: str, col: str) -> str:
    """Qualify a column. ``alias=""`` emits a bare name — for a CTE's output row."""
    return f"{alias}.{col}" if alias else col


def _filter(alias: str, completed: Optional[str], extra: str = "") -> str:
    # The completed-order predicate every surface agrees on (task_status 3).
    # A CTE that already filtered it passes completed="TRUE".
    done = _q(alias, "task_status") + " = 3" if completed is None else completed
    live = f"{_q(alias, HEMATOMA_WIRE_COLUMN)} = '{WIRE_LIVE}'"
    return " AND ".join(p for p in (done, live, extra) if p)


def covered_den_expr(alias: str = "f", *, distinct_on: Optional[str] = None, completed: Optional[str] = None) -> str:
    """SQL: completed rows in scope the hematoma wire has stamped 'live'.

    ``distinct_on`` counts DISTINCT that column instead of rows — the heat-map
    grid counts distinct ``request_id`` because a request can carry more than
    one fact row.
    """
    counted = f"DISTINCT {_q(alias, distinct_on)}" if distinct_on else "*"
    return f"COUNT({counted}) FILTER (WHERE {_filter(alias, completed)})"


def covered_num_expr(alias: str = "f", *, distinct_on: Optional[str] = None, completed: Optional[str] = None) -> str:
    """SQL: of the covered completed rows, the ones flagged ``is_hematoma``."""
    counted = f"DISTINCT {_q(alias, distinct_on)}" if distinct_on else "*"
    extra = f"{_q(alias, 'is_hematoma')} IS TRUE"
    return f"COUNT({counted}) FILTER (WHERE {_filter(alias, completed, extra)})"


def covered_row_predicate(alias: str = "f") -> str:
    """SQL: this row is one the hematoma wire can speak for.

    For surfaces that express a metric as a (numerator, denominator) predicate PAIR
    rather than aggregate expressions — routes/effect.py `_DEFECT_SQL` and
    routes/waves.py `METRIC_PREDICATE`. Same rule as ``covered_*_expr``: restrict
    BOTH halves to covered rows, never just the numerator.
    """
    return f"{_q(alias, HEMATOMA_WIRE_COLUMN)} = '{WIRE_LIVE}'"


def hematoma_defect_predicate(alias: str = "f") -> str:
    """SQL: a hematoma event the wire has confirmed — the numerator half of the pair."""
    return f"{_q(alias, 'is_hematoma')} IS TRUE AND {covered_row_predicate(alias)}"


@dataclass(frozen=True)
class HematomaCell:
    """The one derived answer every surface renders.

    ``floor_state`` is the caller's vocabulary: ``no_draws`` · ``needs_live_wire``
    · ``n_too_low`` · ``ok``.  ``numerator``/``denominator`` are None whenever the
    cell is dark, so no surface can leak a count it is simultaneously calling
    unknowable (the scorecard used to emit ``n_num`` beside ``needs_live_wire``).
    """

    wire_state: str
    floor_state: str
    rate_per_1000: Optional[float]
    numerator: Optional[int]
    denominator: Optional[int]

    @property
    def needs_live_wire(self) -> bool:
        return self.wire_state == WIRE_NEEDS

    @property
    def suppressed(self) -> bool:
        return self.rate_per_1000 is None


def resolve_hematoma(
    *,
    total_den: int,
    covered_den: int,
    covered_num: int,
    floor: int,
) -> HematomaCell:
    """Pure: the hematoma cell for one scope. The ONLY place this is decided.

    ``total_den`` is completed rows in scope regardless of wire; it exists only
    to tell "nobody drew" apart from "nothing is wired", which read identically
    before this module and are different facts.
    """
    if total_den <= 0:
        # Nothing was drawn. Not a wire failure — do not blame MEA-4 for it.
        return HematomaCell(WIRE_LIVE, "no_draws", None, 0, 0)
    if covered_den <= 0:
        # Rows exist, the wire speaks for none of them. Genuinely dark.
        return HematomaCell(WIRE_NEEDS, "needs_live_wire", None, None, None)
    if covered_den < floor:
        return HematomaCell(WIRE_LIVE, "n_too_low", None, int(covered_num), int(covered_den))
    rate = round(float(covered_num) / float(covered_den) * 1000, 1)
    return HematomaCell(WIRE_LIVE, "ok", rate, int(covered_num), int(covered_den))


def dv_covered_predicate(alias: str = "f") -> str:
    """Completed orders whose difficult-vein flag is known, including false."""
    return f"{_q(alias, 'task_status')} = 3 AND {_q(alias, 'dv_wire_state')} = '{WIRE_LIVE}'"


def dv_order_predicate(alias: str = "f") -> str:
    """R28 denominator: covered DV orders attributed once per request."""
    return (
        f"{dv_covered_predicate(alias)} AND {_q(alias, 'is_dv_flagged')} IS TRUE "
        f"AND {_q(alias, 'specialist_id')} = {_q(alias, 'denominator_specialist_id')}"
    )


def dv_painful_predicate(alias: str = "f") -> str:
    # Numerator keeps request/FieldSpecialist events on both FieldSpecialist after reassignment;
    # MAX-FieldSpecialist attribution applies only to draws (registry orders-specialist-link).
    return (
        f"{dv_covered_predicate(alias)} AND {_q(alias, 'is_dv_flagged')} IS TRUE "
        f"AND {_q(alias, 'is_painful')} IS TRUE"
    )


@dataclass(frozen=True)
class DvVppCell:
    wire_state: str
    floor_state: str
    rate_per_1000: Optional[float]
    numerator: Optional[int]
    denominator: Optional[int]

    @property
    def needs_live_wire(self) -> bool:
        return self.wire_state == WIRE_NEEDS

    @property
    def suppressed(self) -> bool:
        return self.rate_per_1000 is None


def resolve_dv_vpp(*, total_den: int, covered_orders: int, dv_den: int, dv_num: int) -> DvVppCell:
    """Grid and record agree; unwired dates never dilute the DV denominator."""
    if total_den <= 0:
        return DvVppCell(WIRE_LIVE, "no_draws", None, 0, 0)
    if covered_orders <= 0:
        return DvVppCell(WIRE_NEEDS, "needs_live_wire", None, None, None)
    if dv_den < DV_VPP_FLOOR:
        return DvVppCell(WIRE_LIVE, "n_too_low", None, int(dv_num), int(dv_den))
    return DvVppCell(WIRE_LIVE, "ok", round(dv_num / dv_den * 1000, 1), int(dv_num), int(dv_den))
