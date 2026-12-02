"""Compliance-report service — C5f Amendment A (weekly manager accountability).

Serves ``GET /v1/TrainingAcademy/compliance-report``. The report names managers whose
teams are behind, so every number here is an accountability claim about a named
person: it is computed server side, in one set-based pass, over the same roster
and curriculum-reconciliation spine as the manager pivot (LLD §2).

Amendment A, in one place:

  - A1 grain is dept -> city -> manager -> course, in that order.
  - A2 each cell carries completion %, never-started % and overdue %.
    Completion alone cannot tell "started but unfinished" from "never opened",
    and carries no deadline pressure. Overdue is the figure with teeth.
  - A3 two standings keyed on (city, manager), gated at the 95% benchmark:
    below it ranks by PENDING HEADCOUNT, at-or-above by TEAM SIZE. The gate is
    what keeps one manager off both tables.
  - A5 learners with no reporting manager are excluded from every percentage
    and every ranking — nobody is accountable for a learner they do not own —
    and the excluded count is returned so the card can state it. Silent
    exclusion is the failure mode this guards.
  - A6 city spellings are normalized once, here, before grouping.

Ranking rationale, checked against production 2026-07-27 and load-bearing:
ranking the green table by learners-cleared put a manager at 24% completion
(46 cleared of 191, 145 pending) fifth in "meeting the bar", above managers at
a true 100%. Ranking the red table by percentage put n=2 and n=3 teams above
that same 145-pending team. Hence: green by team size, red by pending head.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from src.services.academy_api.deps import pg_conn
from src.services.academy_api.service.freshness_service import last_successful_module_sync_at
from src.services.academy_api.service.ladder_service import LADDER_CASE_SQL

logger = logging.getLogger(__name__)

# 4-tier per migration 177. Mirrors manager_service — a learner is "cleared"
# at completed or better. Never compare ladder names across layers by position.
_COMPLETED_LEVELS_SQL = "('expert_certified', 'completed')"

BENCHMARK_PCT = 95.0
STANDING_CAP = 10

# A6 — one canonical spelling per city, applied before any grouping.
# Probed against prod 2026-07-27: head_qtr carries Bangalore 456, Bengaluru 65,
# Banglore 2, Blr 1 alongside Gurugram 90 / GGN 1 / Gurgaon 1, Noida 65 / NOA 1,
# Hyderabad 155 / Hyderababd 1. Ungrouped, Bangalore under-reports by ~13% and
# the largest shame-list entry is understated.
CITY_ALIASES: dict[str, str] = {
    "bengaluru": "Bangalore",
    "banglore": "Bangalore",
    "blr": "Bangalore",
    "bangalore": "Bangalore",
    "ggn": "Gurugram",
    "gurgaon": "Gurugram",
    "gurugram": "Gurugram",
    "noa": "Noida",
    "noida": "Noida",
    "hyderababd": "Hyderabad",
    "hyderabad": "Hyderabad",
    "mumbai": "Mumbai",
    "pune": "Pune",
    "bhopal": "Bhopal",
}

_CITY_NORMALIZE_SQL = """CASE LOWER(TRIM(COALESCE(NULLIF(ur.head_qtr, ''), '')))
    WHEN 'bengaluru' THEN 'Bangalore'
    WHEN 'banglore' THEN 'Bangalore'
    WHEN 'blr' THEN 'Bangalore'
    WHEN 'bangalore' THEN 'Bangalore'
    WHEN 'ggn' THEN 'Gurugram'
    WHEN 'gurgaon' THEN 'Gurugram'
    WHEN 'gurugram' THEN 'Gurugram'
    WHEN 'noa' THEN 'Noida'
    WHEN 'noida' THEN 'Noida'
    WHEN 'hyderababd' THEN 'Hyderabad'
    WHEN 'hyderabad' THEN 'Hyderabad'
    WHEN '' THEN NULL
    ELSE INITCAP(TRIM(ur.head_qtr))
