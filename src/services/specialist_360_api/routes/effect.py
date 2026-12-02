"""V2-EFFECT — is training working (spec 217, pack/V2-EFFECT/lld.md §1–§11).

Read + export only. Writes: NONE to any domain table. The only system writes are
GOV-1 rows (``rbac.access_log`` via ``log_access`` and the hardened
``specialist_wbr.export_log``) on CSV / PNG export.

Fact: ``specialist_wbr.order_fact`` (shared lld R-1). Membership is decided per event
date against ``cohort_member.joined_at`` / ``left_at`` (shared lld R-5 — the
``in_cohort_at_event_time`` predicate), never by current membership (RF-10).

R-6 (decisions-G9-R6-R49-LOCKED.md): late joiners — members whose ``joined_at`` is
after ``trained_on - baseline_window`` — stay in the cohort and the member list but
are excluded from the before/after numerator AND denominator. The count is stated
on the wire (``late_joiners_excluded_n``) so the screen can say so.

Never reads the legacy scorecard hematoma flag (permanently NULL, R54/R55), never the
TrainingAcademy unacked-queue view of joiners (induction keys on
``people.employee.date_of_joining``), never writes the MPLE mirror table (R52/R66).

Absent substrate → 503 with the shared lld §3 detail. Never a fallback.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from src.lib.wbr_metrics.wire import covered_row_predicate, hematoma_defect_predicate
from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.ctx import _rbac_pg_conn, get_ctx
from src.services.specialist_360_api.deps import get_db
from src.services.specialist_360_api.routes.concentration import _LOW_N_DRAWS, _poisson_ci_95
from src.shared.auth_gate import AccessContext, log_access, require_tier

router = APIRouter(
    prefix="/v1/effect",
    tags=["effect"],
    dependencies=[
        Depends(verify_internal_key),
        Depends(get_ctx),
        Depends(require_tier("org_viewer")),  # shared lld §4: GET /v1/effect/* gate 0
    ],
)

# --------------------------------------------------------------------------- #
# Locked copy (prompt:53 / R36 / lld §2 / §5)                                    #
# --------------------------------------------------------------------------- #

ATTRIBUTION_LINE = "Events are attributed by event date against the training date."
LIMITATION_LINE = (
    "A natural comparator is not randomised; part of the cohort's fall is "
    "regression to the mean, so the effect is a range, not a point."
)
NO_COMPARATOR_LABEL = (
    "no natural comparator for this wave — the cohort's fall cannot be separated " "from regression to the mean"
)
WATERFALL_CAPTION = "audit view: how much of the overall movement each population accounts for"
INDUCTION_STREAM_NOTE = "certified filter reads R60 (MPLE ∪ in_person); streams never blended"
FACT_ABSENT_DETAIL = "fact table not built — specialist_wbr.order_fact absent; run the MEA-1 build"
COHORT_ABSENT_DETAIL = "cohort tables not built — apply V2-WAVES migration 200"

# --------------------------------------------------------------------------- #
# Vocabularies (E1a codes read here; this route writes none)                    #
# --------------------------------------------------------------------------- #

CohortTypeCode = Literal[
    "hematoma",
    "painful_prick_vpp",
    "paediatric",
    "difficult_vein",
    "geriatric",
    "post_induction_refresher",
    "dv_watchlist_automation",
]
PopulationId = Literal["overall", "cohort", "not_in_cohort"]
FloorState = Literal["ok", "n_too_low", "awaiting_outcome", "no_wave", "no_comparator"]

COHORT_TYPE_LABEL: dict[str, str] = {
    "hematoma": "Hematoma",
    "painful_prick_vpp": "Painful prick",
    "paediatric": "Pediatric",
    "difficult_vein": "Difficult vein",
    "geriatric": "Geriatric",
    "post_induction_refresher": "Refresher",
    "dv_watchlist_automation": "DV watchlist automation",
}

# cohort_type → (defect predicate, denominator predicate, metric id) over order_fact f.
# Hematoma numerator is the fact's is_hematoma (Customer VOC ingest, R54/R55).
_DEFECT_SQL: dict[str, tuple[str, str, str]] = {
    # Both halves restricted to WIRE-COVERED rows (src/lib/wbr_metrics/wire.py).
    # This screen is the hematoma before/after screen, and it used to count
    # is_hematoma over EVERY row in the cohort window — asserting the rows MEA-4
    # cannot yet speak for as non-hematomas, so a cohort's "after" rate fell purely
    # because the newest rows are not wired yet. That reads as the intervention
    # working. Shared with the grid, the record, the scorecard and the report.
    "hematoma": (hematoma_defect_predicate("f"), covered_row_predicate("f"), "hematoma-per-1000"),
    "painful_prick_vpp": ("f.is_painful", "TRUE", "vpp-per-1000"),
    "post_induction_refresher": ("f.is_painful", "TRUE", "vpp-per-1000"),
    "paediatric": ("f.is_painful AND f.is_paediatric IS TRUE", "f.is_paediatric IS TRUE", "vpp-per-1000"),
    "geriatric": ("f.is_painful AND f.is_geriatric IS TRUE", "f.is_geriatric IS TRUE", "vpp-per-1000"),
    "difficult_vein": ("f.is_dv_reschedule IS TRUE", "TRUE", "dv-reschedules"),
}

WAVE_AWAITING_OUTCOME = 2180
WAVE_PURGED = 2170
MEMBER_ACTIVE = 2220
MEMBER_INACTIVE_COMPARATOR = 2230  # shared lld R-14 — the natural comparator
MEMBER_ARCHIVED = 2250
INTERVENTION_ACTIVE = 2320

EXPORT_CAP = 20_000

# --------------------------------------------------------------------------- #
# Wire types (lld §2, verbatim names)                                           #
# --------------------------------------------------------------------------- #


class ScopeInfo(BaseModel):
    kind: Literal["national", "city", "hmo"]
    city_code: Optional[str] = None
    hub_ids: Optional[list[int]] = None
    hmo_specialist_id: Optional[int] = None


class TestExcluded(BaseModel):
    specialist: Optional[int] = None
    hubs: Optional[int] = None


class Envelope(BaseModel):
    as_of: Optional[datetime]
    provisional: bool
    scope: ScopeInfo
    test_excluded: TestExcluded
    period: Optional[dict[str, Any]] = None
    wire_state: Optional[dict[str, str]] = None


class SentenceSlots(BaseModel):
    scope_label: str
    cohort_type_label: str
    wave_no: Optional[int]
    cohort_n: Optional[int]
    cohort_before_rate: Optional[float]
    cohort_after_rate: Optional[float]
    recurrence_k: Optional[int]
    recurrence_n: Optional[int]
    overall_before_rate: Optional[float]
    overall_after_rate: Optional[float]
    never_trained_n: Optional[int]
    never_trained_before_rate: Optional[float]
    never_trained_after_rate: Optional[float]
    comparator_n: Optional[int]
    comparator_before_rate: Optional[float]
    comparator_after_rate: Optional[float]
    floor_state: Literal["ok", "n_too_low", "awaiting_outcome", "no_wave"]
    city_member_n: Optional[int]
    window_weeks: int
    period_label: str


class PopulationRow(BaseModel):
    population: PopulationId
    label: str
    n_specialists: Optional[int]
    before_rate_per_1000: Optional[float]
    after_rate_per_1000: Optional[float]
    change_pct: Optional[float]
    before_numerator: Optional[int]
    before_denominator: Optional[int]
    after_numerator: Optional[int]
    after_denominator: Optional[int]
    floor_state: Literal["ok", "n_too_low", "awaiting_outcome", "no_comparator"]
    change_band: Literal["improved", "worsened", "flat", "suppressed"]
    drill_before: Optional[str]
    drill_after: Optional[str]


class RecurrenceStat(BaseModel):
    k: Optional[int]
    n: Optional[int]
    pct: Optional[float]
    floor_state: Literal["ok", "n_too_low", "awaiting_outcome"]


class ComparatorMeta(BaseModel):
    kind: Literal["natural", "none"]
    rule: str
    note: str
    hold_out: Literal[False] = False  # R36 — exists only to make the absence load-bearing


class SiblingWave(BaseModel):
    wave_id: int
    wave_no: int
    state_code: int
    trained_on: Optional[date]


class EffectVerdictResponse(Envelope):
    cohort_type: CohortTypeCode
    wave_id: Optional[int]
    wave_no: Optional[int]
    wave_state_code: Optional[int]
    trained_on: Optional[date]
    window_weeks: int
    window_label: str
    attribution_line: str
    limitation_line: str
    sentence_slots: SentenceSlots
    populations: list[PopulationRow]
    recurrence: RecurrenceStat
    comparator: ComparatorMeta
    metric_id: str
    sibling_wave_ids: list[int]
    sibling_waves: list[SiblingWave]
    late_joiners_excluded_n: Optional[int]  # R-6 LOCKED — stated, never silently dropped
    degraded: Optional[dict[str, Any]]


class EffectMemberRow(BaseModel):
    specialist_id: int
    emp_id: Optional[str]
    name: Optional[str]
    hub_name: Optional[str]
    city_code: Optional[str]
    member_state_code: Optional[int]
    baseline_rate: Optional[float]
    baseline_n: Optional[int]
    outcome_rate: Optional[float]
    outcome_n: Optional[int]
    recurred: Optional[bool]
    had_any_intervention_in_window: bool
    nomination_source: Optional[str]
    late_joiner_excluded: bool = False  # R-6


class EffectPopulationRows(Envelope):
    population: PopulationId
    total: int
    rows: list[EffectMemberRow]
    next_cursor: Optional[str]
    nom1_payload: Optional[dict[str, Any]]


class WaterfallSegment(BaseModel):
    population: PopulationId
    contribution_to_overall_delta: Optional[float]
    before_share_pct: Optional[float]
    after_share_pct: Optional[float]
    floor_state: Literal["ok", "n_too_low", "suppressed"]


class EffectWaterfallResponse(Envelope):
    segments: list[WaterfallSegment]
    caption: str


class InductionCell(BaseModel):
    joining_month: date
    months_since_joining: Literal[1, 2, 3]
    rate_per_1000: Optional[float]
    n: Optional[int]
    provisional: bool
    floor_state: Literal["ok", "n_too_low", "provisional_empty"]


class EffectInductionResponse(Envelope):
    certified_filter: Literal["all", "yes", "no"]
    stream_note: str
    cells: list[InductionCell]
    joining_months: list[date]
    metric_id: Literal["induction-cohort-curve"]


class DvWindowRates(BaseModel):
    pre_30d: Optional[int]
    post_30d: Optional[int]
    post_31_60d: Optional[int]


class DvRow(BaseModel):
    population: Literal["known", "new", "overall"]
    counts: DvWindowRates


class EffectDvAutomationResponse(Envelope):
    rows: list[DvRow]
    sentence_slots: dict[str, Any]
    locked_mock_ok: Literal[False] = False  # production path — never True
    blocked_on: list[str]


class HmoRankedRow(BaseModel):
    city: Optional[str]
    hmo_specialist_id: Optional[int]
    hmo_name: Optional[str]
    completed_orders: int
    performance: Optional[float]  # vpp-per-1000 lead rate; null below floor
    performance_ci_lower: Optional[float]
    discipline: Optional[float]  # grooming-violations per 1000 (the wired leg)
    learning: Optional[float]  # blocked_pending_probe → always null
    gap: Optional[float]  # undefined by V2-SCORECARD C4b (not on disk) → null
    floor_state: Literal["ok", "n_too_low"]


class EffectHmoRankedResponse(Envelope):
    duty_columns: list[str]
    rows: list[HmoRankedRow]
    learning_state: Literal["live", "blocked_pending_probe", "not_attributable"]
    sort_note: str
    blocked_on: list[str]


class ExportLogRequest(BaseModel):
    kind: Literal["png"]
    view: str
    scope: str
    cohort_type: Optional[str] = None
    wave_id: Optional[int] = None
    window_weeks: Optional[int] = None


# --------------------------------------------------------------------------- #
# Substrate gates + envelope                                                    #
# --------------------------------------------------------------------------- #


async def _gate_fact(conn: Any) -> None:
    if await conn.fetchval("SELECT to_regclass('specialist_wbr.order_fact')") is None:
        raise HTTPException(status_code=503, detail=FACT_ABSENT_DETAIL)


async def _gate_cohort(conn: Any) -> None:
    for t in ("specialist_wbr.cohort", "specialist_wbr.cohort_wave", "specialist_wbr.cohort_member"):
        if await conn.fetchval(f"SELECT to_regclass('{t}')") is None:
            raise HTTPException(status_code=503, detail=COHORT_ABSENT_DETAIL)


class _Scope:
    def __init__(self, raw: str):
        raw = (raw or "national").strip()
        self.raw = raw
        self.city: Optional[str] = None
        self.hmo: Optional[int] = None
        if raw.lower() == "national":
            self.kind = "national"
        elif raw.lower().startswith("hmo:"):
            try:
                self.hmo = int(raw.split(":", 1)[1])
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="scope: hmo:{specialist_id} needs an integer") from exc
            self.kind = "hmo"
        else:
            self.kind = "city"
            self.city = raw.upper()

    def label(self) -> str:
        if self.kind == "national":
            return "National scope"
        if self.kind == "city":
            return f"{self.raw} scope"
        return "Your hubs scope"

    def info(self) -> ScopeInfo:
        return ScopeInfo(kind=self.kind, city_code=self.city, hmo_specialist_id=self.hmo)  # type: ignore[arg-type]


async def _envelope(conn: Any, scope: _Scope, period_end: Optional[date]) -> dict[str, Any]:
    row = None
    if await conn.fetchval("SELECT to_regclass('specialist_wbr.build_run')") is not None:
        row = await conn.fetchrow(
            """
            SELECT ended_at, reconciliation_result
              FROM specialist_wbr.build_run
             WHERE status = 'succeeded'
             ORDER BY ended_at DESC NULLS LAST
             LIMIT 1
            """
        )
    as_of = row["ended_at"] if row else None
    excl: dict[str, Any] = {}
    if row and row["reconciliation_result"]:
        rr = row["reconciliation_result"]
        if isinstance(rr, str):
            try:
                rr = json.loads(rr)
            except ValueError:
                rr = {}
        excl = (rr or {}).get("test_excluded") or {}
    provisional = False
    if period_end is not None:
        ref = as_of.date() if as_of else datetime.now(timezone.utc).date()
        provisional = period_end >= ref - timedelta(days=7)
    wire = await conn.fetchrow(
        """
        SELECT EXISTS (SELECT 1 FROM specialist_wbr.order_fact WHERE hematoma_wire_state = 'live') AS hem,
               EXISTS (SELECT 1 FROM specialist_wbr.order_fact WHERE dv_wire_state = 'live') AS dv,
               EXISTS (SELECT 1 FROM specialist_wbr.order_fact WHERE dv_resch_wire_state = 'live') AS resch
        """
    )
    return {
        "as_of": as_of,
        "provisional": provisional,
        "scope": scope.info(),
        "test_excluded": TestExcluded(specialist=excl.get("specialist"), hubs=excl.get("hubs")),
        "wire_state": {
            "hematoma": "live" if wire and wire["hem"] else "needs_live_wire",
            "difficult_vein": "live" if wire and wire["dv"] else "needs_live_wire",
            "reschedule_reason": "live" if wire and wire["resch"] else "needs_live_wire",
        },
    }


# --------------------------------------------------------------------------- #
# _effect_base — one WHERE / window builder shared by verdict · waterfall ·     #
# population rows · CSV (lld §4)                                                #
# --------------------------------------------------------------------------- #


def _rate(num: Optional[int], den: Optional[int]) -> Optional[float]:
    if num is None or den is None or den <= 0:
        return None
    return round(num / den * 1000.0, 1)


def _check_cohort_type_for_verdict(cohort_type: str) -> None:
    if cohort_type == "dv_watchlist_automation":
        raise HTTPException(
            status_code=422,
            detail="cohort_type=dv_watchlist_automation is served by GET /v1/effect/dv-automation",
        )


class _Base:
    """Resolved wave + aggregates for one (scope, cohort_type, wave, window)."""

    def __init__(self) -> None:
        self.wave: Optional[dict[str, Any]] = None
        self.agg: dict[tuple[str, bool], dict[str, int]] = {}
        self.members: dict[str, Any] = {}
        self.siblings: list[dict[str, Any]] = []
        self.late_joiners_n: Optional[int] = None
        self.city_member_n: Optional[int] = None

    @property
    def wave_id(self) -> Optional[int]:
        return self.wave["wave_id"] if self.wave else None

    @property
    def selection_rule(self) -> str:
        return (self.wave or {}).get("selection_rule") or ""

    @property
    def trained_on(self) -> Optional[date]:
        return (self.wave or {}).get("trained_on")


async def _resolve_wave(conn: Any, cohort_type: str, wave_id: Optional[int]) -> tuple[Optional[dict], list[dict]]:
    siblings = await conn.fetch(
        """
        SELECT w.wave_id, w.wave_no, w.state_code, w.trained_on
          FROM specialist_wbr.cohort_wave w
          JOIN specialist_wbr.cohort c ON c.cohort_id = w.cohort_id
         WHERE c.cohort_type = $1 AND w.state_code <> $2
         ORDER BY w.wave_no
        """,
        cohort_type,
        WAVE_PURGED,
    )
    siblings = [dict(r) for r in siblings]
    wave = await conn.fetchrow(
        """
        SELECT w.wave_id, w.cohort_id, w.wave_no, w.trained_on, w.selection_rule,
               w.baseline_window, w.outcome_window, w.state_code, w.closed_at,
               c.cohort_type, c.metric_id
          FROM specialist_wbr.cohort_wave w
          JOIN specialist_wbr.cohort c ON c.cohort_id = w.cohort_id
         WHERE c.cohort_type = $1
           AND w.state_code <> $2
           AND ($3::bigint IS NULL OR w.wave_id = $3)
         ORDER BY (w.trained_on IS NULL), w.trained_on DESC NULLS LAST, w.wave_no DESC
         LIMIT 1
        """,
        cohort_type,
        WAVE_PURGED,
        wave_id,
    )
    if wave_id is not None and wave is None:
        raise HTTPException(status_code=422, detail=f"wave_id={wave_id} not found for cohort_type={cohort_type}")
    return (dict(wave) if wave else None), siblings


_POP_UNION = """
  SELECT 'overall' AS pop, x.* FROM facts x
  UNION ALL SELECT 'cohort', x.* FROM facts x WHERE x.in_cohort
  UNION ALL SELECT 'not_in_cohort', x.* FROM facts x WHERE x.in_comparator
  UNION ALL SELECT 'never_trained', x.* FROM facts x WHERE x.never_trained