END"""


@dataclass(frozen=True)
class ComplianceCell:
    """One (manager, course) cell — A2 carries all three rates, never just one."""

    course_name: str
    assigned: int
    completed: int
    pending: int
    completion_pct: float
    not_started_pct: float
    overdue_pct: float


@dataclass(frozen=True)
class ComplianceTeamRow:
    """One manager team at dept -> city -> manager grain (A1)."""

    department: str
    city: str
    manager_email: str
    manager_name: str
    assigned: int
    completed: int
    pending: int
    completion_pct: float
    not_started_pct: float
    overdue_pct: float
    courses: list[ComplianceCell]


@dataclass(frozen=True)
class ComplianceReport:
    """Whole-report result. Totals exclude unattributed learners (A5)."""

    report_type: str
    period_start: date
    period_end: date
    courses_in_scope: list[str]
    assigned: int
    completed: int
    pending: int
    overall_completion_pct: float
    benchmark: float
    benchmark_met: bool
    released_at: Optional[datetime]
    due_on: Optional[date]
    needs_intervention: list[ComplianceTeamRow]
    meeting_the_bar: list[ComplianceTeamRow]
    teams: list[ComplianceTeamRow]
    excluded_learner_count: int
    last_synced_at: Optional[datetime]
    # S2 — courses with no completion window configured. Their overdue % is not
    # measurable and reads 0.0; the card must say so rather than imply nothing
    # is late. Empty list is the healthy state.
    courses_missing_window: list[str]


# The roster/curriculum spine is the manager-pivot spine (LLD §2), so the report
# and My Team can never disagree about who is on a team or what they were
# assigned. Divergence here would be an accountability bug, not a display bug.
_COMPLIANCE_SQL = f"""
WITH active_roster AS (
    SELECT DISTINCT ON (ur.employee_code)
           ur.employee_code,
           ur.mple_user_id,
           ur.designation,
           COALESCE(NULLIF(TRIM(ur.department_canonical), ''),
                    NULLIF(TRIM(ur.department), ''),
                    'Unassigned') AS department,
           {_CITY_NORMALIZE_SQL} AS city,
           LOWER(TRIM(ur.reporting_manager_id)) AS manager_email,
           ei.doj
      FROM training.user_registry ur
      -- spec 206: identity LEFT-JOINed for doj only; spine = ur.is_active (all
      -- active MPLE users, not just FieldSpecialist). doj NULL for non-FieldSpecialist is fine.
      LEFT JOIN specialist_360.identity ei
        ON ei.emp_id = ur.employee_code
       AND ei.is_deleted = FALSE
       AND ei.leaver_date IS NULL
      LEFT JOIN TrainingAcademy.learner_exclusion_list lex
        ON lex.employee_code = ur.employee_code
     WHERE lex.employee_code IS NULL
       AND ur.is_active = TRUE
       AND (ur.email IS NULL OR ur.email NOT ILIKE '%%@mple.ai')
       AND NULLIF(TRIM(ur.reporting_manager_id), '') IS NOT NULL
     ORDER BY ur.employee_code, ei.updated_at DESC NULLS LAST, ei.specialist_id DESC
), current_assignment_keys AS (
    -- Current learner/course wave, picked before curriculum reconciliation.
    SELECT DISTINCT ON (ar.employee_code, mme.training_name)
           ar.employee_code,
           ar.mple_user_id,
           ar.department,
           ar.city,
           ar.manager_email,
           ar.doj,
           mme.training_name,
           mme.assigned_at,
           mme.training_published_at
      FROM active_roster ar
      JOIN training.mple_module_event mme
        ON mme.mple_user_id = ar.mple_user_id
       AND mme.is_current_curriculum = TRUE
     WHERE (%(courses)s::text[] IS NULL OR mme.training_name = ANY(%(courses)s))
     ORDER BY ar.employee_code, mme.training_name, mme.assigned_at DESC
), reconciled_events AS (
    -- A newly-added current module with no event row stays explicitly
    -- incomplete rather than vanishing from the denominator.
    SELECT assignment.employee_code,
           assignment.department,
           assignment.city,
           assignment.manager_email,
           assignment.doj,
           assignment.training_name,
           assignment.assigned_at,
           assignment.training_published_at,
           curriculum.module_identity,
           curriculum.module_name,
           curriculum.module_type,
           COALESCE(event.completed, FALSE) AS completed,
           event.score,
           event.max_score,
           COALESCE(event.attempts, 0) AS attempts
      FROM current_assignment_keys assignment
      JOIN training.current_curriculum_module_v curriculum
        ON curriculum.training_name = assignment.training_name
      LEFT JOIN training.academy_module_event_v event
        ON event.mple_user_id = assignment.mple_user_id
       AND event.training_name = assignment.training_name
       AND event.assigned_at = assignment.assigned_at
       AND event.is_current_curriculum = TRUE
       AND event.canonical_module_identity = curriculum.module_identity
), waves AS (
    SELECT re.employee_code,
           re.department,
           re.city,
           re.manager_email,
           re.doj,
           re.training_name,
           re.assigned_at,
           MAX(re.training_published_at) AS training_published_at,
           COUNT(*) FILTER (
               WHERE re.module_type NOT IN ('assessment', 'evaluation')
           ) AS content_total,
           COUNT(*) FILTER (
               WHERE re.module_type NOT IN ('assessment', 'evaluation')
                 AND re.completed
           ) AS content_completed,
           COUNT(*) FILTER (
               WHERE re.module_type IN ('assessment', 'evaluation')
           ) AS total_assessments,
           COUNT(*) FILTER (
               WHERE re.module_type IN ('assessment', 'evaluation')
                 AND re.completed
           ) AS assessments_completed,
           -- A NULL score never earns merit: the bar is a RATIO, and a missing
           -- score must not be read as a pass.
           COUNT(*) FILTER (
               WHERE re.module_type IN ('assessment', 'evaluation')
                 AND re.score IS NOT NULL
                 AND (re.score::numeric / NULLIF(re.max_score::numeric, 0))
                     >= %(expert_certified_min)s
           ) AS expert_certified_count,
           CASE
               WHEN COUNT(*) FILTER (WHERE re.completed) = 0
                    AND COALESCE(SUM(re.attempts), 0) = 0
               THEN 0 ELSE 1
           END AS activity,
           MAX(cc.completion_window_days) AS completion_window_days,
           MAX(cc.onboarding_window_days) AS onboarding_window_days
      FROM reconciled_events re
      LEFT JOIN TrainingAcademy.course_config cc
        ON cc.course_name = re.training_name
     GROUP BY re.employee_code, re.department, re.city, re.manager_email,
              re.doj, re.training_name, re.assigned_at
), wave_levels AS (
    SELECT waves.*,
           {LADDER_CASE_SQL} AS ladder_level,
           CASE
               WHEN (assigned_at AT TIME ZONE 'Asia/Kolkata')::date = doj
                    AND onboarding_window_days IS NOT NULL
               THEN doj + onboarding_window_days
               WHEN completion_window_days IS NOT NULL
               THEN (assigned_at AT TIME ZONE 'Asia/Kolkata')::date
                    + completion_window_days
               ELSE NULL
           END AS due_date
      FROM waves
), current_levels AS (
    SELECT DISTINCT ON (employee_code, training_name)
           *
      FROM wave_levels
     ORDER BY employee_code, training_name, assigned_at DESC
)
SELECT department,
       city,
       manager_email,
       training_name,
       COUNT(*) AS assigned,
       COUNT(*) FILTER (WHERE ladder_level IN {_COMPLETED_LEVELS_SQL}) AS completed,
       COUNT(*) FILTER (WHERE activity = 0) AS never_started,
       COUNT(*) FILTER (
           WHERE ladder_level NOT IN {_COMPLETED_LEVELS_SQL}
             AND due_date IS NOT NULL
             AND due_date < (NOW() AT TIME ZONE 'Asia/Kolkata')::date
       ) AS overdue,
       MAX(training_published_at) AS training_published_at,
       MAX(due_date) AS due_date
  FROM current_levels
 GROUP BY department, city, manager_email, training_name
 ORDER BY department, city, manager_email, training_name
"""

# A5 — learners on roll but attributable to no manager. Counted with the same
# roster predicates as the report, inverted only on the manager clause, so the
# two numbers always sum to the roll.
_EXCLUDED_SQL = """
SELECT COUNT(DISTINCT ur.employee_code)
  FROM training.user_registry ur
  -- spec 206: spine = ur.is_active (all active MPLE users), not FieldSpecialist-gated.
  -- Must match the report roster predicate exactly so the two numbers sum.
  LEFT JOIN TrainingAcademy.learner_exclusion_list lex
    ON lex.employee_code = ur.employee_code
 WHERE lex.employee_code IS NULL
   AND ur.is_active = TRUE
   AND (ur.email IS NULL OR ur.email NOT ILIKE '%%@mple.ai')
   AND NULLIF(TRIM(ur.reporting_manager_id), '') IS NULL
"""

_MANAGER_NAMES_SQL = """
SELECT LOWER(TRIM(email)) AS manager_email,
       MIN(NULLIF(name, '')) AS manager_name
  FROM training.user_registry
 WHERE NULLIF(TRIM(email), '') IS NOT NULL
 GROUP BY LOWER(TRIM(email))
"""

# S2 — a course carried by live learners but absent from TrainingAcademy.course_config
# has no completion window, so every learner on it reports 0% overdue no matter
# how long it has been pending. On a card that names managers, that is a silent
# understatement of the exact people it exists to name. Surface them; never
# default the window to 30 days.
_UNCONFIGURED_COURSES_SQL = """
SELECT DISTINCT mme.training_name
  FROM training.mple_module_event mme
  LEFT JOIN TrainingAcademy.course_config cc
    ON cc.course_name = mme.training_name
 WHERE mme.is_current_curriculum = TRUE
   AND cc.course_name IS NULL
   AND (%(courses)s::text[] IS NULL OR mme.training_name = ANY(%(courses)s))
 ORDER BY 1