"""


def _facts_cte(defect_sql: str, denom_sql: str) -> str:
    # $1 wave_id · $2 trained_on · $3 window_weeks · $4 city · $5 hmo · $6 baseline_window · $7 outcome_window
    return f"""
WITH members AS (
  SELECT m.specialist_id, m.joined_at, m.left_at,
         (m.joined_at > (($2::date - $6::interval)::timestamptz)) AS late_joiner   -- R-6 LOCKED
    FROM specialist_wbr.cohort_member m
   WHERE m.wave_id = $1 AND m.state_code IN ({MEMBER_ACTIVE}, {MEMBER_ARCHIVED})
),
comparator AS (
  -- R36 natural comparator: not-selected ({MEMBER_INACTIVE_COMPARATOR}) under the same rule,
  -- no Active intervention of any type in the window (2330/2360 do not disqualify)
  SELECT m.specialist_id
    FROM specialist_wbr.cohort_member m
   WHERE m.wave_id = $1 AND m.state_code = {MEMBER_INACTIVE_COMPARATOR}
     AND NOT EXISTS (
       SELECT 1 FROM specialist_wbr.intervention i
        WHERE i.specialist_id = m.specialist_id AND i.state_code = {INTERVENTION_ACTIVE}
          AND i.occurred_on >= $2::date - $6::interval
          AND i.occurred_on <  $2::date + $7::interval)
),
facts AS (
  SELECT f.specialist_id, f.task_status,
         ({defect_sql}) AS defect,
         ({denom_sql}) AS denom_ok,
         (f.e_date < $2::date) AS is_before,
         EXISTS (SELECT 1 FROM members m
                  WHERE m.specialist_id = f.specialist_id AND NOT m.late_joiner
                    AND f.e_date::timestamptz >= m.joined_at
                    AND f.e_date::timestamptz <  COALESCE(m.left_at, 'infinity'::timestamptz)
                ) AS in_cohort,                       -- in_cohort_at_event_time (R-5), never current membership
         EXISTS (SELECT 1 FROM comparator c WHERE c.specialist_id = f.specialist_id) AS in_comparator,
         NOT EXISTS (SELECT 1 FROM specialist_wbr.intervention i
                      WHERE i.specialist_id = f.specialist_id AND i.state_code = {INTERVENTION_ACTIVE}
                        AND i.occurred_on < $2::date + make_interval(weeks => $3)) AS never_trained
    FROM specialist_wbr.order_fact f
   WHERE f.e_date >= $2::date - make_interval(weeks => $3)
     AND f.e_date <  $2::date + make_interval(weeks => $3)
     AND ($4::text IS NULL OR f.city = $4)
     AND ($5::bigint IS NULL OR f.hmo_specialist_id = $5)
)
"""


async def _effect_base(
    conn: Any,
    scope: _Scope,
    cohort_type: str,
    wave_id: Optional[int],
    window_weeks: int,
) -> _Base:
    _check_cohort_type_for_verdict(cohort_type)
    if window_weeks < 1 or window_weeks > 52:
        raise HTTPException(status_code=422, detail="window_weeks must be between 1 and 52")
    await _gate_fact(conn)
    await _gate_cohort(conn)
    base = _Base()
    base.wave, base.siblings = await _resolve_wave(conn, cohort_type, wave_id)
    if base.wave is None or base.wave["trained_on"] is None or base.wave["state_code"] == WAVE_AWAITING_OUTCOME:
        return base  # no_wave / awaiting_outcome — nothing is aggregated (REM-5)
    defect_sql, denom_sql, _ = _DEFECT_SQL[cohort_type]
    params = (
        base.wave["wave_id"],
        base.wave["trained_on"],
        window_weeks,
        scope.city,
        scope.hmo,
        base.wave["baseline_window"],
        base.wave["outcome_window"],
    )
    rows = await conn.fetch(
        _facts_cte(defect_sql, denom_sql)
        + f"""
SELECT pop, is_before,
       COUNT(*) FILTER (WHERE task_status = 3 AND denom_ok)              AS completed,
       COUNT(*) FILTER (WHERE task_status = 3 AND denom_ok AND defect)   AS defects,
       COUNT(DISTINCT specialist_id) FILTER (WHERE task_status = 3)          AS n_specialists
  FROM ({_POP_UNION}) p
 GROUP BY pop, is_before
""",
        *params,
    )
    for r in rows:
        base.agg[(r["pop"], bool(r["is_before"]))] = {
            "completed": int(r["completed"] or 0),
            "defects": int(r["defects"] or 0),
            "n_specialists": int(r["n_specialists"] or 0),
        }
    mem = await conn.fetchrow(
        _facts_cte(defect_sql, denom_sql)
        + """
, per_member AS (
  SELECT m.specialist_id, m.late_joiner,
         (SELECT COUNT(*) FROM facts f WHERE f.specialist_id = m.specialist_id AND NOT f.is_before AND f.task_status = 3 AND f.denom_ok) AS post_completed,
         (SELECT COUNT(*) FROM facts f WHERE f.specialist_id = m.specialist_id AND NOT f.is_before AND f.task_status = 3 AND f.denom_ok AND f.defect) AS post_defects,
         (SELECT COUNT(*) FROM facts f WHERE f.specialist_id = m.specialist_id AND f.task_status = 3) AS any_in_scope
    FROM members m)
SELECT COUNT(*) FILTER (WHERE NOT late_joiner)                                   AS n_members,
       COUNT(*) FILTER (WHERE late_joiner)                                       AS late_n,
       COUNT(*) FILTER (WHERE NOT late_joiner AND post_completed > 0)            AS measured_n,
       COUNT(*) FILTER (WHERE NOT late_joiner AND post_defects > 0)              AS recurred_k,
       COUNT(*) FILTER (WHERE any_in_scope > 0)                                  AS in_scope_n,
       (SELECT COUNT(*) FROM comparator)                                         AS comparator_n
  FROM per_member