"""


def _pct(numerator: int, denominator: int) -> float:
    """Percent of a denominator, 1dp. A zero denominator is 0.0, never a crash."""

    if not denominator:
        return 0.0
    return round(100.0 * numerator / denominator, 1)


def normalize_city(raw: Optional[str]) -> Optional[str]:
    """Canonical city name for a raw ``head_qtr`` value (A6).

    Mirrors ``_CITY_NORMALIZE_SQL`` so Python-side callers and the SQL grouping
    can never disagree. Unknown spellings title-case through rather than being
    dropped — an unmapped city must still appear on the card.
    """

    if raw is None:
        return None
    trimmed = raw.strip()
    if not trimmed:
        return None
    return CITY_ALIASES.get(trimmed.lower(), trimmed.title())


def _build_team_rows(
    rows: list[tuple],
    manager_names: dict[str, str],
) -> list[ComplianceTeamRow]:
    """Fold (dept, city, manager, course) cells into one row per manager team."""

    grouped: dict[tuple[str, str, str], list[tuple]] = {}
    for row in rows:
        key = (row[0] or "Unassigned", row[1] or "Unknown", row[2])
        grouped.setdefault(key, []).append(row)

    teams: list[ComplianceTeamRow] = []
    for (department, city, manager_email), cells in grouped.items():
        courses = [
            ComplianceCell(
                course_name=cell[3],
                assigned=int(cell[4] or 0),
                completed=int(cell[5] or 0),
                pending=int(cell[4] or 0) - int(cell[5] or 0),
                completion_pct=_pct(int(cell[5] or 0), int(cell[4] or 0)),
                not_started_pct=_pct(int(cell[6] or 0), int(cell[4] or 0)),
                overdue_pct=_pct(int(cell[7] or 0), int(cell[4] or 0)),
            )
            for cell in cells
        ]
        assigned = sum(c.assigned for c in courses)
        completed = sum(c.completed for c in courses)
        never_started = sum(int(cell[6] or 0) for cell in cells)
        overdue = sum(int(cell[7] or 0) for cell in cells)
        teams.append(
            ComplianceTeamRow(
                department=department,
                city=city,
                manager_email=manager_email,
                manager_name=manager_names.get(manager_email, manager_email),
                assigned=assigned,
                completed=completed,
                pending=assigned - completed,
                completion_pct=_pct(completed, assigned),
                not_started_pct=_pct(never_started, assigned),
                overdue_pct=_pct(overdue, assigned),
                courses=sorted(courses, key=lambda c: c.course_name),
            )
        )

    # A1 row order: dept, then city, then worst-first inside the city.
    teams.sort(key=lambda t: (t.department, t.city, -t.pending, t.manager_name))
    return teams


def split_standings(
    teams: list[ComplianceTeamRow],
    benchmark: float = BENCHMARK_PCT,
    cap: int = STANDING_CAP,
) -> tuple[list[ComplianceTeamRow], list[ComplianceTeamRow]]:
    """Split teams into (needs_intervention, meeting_the_bar) — A3.

    Rows are (dept, city, manager), so a manager spanning two cities produces
    two rows and can clear the bar in one while failing it in the other. On
    synthetic multi-city example: ``manager.a@`` is 14.1% in City A (1595 pending) and
    100% in Mumbai (n=1), which put him on BOTH tables — the precise overlap
    Q6b forbids.

    **Red wins** (Mohan, 2026-07-27): a manager below the bar anywhere is
    suppressed from green entirely. Green stays an honour list nobody with a
    failing team appears on; the suppressed city still shows in the evidence
    matrix, so the 100% team is not erased, only un-celebrated.

    Red ranks by pending headcount (145-pending outranks an n=2 at 0%); green
    ranks by team size (n=68 at 100% outranks n=1 at 100%). The cap is a
    ceiling, never a quota: neither list is padded.
    """

    below = [t for t in teams if t.completion_pct < benchmark]
    failing_managers = {t.manager_email for t in below}
    at_or_above = [t for t in teams if t.completion_pct >= benchmark and t.manager_email not in failing_managers]

    below.sort(key=lambda t: (-t.pending, -t.assigned, t.manager_name))
    at_or_above.sort(key=lambda t: (-t.assigned, -t.completion_pct, t.manager_name))

    return below[:cap], at_or_above[:cap]


def get_compliance_report(
    report_type: str = "weekly",
    courses: Optional[list[str]] = None,
    period_end: Optional[date] = None,
) -> ComplianceReport:
    """Build the manager-accountability compliance report (C5f Amendment A).

    ``courses`` restricts the report to named courses; ``None`` means every
    course a learner currently carries. The window is latest-position-only —
    ``training.snapshot_history`` is empty, so the report ranks on standing,
    not on failure to improve (Mohan, 2026-07-27).
    """

    scope = [c for c in (courses or []) if c and c.strip()] or None
    params = {
        "courses": scope,
        "expert_certified_min": 0.95,
    }

    with pg_conn() as conn:
        with conn.cursor() as cur:
            last_synced_at = last_successful_module_sync_at(cur)
            cur.execute(_COMPLIANCE_SQL, params)
            rows = cur.fetchall()
            cur.execute(_MANAGER_NAMES_SQL)
            manager_names = {r[0]: r[1] or r[0] for r in cur.fetchall()}
            cur.execute(_EXCLUDED_SQL)
            excluded_row = cur.fetchone()
            cur.execute(_UNCONFIGURED_COURSES_SQL, {"courses": scope})
            courses_missing_window = [r[0] for r in cur.fetchall()]

    if courses_missing_window:
        # Loud, not fatal: the rest of the card is sound and a 500 would hide it.
        logger.warning(
            "compliance report: %d course(s) have no completion_window_days, "
            "their overdue %% reads 0.0 and is not measurable: %s",
            len(courses_missing_window),
            ", ".join(courses_missing_window),
        )

    excluded_learner_count = int(excluded_row[0] or 0) if excluded_row else 0

    teams = _build_team_rows(rows, manager_names)
    needs_intervention, meeting_the_bar = split_standings(teams)

    assigned = sum(t.assigned for t in teams)
    completed = sum(t.completed for t in teams)
    overall = _pct(completed, assigned)

    # D1 — dates come from the data, never from a string literal. A literal
    # renders a wrong date on a leadership artifact every cycle after its month.
    published = [r[8] for r in rows if r[8] is not None]
    due_dates = [r[9] for r in rows if r[9] is not None]
    released_at = min(published) if published else None
    due_on = max(due_dates) if due_dates else None

    end = period_end or (datetime.now().date())
    span = 30 if report_type == "monthly" else 6
    start = date.fromordinal(end.toordinal() - span)

    courses_in_scope = sorted({r[3] for r in rows})

    return ComplianceReport(
        report_type=report_type,
        period_start=start,
        period_end=end,
        courses_in_scope=courses_in_scope,
        assigned=assigned,
        completed=completed,
        pending=assigned - completed,
        overall_completion_pct=overall,
        benchmark=BENCHMARK_PCT,
        benchmark_met=overall >= BENCHMARK_PCT,
        released_at=released_at,
        due_on=due_on,
        needs_intervention=needs_intervention,
        meeting_the_bar=meeting_the_bar,
        teams=teams,
        excluded_learner_count=excluded_learner_count,
        last_synced_at=last_synced_at,
        courses_missing_window=courses_missing_window,
    )


__all__ = [
    "BENCHMARK_PCT",
    "CITY_ALIASES",
    "ComplianceCell",
    "ComplianceReport",
    "ComplianceTeamRow",
    "get_compliance_report",
    "normalize_city",
    "split_standings",
]