""",
        *params,
    )
    base.members = dict(mem) if mem else {}
    base.late_joiners_n = int(base.members.get("late_n") or 0)
    if scope.kind != "national":
        base.city_member_n = int(base.members.get("in_scope_n") or 0)
    return base


def _population_rows(base: _Base, comparator_none: bool) -> tuple[list[PopulationRow], dict[str, dict[str, Any]]]:
    """Three wire populations (order fixed) + the never_trained slot bundle."""

    def one(pop: str, label: str, floor_override: Optional[str] = None) -> PopulationRow:
        b = base.agg.get((pop, True), {"completed": 0, "defects": 0, "n_specialists": 0})
        a = base.agg.get((pop, False), {"completed": 0, "defects": 0, "n_specialists": 0})
        n_specialists = max(b["n_specialists"], a["n_specialists"]) if (b["n_specialists"] or a["n_specialists"]) else 0
        floor: str = floor_override or (
            "ok" if (b["completed"] >= _LOW_N_DRAWS and a["completed"] >= _LOW_N_DRAWS) else "n_too_low"
        )
        if floor == "ok":
            br, ar = _rate(b["defects"], b["completed"]), _rate(a["defects"], a["completed"])
            change_pct = round((ar - br) / br * 100.0, 1) if (br and ar is not None and br > 0) else None
            band = (
                "improved"
                if (ar is not None and br is not None and ar < br)
                else ("worsened" if (ar is not None and br is not None and ar > br) else "flat")
            )
        else:
            br = ar = change_pct = None
            band = "suppressed"
        return PopulationRow(
            population=pop if pop != "never_trained" else "overall",  # never_trained is not a wire population
            label=label,
            n_specialists=n_specialists if floor != "no_comparator" else None,
            before_rate_per_1000=br,
            after_rate_per_1000=ar,
            change_pct=change_pct,
            before_numerator=b["defects"] if floor != "no_comparator" else None,
            before_denominator=b["completed"] if floor != "no_comparator" else None,
            after_numerator=a["defects"] if floor != "no_comparator" else None,
            after_denominator=a["completed"] if floor != "no_comparator" else None,
            floor_state=floor,  # type: ignore[arg-type]
            change_band=band,  # type: ignore[arg-type]
            drill_before=None,  # V2-RAW drillToRows token (INV-1) — not built; never a hand-built href
            drill_after=None,
        )

    overall = one("overall", "Overall")
    cohort_n = int(base.members.get("n_members") or 0)
    cohort = one("cohort", f"Cohort (n={cohort_n})")
    if comparator_none:
        comp = one("not_in_cohort", NO_COMPARATOR_LABEL, floor_override="no_comparator")
    else:
        comp = one("not_in_cohort", f"Not in cohort (n={int(base.members.get('comparator_n') or 0)})")
    nt = one("never_trained", "Never trained")
    never_trained = {
        "n": nt.n_specialists,
        "before": nt.before_rate_per_1000,
        "after": nt.after_rate_per_1000,
        "row": nt,
    }
    return [overall, cohort, comp], {"never_trained": never_trained}


def _empty_populations(floor: str) -> list[PopulationRow]:
    def row(pop: str, label: str, fs: str) -> PopulationRow:
        return PopulationRow(
            population=pop,  # type: ignore[arg-type]
            label=label,
            n_specialists=None,
            before_rate_per_1000=None,
            after_rate_per_1000=None,
            change_pct=None,
            before_numerator=None,
            before_denominator=None,
            after_numerator=None,
            after_denominator=None,
            floor_state=fs,  # type: ignore[arg-type]
            change_band="suppressed",
            drill_before=None,
            drill_after=None,
        )

    fs = "awaiting_outcome" if floor == "awaiting_outcome" else "n_too_low"
    return [
        row("overall", "Overall", fs),
        row("cohort", "Cohort", fs),
        row("not_in_cohort", NO_COMPARATOR_LABEL, "no_comparator"),
    ]


# --------------------------------------------------------------------------- #
# GET /verdict (C2a)                                                            #
# --------------------------------------------------------------------------- #


@router.get("/verdict", response_model=EffectVerdictResponse, summary="Three-population verdict")
async def get_verdict(
    scope: str = Query("national"),
    cohort_type: CohortTypeCode = Query(...),
    wave_id: Optional[int] = None,
    window_weeks: int = 12,
    conn: Any = Depends(get_db),
) -> EffectVerdictResponse:
    sc = _Scope(scope)
    base = await _effect_base(conn, sc, cohort_type, wave_id, window_weeks)
    trained_on = base.trained_on
    period_end = (trained_on + timedelta(weeks=window_weeks)) if trained_on else None
    env = await _envelope(conn, sc, period_end)
    metric_id = (base.wave or {}).get("metric_id") or _DEFECT_SQL[cohort_type][2]
    label = COHORT_TYPE_LABEL[cohort_type]
    window_label = f"Window {window_weeks} weeks before and after training{' (default)' if window_weeks == 12 else ''}"
    period_label = (
        f"{(trained_on - timedelta(weeks=window_weeks)).isoformat()} → {period_end.isoformat()}"  # type: ignore[union-attr]
        if trained_on and period_end
        else "—"
    )
    siblings = [SiblingWave(**s) for s in base.siblings]

    if base.wave is None or trained_on is None or base.wave["state_code"] == WAVE_AWAITING_OUTCOME:
        floor = "awaiting_outcome" if (base.wave and base.wave["state_code"] == WAVE_AWAITING_OUTCOME) else "no_wave"
        slots = SentenceSlots(
            scope_label=sc.label(),
            cohort_type_label=label,
            wave_no=(base.wave or {}).get("wave_no"),
            cohort_n=None,
            cohort_before_rate=None,
            cohort_after_rate=None,
            recurrence_k=None,
            recurrence_n=None,
            overall_before_rate=None,
            overall_after_rate=None,
            never_trained_n=None,
            never_trained_before_rate=None,
            never_trained_after_rate=None,
            comparator_n=None,
            comparator_before_rate=None,
            comparator_after_rate=None,
            floor_state=floor,  # type: ignore[arg-type]
            city_member_n=None,
            window_weeks=window_weeks,
            period_label=period_label,
        )
        return EffectVerdictResponse(
            **env,
            cohort_type=cohort_type,
            wave_id=base.wave_id,
            wave_no=(base.wave or {}).get("wave_no"),
            wave_state_code=(base.wave or {}).get("state_code"),
            trained_on=trained_on,
            window_weeks=window_weeks,
            window_label=window_label,
            attribution_line=ATTRIBUTION_LINE,
            limitation_line=LIMITATION_LINE,
            sentence_slots=slots,
            populations=_empty_populations(floor),
            recurrence=RecurrenceStat(
                k=None, n=None, pct=None, floor_state="awaiting_outcome" if floor == "awaiting_outcome" else "n_too_low"
            ),
            comparator=ComparatorMeta(kind="none", rule=base.selection_rule, note=LIMITATION_LINE),
            metric_id=metric_id,
            sibling_wave_ids=[s.wave_id for s in siblings],
            sibling_waves=siblings,
            late_joiners_excluded_n=None,
            degraded={"reason": "no closed wave for this cohort type — waves are created and closed on #waves"}
            if floor == "no_wave"
            else {"reason": "wave 2180 awaiting outcome window — verdict withheld (REM-5)"},
        )

    comparator_none = int(base.members.get("comparator_n") or 0) == 0
    pops, extra = _population_rows(base, comparator_none)
    overall, cohort, comp = pops
    nt = extra["never_trained"]
    measured_n = int(base.members.get("measured_n") or 0)
    post_completed_cohort = base.agg.get(("cohort", False), {}).get("completed", 0)
    rec_floor = "ok" if post_completed_cohort >= _LOW_N_DRAWS else "n_too_low"
    recurred_k = int(base.members.get("recurred_k") or 0)
    recurrence = RecurrenceStat(
        k=recurred_k,
        n=measured_n,
        pct=round(recurred_k / measured_n * 100.0, 1) if (rec_floor == "ok" and measured_n > 0) else None,
        floor_state=rec_floor,  # type: ignore[arg-type]
    )
    verdict_floor = "ok" if cohort.floor_state == "ok" else "n_too_low"
    slots = SentenceSlots(
        scope_label=sc.label(),
        cohort_type_label=label,
        wave_no=base.wave["wave_no"],
        cohort_n=int(base.members.get("n_members") or 0),
        cohort_before_rate=cohort.before_rate_per_1000,
        cohort_after_rate=cohort.after_rate_per_1000,
        recurrence_k=recurrence.k if rec_floor == "ok" else None,
        recurrence_n=recurrence.n if rec_floor == "ok" else None,
        overall_before_rate=overall.before_rate_per_1000,
        overall_after_rate=overall.after_rate_per_1000,
        never_trained_n=nt["n"],
        never_trained_before_rate=nt["before"],
        never_trained_after_rate=nt["after"],
        comparator_n=None if comparator_none else comp.n_specialists,
        comparator_before_rate=comp.before_rate_per_1000,
        comparator_after_rate=comp.after_rate_per_1000,
        floor_state=verdict_floor,  # type: ignore[arg-type]
        city_member_n=base.city_member_n if (verdict_floor == "n_too_low" and sc.kind != "national") else None,
        window_weeks=window_weeks,
        period_label=period_label,
    )
    return EffectVerdictResponse(
        **env,
        cohort_type=cohort_type,
        wave_id=base.wave_id,
        wave_no=base.wave["wave_no"],
        wave_state_code=base.wave["state_code"],
        trained_on=trained_on,
        window_weeks=window_weeks,
        window_label=window_label,
        attribution_line=ATTRIBUTION_LINE,
        limitation_line=LIMITATION_LINE,
        sentence_slots=slots,
        populations=pops,
        recurrence=recurrence,
        comparator=ComparatorMeta(
            kind="none" if comparator_none else "natural",
            rule=base.selection_rule,
            note=LIMITATION_LINE,
        ),
        metric_id=metric_id,
        sibling_wave_ids=[s.wave_id for s in siblings],
        sibling_waves=siblings,
        late_joiners_excluded_n=base.late_joiners_n,
        degraded=None,
    )


# --------------------------------------------------------------------------- #
# GET /population/rows (C3)                                                     #
# --------------------------------------------------------------------------- #


async def _member_rows(
    conn: Any, base: _Base, scope: _Scope, cohort_type: str, window_weeks: int, population: str, limit: int, offset: int
) -> tuple[list[EffectMemberRow], int]:
    if base.wave is None or base.trained_on is None:
        return [], 0
    defect_sql, denom_sql, _ = _DEFECT_SQL[cohort_type]
    params = (
        base.wave["wave_id"],
        base.wave["trained_on"],
        window_weeks,
        scope.city,
        scope.hmo,
        base.wave["baseline_window"],
        base.wave["outcome_window"],
    )
    if population == "overall":
        pick = "SELECT DISTINCT f.specialist_id, NULL::int AS member_state_code, NULL::text AS nomination_source, FALSE AS late_joiner FROM facts f"
    elif population == "cohort":
        pick = f"""SELECT m.specialist_id, m.state_code AS member_state_code, m.nomination_source, mm.late_joiner
                     FROM specialist_wbr.cohort_member m JOIN members mm ON mm.specialist_id = m.specialist_id
                    WHERE m.wave_id = $1 AND m.state_code IN ({MEMBER_ACTIVE}, {MEMBER_ARCHIVED})"""
    else:
        pick = f"""SELECT m.specialist_id, m.state_code AS member_state_code, m.nomination_source, FALSE AS late_joiner
                     FROM specialist_wbr.cohort_member m JOIN comparator c ON c.specialist_id = m.specialist_id
                    WHERE m.wave_id = $1 AND m.state_code = {MEMBER_INACTIVE_COMPARATOR}"""
    rows = await conn.fetch(
        _facts_cte(defect_sql, denom_sql)
        + f"""
, pick AS ({pick})
SELECT p.specialist_id, p.member_state_code, p.nomination_source, p.late_joiner,
       em.emp_id, em.name_canonical AS name, em.hub_name, em.city_code,
       (SELECT COUNT(*) FROM facts f WHERE f.specialist_id = p.specialist_id AND f.is_before AND f.task_status = 3 AND f.denom_ok) AS baseline_n,
       (SELECT COUNT(*) FROM facts f WHERE f.specialist_id = p.specialist_id AND f.is_before AND f.task_status = 3 AND f.denom_ok AND f.defect) AS baseline_defects,
       (SELECT COUNT(*) FROM facts f WHERE f.specialist_id = p.specialist_id AND NOT f.is_before AND f.task_status = 3 AND f.denom_ok) AS outcome_n,
       (SELECT COUNT(*) FROM facts f WHERE f.specialist_id = p.specialist_id AND NOT f.is_before AND f.task_status = 3 AND f.denom_ok AND f.defect) AS outcome_defects,
       EXISTS (SELECT 1 FROM specialist_wbr.intervention i WHERE i.specialist_id = p.specialist_id AND i.state_code = {INTERVENTION_ACTIVE}
                 AND i.occurred_on >= $2::date - $6::interval AND i.occurred_on < $2::date + $7::interval) AS had_any_intervention_in_window,
       COUNT(*) OVER () AS total
  FROM pick p
  LEFT JOIN specialist.master em ON em.specialist_id = p.specialist_id
 ORDER BY p.specialist_id
 LIMIT $8 OFFSET $9
""",
        *params,
        limit,
        offset,
    )
    out: list[EffectMemberRow] = []
    total = 0
    for r in rows:
        total = int(r["total"] or 0)
        bn, on = int(r["baseline_n"] or 0), int(r["outcome_n"] or 0)
        out.append(
            EffectMemberRow(
                specialist_id=int(r["specialist_id"]),
                emp_id=r["emp_id"],
                name=r["name"],
                hub_name=r["hub_name"],
                city_code=r["city_code"],
                member_state_code=r["member_state_code"],
                baseline_rate=_rate(int(r["baseline_defects"] or 0), bn) if bn >= _LOW_N_DRAWS else None,
                baseline_n=bn,
                outcome_rate=_rate(int(r["outcome_defects"] or 0), on) if on >= _LOW_N_DRAWS else None,
                outcome_n=on,
                recurred=(int(r["outcome_defects"] or 0) > 0) if on > 0 else None,
                had_any_intervention_in_window=bool(r["had_any_intervention_in_window"]),
                nomination_source=r["nomination_source"],
                late_joiner_excluded=bool(r["late_joiner"]),
            )
        )
    return out, total


@router.get("/population/rows", response_model=EffectPopulationRows, summary="Population member list")
async def get_population_rows(
    scope: str = Query("national"),
    cohort_type: CohortTypeCode = Query(...),
    population: PopulationId = Query(...),
    wave_id: Optional[int] = None,
    window_weeks: int = 12,
    limit: int = Query(500, ge=1, le=2000),
    cursor: Optional[str] = None,
    conn: Any = Depends(get_db),
) -> EffectPopulationRows:
    sc = _Scope(scope)
    base = await _effect_base(conn, sc, cohort_type, wave_id, window_weeks)
    offset = 0
    if cursor:
        if not cursor.isdigit():
            raise HTTPException(status_code=422, detail="cursor must be the opaque value from next_cursor")
        offset = int(cursor)
    rows, total = await _member_rows(conn, base, sc, cohort_type, window_weeks, population, limit, offset)
    period_end = (base.trained_on + timedelta(weeks=window_weeks)) if base.trained_on else None
    env = await _envelope(conn, sc, period_end)
    nom1 = None
    if population == "not_in_cohort" and rows:
        nom1 = {  # NOM-1 hand-off to V2-WAVES — never written here; no hold-out key (R36)
            "cohort_type": cohort_type,
            "source_wave_id": base.wave_id,
            "specialist_ids": [r.specialist_id for r in rows],
            "selection_rule": base.selection_rule,
        }
    next_cursor = str(offset + limit) if offset + limit < total else None
    return EffectPopulationRows(
        **env, population=population, total=total, rows=rows, next_cursor=next_cursor, nom1_payload=nom1
    )


# --------------------------------------------------------------------------- #
# GET /waterfall (C5)                                                           #
# --------------------------------------------------------------------------- #


@router.get("/waterfall", response_model=EffectWaterfallResponse, summary="Waterfall audit")
async def get_waterfall(
    scope: str = Query("national"),
    cohort_type: CohortTypeCode = Query(...),
    wave_id: Optional[int] = None,
    window_weeks: int = 12,
    conn: Any = Depends(get_db),
) -> EffectWaterfallResponse:
    sc = _Scope(scope)
    base = await _effect_base(conn, sc, cohort_type, wave_id, window_weeks)
    period_end = (base.trained_on + timedelta(weeks=window_weeks)) if base.trained_on else None
    env = await _envelope(conn, sc, period_end)
    segments: list[WaterfallSegment] = []
    ob = base.agg.get(("overall", True), {"completed": 0, "defects": 0})
    oa = base.agg.get(("overall", False), {"completed": 0, "defects": 0})
    overall_ok = base.wave is not None and ob["completed"] >= _LOW_N_DRAWS and oa["completed"] >= _LOW_N_DRAWS
    overall_delta = oa["defects"] - ob["defects"]
    for pop in ("overall", "cohort", "not_in_cohort"):
        b = base.agg.get((pop, True), {"completed": 0, "defects": 0})
        a = base.agg.get((pop, False), {"completed": 0, "defects": 0})
        ok = overall_ok and b["completed"] >= _LOW_N_DRAWS and a["completed"] >= _LOW_N_DRAWS
        if not ok:
            segments.append(
                WaterfallSegment(
                    population=pop,
                    contribution_to_overall_delta=None,
                    before_share_pct=None,
                    after_share_pct=None,
                    floor_state="suppressed" if base.wave is None else "n_too_low",
                )
            )  # type: ignore[arg-type]
            continue
        contrib = round((a["defects"] - b["defects"]) / overall_delta * 100.0, 1) if overall_delta != 0 else None
        segments.append(
            WaterfallSegment(
                population=pop,  # type: ignore[arg-type]
                contribution_to_overall_delta=contrib,
                before_share_pct=round(b["defects"] / ob["defects"] * 100.0, 1) if ob["defects"] else None,
                after_share_pct=round(a["defects"] / oa["defects"] * 100.0, 1) if oa["defects"] else None,
                floor_state="ok",
            )
        )
    return EffectWaterfallResponse(**env, segments=segments, caption=WATERFALL_CAPTION)


# --------------------------------------------------------------------------- #
# GET /induction (C6a) — joining month × M1·M2·M3 from people.employee.date_of_joining
# --------------------------------------------------------------------------- #


@router.get("/induction", response_model=EffectInductionResponse, summary="Induction grid")
async def get_induction(
    scope: str = Query("national"),
    certified_filter: Literal["all", "yes", "no"] = "all",
    joining_from: Optional[date] = None,
    joining_to: Optional[date] = None,
    conn: Any = Depends(get_db),
) -> EffectInductionResponse:
    if joining_from is not None and joining_from < date(2026, 1, 1):
        raise HTTPException(status_code=422, detail="joining_from must be >= 2026-01-01 (R5)")
    if joining_from and joining_to and joining_to < joining_from:
        raise HTTPException(status_code=422, detail="joining_to must be >= joining_from")
    sc = _Scope(scope)
    await _gate_fact(conn)
    if (
        certified_filter != "all"
        and await conn.fetchval("SELECT to_regclass('specialist_wbr.certification_due_v')") is None
    ):
        raise HTTPException(
            status_code=503,
            detail="R60 certification view not built — specialist_wbr.certification_due_v absent; apply migration 203",
        )
    # certified before first draw — either stream (R60 view carries `stream`; the filter is per person, never a blended total)
    cert_sql = ""
    if certified_filter == "yes":
        cert_sql = "AND EXISTS (SELECT 1 FROM specialist_wbr.certification_due_v cv WHERE cv.specialist_id = e.specialist_id AND cv.last_completed_at IS NOT NULL AND cv.last_completed_at::date <= fd.first_draw)"
    elif certified_filter == "no":
        cert_sql = "AND NOT EXISTS (SELECT 1 FROM specialist_wbr.certification_due_v cv WHERE cv.specialist_id = e.specialist_id AND cv.last_completed_at IS NOT NULL AND cv.last_completed_at::date <= fd.first_draw)"
    rows = await conn.fetch(
        f"""
WITH joiners AS (
  SELECT e.specialist_id, e.date_of_joining, date_trunc('month', e.date_of_joining)::date AS joining_month
    FROM people.employee e
   WHERE e.specialist_id IS NOT NULL
     AND e.date_of_joining IS NOT NULL
     AND e.date_of_joining >= DATE '2026-01-01'
     AND ($3::date IS NULL OR e.date_of_joining >= $3)
     AND ($4::date IS NULL OR e.date_of_joining <= $4)
),
first_draw AS (
  SELECT f.specialist_id, MIN(f.e_date) AS first_draw
    FROM specialist_wbr.order_fact f JOIN joiners j ON j.specialist_id = f.specialist_id
   WHERE f.task_status = 3
   GROUP BY f.specialist_id
),
kept AS (
  SELECT j.* FROM joiners j JOIN people.employee e ON e.specialist_id = j.specialist_id
    LEFT JOIN first_draw fd ON fd.specialist_id = j.specialist_id
   WHERE TRUE {cert_sql}
)
SELECT k.joining_month,
       (EXTRACT(YEAR FROM age(f.e_date, k.date_of_joining)) * 12
        + EXTRACT(MONTH FROM age(f.e_date, k.date_of_joining)) + 1)::int AS months_since_joining,
       COUNT(*) FILTER (WHERE f.task_status = 3)                 AS completed,
       COUNT(*) FILTER (WHERE f.task_status = 3 AND f.is_painful) AS painful,
       COUNT(DISTINCT k.specialist_id)                                AS n
  FROM kept k
  JOIN specialist_wbr.order_fact f ON f.specialist_id = k.specialist_id
 WHERE f.e_date >= k.date_of_joining
   AND ($1::text IS NULL OR f.city = $1)
   AND ($2::bigint IS NULL OR f.hmo_specialist_id = $2)
 GROUP BY 1, 2
HAVING (EXTRACT(YEAR FROM age(f.e_date, k.date_of_joining)) * 12
        + EXTRACT(MONTH FROM age(f.e_date, k.date_of_joining)) + 1)::int BETWEEN 1 AND 3
 ORDER BY 1, 2
""",
        sc.city,
        sc.hmo,
        joining_from,
        joining_to,
    )
    env = await _envelope(conn, sc, None)
    ref = env["as_of"].date() if env["as_of"] else datetime.now(timezone.utc).date()
    by_month: dict[date, dict[int, Any]] = {}
    for r in rows:
        by_month.setdefault(r["joining_month"], {})[int(r["months_since_joining"])] = r
    cells: list[InductionCell] = []
    months = sorted(by_month)
    for jm in months:
        for k in (1, 2, 3):
            # month k after joining is complete once the joining month + k months has fully elapsed
            month_end = (jm.replace(day=1) + timedelta(days=32 * k)).replace(day=1)
            provisional = month_end > ref
            r = by_month[jm].get(k)
            if r is None:
                cells.append(
                    InductionCell(
                        joining_month=jm,
                        months_since_joining=k,
                        rate_per_1000=None,
                        n=None,
                        provisional=provisional,
                        floor_state="provisional_empty" if provisional else "n_too_low",
                    )
                )  # type: ignore[arg-type]
                continue
            completed, painful, n = int(r["completed"] or 0), int(r["painful"] or 0), int(r["n"] or 0)
            ok = completed >= _LOW_N_DRAWS
            cells.append(
                InductionCell(
                    joining_month=jm,
                    months_since_joining=k,  # type: ignore[arg-type]
                    rate_per_1000=_rate(painful, completed) if ok else None,
                    n=n,
                    provisional=provisional,
                    floor_state="ok" if ok else "n_too_low",
                )
            )
    return EffectInductionResponse(
        **env,
        certified_filter=certified_filter,
        stream_note=INDUCTION_STREAM_NOTE,
        cells=cells,
        joining_months=months,
        metric_id="induction-cohort-curve",
    )


# --------------------------------------------------------------------------- #
# GET /dv-automation (C4) — needs_live_wire until MEA-5                          #
# --------------------------------------------------------------------------- #


@router.get("/dv-automation", response_model=EffectDvAutomationResponse, summary="DV watchlist automation tab")
async def get_dv_automation(
    scope: str = Query("national"),
    conn: Any = Depends(get_db),
) -> EffectDvAutomationResponse:
    sc = _Scope(scope)
    await _gate_fact(conn)
    env = await _envelope(conn, sc, None)
    # The automation's own log (known vs new customer, go-live date) is the MEA-5 feed.
    # Until it is wired the counts are null — never the locked R27 figures.
    blocked = ["MEA-5 difficult-vein automation log (entity 24) — known/new customer split + go-live date"]
    if await conn.fetchval("SELECT to_regclass('specialist_wbr.difficult_vein_event')") is None:
        blocked.append("specialist_wbr.difficult_vein_event (migration 207, reserved)")
    env["wire_state"] = {**(env.get("wire_state") or {}), "dv_automation": "needs_live_wire"}
    empty = DvWindowRates(pre_30d=None, post_30d=None, post_31_60d=None)
    return EffectDvAutomationResponse(
        **env,
        rows=[
            DvRow(population="known", counts=empty),
            DvRow(population="new", counts=empty),
            DvRow(population="overall", counts=empty),
        ],
        sentence_slots={},
        locked_mock_ok=False,
        blocked_on=blocked,
    )


# --------------------------------------------------------------------------- #
# GET /hmo-ranked (C7) — three duties; Learning blocked_pending_probe            #
# --------------------------------------------------------------------------- #


def _period_bounds(period_type: str, period_start: Optional[date], ref: date) -> tuple[date, date]:
    if period_start is None:
        if period_type == "week":
            this_monday = ref - timedelta(days=ref.weekday())
            period_start = this_monday - timedelta(days=7)
        else:
            first = ref.replace(day=1)
            period_start = (first - timedelta(days=1)).replace(day=1)
    if period_start < date(2026, 1, 1):
        raise HTTPException(status_code=422, detail="period_start must be >= 2026-01-01 (R5)")
    if period_type == "week":
        return period_start, period_start + timedelta(days=7)
    nxt = (period_start.replace(day=1) + timedelta(days=32)).replace(day=1)
    return period_start.replace(day=1), nxt


@router.get("/hmo-ranked", response_model=EffectHmoRankedResponse, summary="HMOs ranked on the three duties")
async def get_hmo_ranked(
    scope: str = Query("national"),
    period_type: Literal["week", "month"] = "week",
    period_start: Optional[date] = None,
    conn: Any = Depends(get_db),
) -> EffectHmoRankedResponse:
    sc = _Scope(scope)
    await _gate_fact(conn)
    env = await _envelope(conn, sc, None)
    ref = env["as_of"].date() if env["as_of"] else datetime.now(timezone.utc).date()
    since, until = _period_bounds(period_type, period_start, ref)
    env["period"] = {
        "grain": "iso_week" if period_type == "week" else "calendar_month",
        "since": since.isoformat(),
        "until": until.isoformat(),
    }
    env["provisional"] = until >= ref - timedelta(days=7)
    rows = await conn.fetch(
        """
        SELECT f.city, f.hmo_specialist_id, MAX(f.hmo_name) AS hmo_name,
               COUNT(*) FILTER (WHERE f.task_status = 3)                  AS completed,
               COUNT(*) FILTER (WHERE f.task_status = 3 AND f.is_painful) AS painful,
               SUM(f.grooming_violation_count) FILTER (WHERE f.task_status = 3) AS grooming
          FROM specialist_wbr.order_fact f
         WHERE f.e_date >= $1 AND f.e_date < $2
           AND f.hmo_specialist_id IS NOT NULL
           AND ($3::text IS NULL OR f.city = $3)
           AND ($4::bigint IS NULL OR f.hmo_specialist_id = $4)
         GROUP BY f.city, f.hmo_specialist_id
        """,
        since,
        until,
        sc.city,
        sc.hmo,
    )
    out: list[HmoRankedRow] = []
    for r in rows:
        completed, painful = int(r["completed"] or 0), int(r["painful"] or 0)
        ok = completed >= _LOW_N_DRAWS
        lo, _ = _poisson_ci_95(painful, completed) if ok else (None, None)
        out.append(
            HmoRankedRow(
                city=r["city"],
                hmo_specialist_id=r["hmo_specialist_id"],
                hmo_name=r["hmo_name"],
                completed_orders=completed,
                performance=_rate(painful, completed) if ok else None,
                performance_ci_lower=lo,
                discipline=_rate(int(r["grooming"] or 0), completed) if ok else None,
                learning=None,
                gap=None,
                floor_state="ok" if ok else "n_too_low",
            )
        )
    # Sort: worst first by the 95% Poisson CI lower bound of the Performance lead rate
    # (R30b — never raw rate); n-too-low rows are never ranked, they trail.
    out.sort(key=lambda x: (x.floor_state != "ok", -(x.performance_ci_lower or 0.0)))
    return EffectHmoRankedResponse(
        **env,
        duty_columns=["performance", "discipline", "learning"],
        rows=out,
        learning_state="blocked_pending_probe",
        sort_note="sorted by 95% Poisson CI lower bound of Performance (vpp-per-1000); gap is undefined until V2-SCORECARD C4b lands",
        blocked_on=[
            "V2-SCORECARD C4b duty generators (gap definition, Discipline reschedule/ontime legs, Learning probe)"
        ],
    )


# --------------------------------------------------------------------------- #
# GOV-1 — access_log + hardened export_log, sync psycopg via the RBAC factory    #
# --------------------------------------------------------------------------- #


def _gov1_log(
    ctx: AccessContext,
    *,
    endpoint: str,
    method: str,
    fmt: str,
    view: str,
    filters: dict[str, Any],
    row_count: Optional[int],
) -> Optional[int]:
    """One rbac.access_log row via the shared log_access (auth_gate.py) + one export_log row.
    Inserted BEFORE the first byte. Failure propagates — an export never ships unlogged."""
    with _rbac_pg_conn() as conn:
        cur = conn.cursor()
        access_id = log_access(
            cur,
            ctx=ctx,
            service="specialist_360",
            endpoint=endpoint,
            method=method,
            status_code=200,
            pii_revealed=False,
            notes=f"view={view};" + ";".join(f"{k}={v}" for k, v in filters.items()),
        )
        cur.execute(
            """
            INSERT INTO specialist_wbr.export_log
                (report_id, actor_email, resolved_tier, format, filters, row_count, pii_included, completed_at, state_code)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s, FALSE, now(), 3320)
            """,
            (f"effect-{view}", ctx.email, ctx.tier, fmt, json.dumps(filters, default=str), row_count),
        )
        conn.commit()
        return access_id


@router.post("/export-log", summary="GOV-1 audit row for a client-side PNG export")
async def post_export_log(body: ExportLogRequest, ctx: AccessContext = Depends(get_ctx)) -> dict[str, Any]:
    filters = {
        "scope": body.scope,
        "cohort_type": body.cohort_type,
        "wave_id": body.wave_id,
        "window_weeks": body.window_weeks,
    }
    access_id = _gov1_log(
        ctx, endpoint="/v1/effect/export-log", method="POST", fmt="png", view=body.view, filters=filters, row_count=None
    )
    return {"logged": True, "access_id": access_id}


# --------------------------------------------------------------------------- #
# GET /export.csv (C8a) — server-side twin of the JSON views                     #
# --------------------------------------------------------------------------- #


def _fmt(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return v


def _render_csv(header_line: str, columns: list[str], rows: list[list[Any]]) -> str:
    buf = io.StringIO()
    buf.write(header_line + "\n")
    w = csv.writer(buf)
    w.writerow(columns)
    truncated = len(rows) > EXPORT_CAP
    for r in rows[:EXPORT_CAP]:
        w.writerow([_fmt(v) for v in r])
    if truncated:
        buf.write(f"# truncated: {len(rows) - EXPORT_CAP} rows beyond the {EXPORT_CAP} cap\n")
    return buf.getvalue()


@router.get("/export.csv", summary="CSV twin per view")
async def export_csv(
    view: Literal["verdict", "population", "induction", "dv_automation", "hmo_ranked"] = Query(...),
    scope: str = Query("national"),
    cohort_type: Optional[CohortTypeCode] = None,
    wave_id: Optional[int] = None,
    window_weeks: int = 12,
    population: Optional[PopulationId] = None,
    certified_filter: Literal["all", "yes", "no"] = "all",
    joining_from: Optional[date] = None,
    joining_to: Optional[date] = None,
    period_type: Literal["week", "month"] = "week",
    period_start: Optional[date] = None,
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> StreamingResponse:
    _Scope(scope)  # Validate scope even though export branches parse it again.
    wave_no: Any = "na"
    as_of: Optional[datetime] = None
    excl = TestExcluded()
    wire_note = ""
    columns: list[str] = []
    rows: list[list[Any]] = []

    if view in ("verdict", "population"):
        if cohort_type is None:
            raise HTTPException(status_code=422, detail="cohort_type required for this view")
        if view == "population" and population is None:
            raise HTTPException(status_code=422, detail="population required when view=population")
        if view == "verdict":
            v = await get_verdict(
                scope=scope, cohort_type=cohort_type, wave_id=wave_id, window_weeks=window_weeks, conn=conn
            )
            as_of, excl, wave_no = v.as_of, v.test_excluded, v.wave_no if v.wave_no is not None else "na"
            columns = [
                "population",
                "label",
                "n_specialists",
                "before_rate_per_1000",
                "after_rate_per_1000",
                "change_pct",
                "before_numerator",
                "before_denominator",
                "after_numerator",
                "after_denominator",
                "floor_state",
                "change_band",
            ]
            rows = [
                [
                    p.population,
                    p.label,
                    p.n_specialists,
                    p.before_rate_per_1000,
                    p.after_rate_per_1000,
                    p.change_pct,
                    p.before_numerator,
                    p.before_denominator,
                    p.after_numerator,
                    p.after_denominator,
                    p.floor_state,
                    p.change_band,
                ]
                for p in v.populations
            ]
            rows.append(
                [
                    "recurrence",
                    f"{v.recurrence.k if v.recurrence.k is not None else ''} of {v.recurrence.n if v.recurrence.n is not None else ''}",
                    None,
                    None,
                    None,
                    v.recurrence.pct,
                    None,
                    None,
                    None,
                    None,
                    v.recurrence.floor_state,
                    "",
                ]
            )
            rows.append(
                [
                    "late_joiners_excluded",
                    "R-6 excluded from before/after numerator and denominator",
                    v.late_joiners_excluded_n,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    "",
                    "",
                ]
            )
        else:
            p = await get_population_rows(
                scope=scope,
                cohort_type=cohort_type,
                population=population,
                wave_id=wave_id,
                window_weeks=window_weeks,
                limit=2000,
                cursor=None,
                conn=conn,
            )  # type: ignore[arg-type]
            as_of, excl = p.as_of, p.test_excluded
            base_w = await _resolve_wave(conn, cohort_type, wave_id)
            wave_no = base_w[0]["wave_no"] if base_w[0] else "na"
            columns = [
                "specialist_id",
                "emp_id",
                "name",
                "hub_name",
                "city_code",
                "member_state_code",
                "baseline_rate",
                "baseline_n",
                "outcome_rate",
                "outcome_n",
                "recurred",
                "had_any_intervention_in_window",
                "nomination_source",
                "late_joiner_excluded",
            ]
            rows = [
                [
                    r.specialist_id,
                    r.emp_id,
                    r.name,
                    r.hub_name,
                    r.city_code,
                    r.member_state_code,
                    r.baseline_rate,
                    r.baseline_n,
                    r.outcome_rate,
                    r.outcome_n,
                    r.recurred,
                    r.had_any_intervention_in_window,
                    r.nomination_source,
                    r.late_joiner_excluded,
                ]
                for r in p.rows
            ]
            # page through the rest (cap is enforced in _render_csv)
            cur = p.next_cursor
            while cur and len(rows) <= EXPORT_CAP:
                nxt = await get_population_rows(
                    scope=scope,
                    cohort_type=cohort_type,
                    population=population,
                    wave_id=wave_id,
                    window_weeks=window_weeks,
                    limit=2000,
                    cursor=cur,
                    conn=conn,
                )  # type: ignore[arg-type]
                rows.extend(
                    [
                        [
                            r.specialist_id,
                            r.emp_id,
                            r.name,
                            r.hub_name,
                            r.city_code,
                            r.member_state_code,
                            r.baseline_rate,
                            r.baseline_n,
                            r.outcome_rate,
                            r.outcome_n,
                            r.recurred,
                            r.had_any_intervention_in_window,
                            r.nomination_source,
                            r.late_joiner_excluded,
                        ]
                        for r in nxt.rows
                    ]
                )
                cur = nxt.next_cursor
    elif view == "induction":
        i = await get_induction(
            scope=scope, certified_filter=certified_filter, joining_from=joining_from, joining_to=joining_to, conn=conn
        )
        as_of, excl = i.as_of, i.test_excluded
        columns = [
            "joining_month",
            "months_since_joining",
            "rate_per_1000",
            "n",
            "provisional",
            "floor_state",
            "certified_filter",
            "stream_note",
        ]
        rows = [
            [
                c.joining_month,
                c.months_since_joining,
                c.rate_per_1000,
                c.n,
                c.provisional,
                c.floor_state,
                i.certified_filter,
                i.stream_note,
            ]
            for c in i.cells
        ]
    elif view == "dv_automation":
        d = await get_dv_automation(scope=scope, conn=conn)
        as_of, excl = d.as_of, d.test_excluded
        wire_note = "; wire_state=needs_live_wire"
        columns = ["population", "pre_30d", "post_30d", "post_31_60d"]
        rows = [[r.population, r.counts.pre_30d, r.counts.post_30d, r.counts.post_31_60d] for r in d.rows]
    else:
        h = await get_hmo_ranked(scope=scope, period_type=period_type, period_start=period_start, conn=conn)
        as_of, excl = h.as_of, h.test_excluded
        columns = [
            "city",
            "hmo_specialist_id",
            "hmo_name",
            "completed_orders",
            "performance",
            "performance_ci_lower",
            "discipline",
            "learning",
            "gap",
            "floor_state",
            "learning_state",
        ]
        rows = [
            [
                r.city,
                r.hmo_specialist_id,
                r.hmo_name,
                r.completed_orders,
                r.performance,
                r.performance_ci_lower,
                r.discipline,
                r.learning,
                r.gap,
                r.floor_state,
                h.learning_state,
            ]
            for r in h.rows
        ]

    as_of_txt = as_of.isoformat() if as_of else "na"
    header = (
        f"# scope={scope}; window=±{window_weeks}w; cohort_type={cohort_type or 'na'}; wave={wave_no}; "
        f"as_of={as_of_txt}; test_excluded_specialists={excl.specialist if excl.specialist is not None else 'na'}; "
        f"test_excluded_hubs={excl.hubs if excl.hubs is not None else 'na'}{wire_note}"
    )
    filters = {
        "scope": scope,
        "cohort_type": cohort_type,
        "wave_id": wave_id,
        "window_weeks": window_weeks,
        "population": population,
        "certified_filter": certified_filter,
        "period_type": period_type,
        "period_start": period_start,
    }
    row_count = min(len(rows), EXPORT_CAP)
    # GOV-1 — before the first byte
    _gov1_log(
        ctx, endpoint="/v1/effect/export.csv", method="GET", fmt="csv", view=view, filters=filters, row_count=row_count
    )
    csv_text = _render_csv(header, columns, rows)
    as_of_tag = as_of.strftime("%Y%m%dT%H%M%SZ") if as_of else "na"
    filename = f"effect-{view}-{cohort_type or 'na'}-wave{wave_no}-{scope}-{as_of_tag}.csv"
    return StreamingResponse(
        iter([csv_text]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Row-Count": str(row_count),
            "Cache-Control": "no-store",
        },
    )
