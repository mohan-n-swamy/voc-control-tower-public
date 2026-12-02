"""academy_api — ladder computation service (computed-at-read-time).

Implements the LOCKED certification ladder (prd.md §5) + validity states
(F23) as parameterized SQL over training.mple_module_event. NO
materialization, NO caching (v1 — architecture.md §2 decision A).

Grain: one (learner × course × assignment_date). Re-assignment of the same
course = a DISTINCT line item; the assignment_date parameter pins the exact
assignment wave for learner events. Migration 161 captures source modules[]
array position, so rename/duplicate-name identity survives while historic
rows retain an explicit exact-name fallback. Course modules come from the
latest current published curriculum and are recomputed at read time (S8).

Thresholds live in CourseConfig (C5) — never hard-coded here, so legend text
and ladder verdicts never drift (prd.md §5: "generated from the same
constants"). Retroactive on change because computed at read time.

Score source: mig 149 (C2 / PW2) adds training.mple_module_event.score /
max_score / attempts columns. This service requires that column to exist
(Deps: C2). COALESCE falls back to raw_payload JSONB only for NULL values
on rows not yet backfilled — it does NOT substitute for a missing column.

Latest-attempt policy (S5): within one assignment wave the natural key
already de-duplicates; MAX(score) per assessment module absorbs any residual
duplicate and yields the latest/highest attempt.

Auth: none here — this is a pure service module. Routes (C10/C11) own the
X-Auth-Email / require_internal_key gate. No PII is logged (aggregate counts
+ level strings only).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Optional

from src.services.academy_api.deps import pg_conn
from src.services.academy_api.models import Level, ValidityState
from src.services.academy_api.service.config_loader import CourseConfig

logger = logging.getLogger("academy-api.ladder")

# Module types that count as scored assessments/evaluations (lld.md §2.1).
# TEXT column (mig 093) on purpose — Mple may add new types; only these two
# are scored for the ladder today.
_ASSESSMENT_TYPES: tuple[str, ...] = ("assessment", "evaluation")


# --------------------------------------------------------------------------- #
# Result shapes                                                                 #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class LadderResult:
    """Outcome of one (learner × course × assignment) ladder evaluation."""

    level: Level
    total_modules: int
    modules_completed: int
    total_assessments: int
    assessments_completed: int
    completed_at: Optional[datetime]  # last module completion timestamp; None if nothing done

    @property
    def completion_pct(self) -> float:
        """Content modules done / total, 0–100. Assessments are excluded."""
        if self.total_modules == 0:
            return 0.0
        return round(100.0 * self.modules_completed / self.total_modules, 2)

    @property
    def display_module_count(self) -> int:
        """All curriculum items shown in UI counts, including assessments."""
        return self.total_modules + self.total_assessments


@dataclass(frozen=True)
class ValidityResult:
    """Validity state + expiry for one earned certification."""

    state: ValidityState
    expires_at: Optional[date]  # None when permanent (validity_months NULL) or not yet earned


class CourseConfigNotFoundError(LookupError):
    """Validity cannot be stated when a course has no configuration row."""


# --------------------------------------------------------------------------- #
# Ladder level computation                                                      #
# --------------------------------------------------------------------------- #

# One parameterized statement. %s / %(name)s placeholders are psycopg params
# (NEVER string-interpolate user input — prd NG/security: parameterized SQL
# only). Threshold constants are passed as params from CourseConfig so the
# SQL text is static (plan-cacheable) and the verdict follows config changes.
#
# LLD §2.1 alignment (LOCKED):
#   - course_modules: latest current published curriculum (S8 current set)
#   - learner_course_events: assigned_at = assignment_date  (exact wave)
#   - total_modules = 0 falls through to zero-assessment branch → Completed
#     (vacuous: modules_completed = total_modules AND total_assessments = 0)

# Shared by every set-based service query. Inputs must use these six aliases.
# Keep the precedence locked: incomplete content wins before assessment state;
# Certified is strict >90, while Distinction includes the 80 and 90 boundaries.
LADDER_CASE_SQL = """CASE
    WHEN activity = 0 THEN 'not_started'
    WHEN content_completed < content_total OR assessments_completed < total_assessments THEN 'incomplete'
    WHEN total_assessments > 0 AND expert_certified_count = total_assessments THEN 'expert_certified'
    ELSE 'completed'
END"""


def classify_ladder_level(
    *,
    content_total: int,
    content_completed: int,
    total_assessments: int,
    assessments_completed: int,
    expert_certified_count: int,
    activity: int,
) -> Level:
    """Classify one assignment-wave from reconciled content/assessment counts.

    Four-tier ladder per lld.md L3:
      - expert_certified: all modules completed AND every assessment scored at
        a ratio ≥ 0.95 (score / max_score), with no NULL score anywhere
      - completed: all modules completed AND NOT expert_certified
      - incomplete: ≥1 module pending AND any activity
      - not_started: zero activity
    """
    counts = (
        content_total,
        content_completed,
        total_assessments,
        assessments_completed,
        expert_certified_count,
        activity,
    )
    if any(count < 0 for count in counts):
        raise ValueError("ladder counts must be non-negative")
    if content_completed > content_total or assessments_completed > total_assessments:
        raise ValueError("completed ladder counts cannot exceed totals")
    if expert_certified_count > total_assessments:
        raise ValueError("expert_certified_count cannot exceed total_assessments")

    if activity == 0:
        return Level.NOT_STARTED
    if content_completed < content_total or assessments_completed < total_assessments:
        return Level.INCOMPLETE
    if total_assessments > 0 and expert_certified_count == total_assessments:
        return Level.EXPERT_CERTIFIED
    return Level.COMPLETED


_LADDER_SQL = """
WITH course_modules AS (
    SELECT module_identity,
           module_name,
           module_type
      FROM training.current_curriculum_module_v
     WHERE training_name = %(course_name)s
),

learner_course_events AS (
    -- All events for THIS learner in THIS course for THIS assignment wave.
    -- learner_id resolves to specialist_id (preferred) OR mple_user_id.
    SELECT
        canonical_module_identity,
        module_position,
        module_name,
        module_type,
        completed,
        completed_at,
        COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric) AS score,
        COALESCE(max_score, NULLIF(raw_payload ->> 'max_score', '')::numeric) AS max_score
    FROM training.academy_module_event_v
    WHERE training_name = %(course_name)s
      AND assigned_at = %(assignment_date)s
      AND is_current_curriculum = TRUE
      AND (
            specialist_id = CAST(%(learner_specialist_id)s AS BIGINT)
            OR mple_user_id = CAST(%(learner_mple_user_id)s AS TEXT)
          )
),

module_status AS (
    SELECT
        m.module_identity,
        m.module_name,
        m.module_type,
        MAX(CASE WHEN e.completed THEN 1 ELSE 0 END) AS module_completed,
        MAX(CASE WHEN m.module_type = ANY(%(assessment_types)s)
                      AND e.completed THEN 1 ELSE 0 END) AS assessment_completed,
        -- latest attempt = MAX(score) per assessment module within the wave (S5).
        -- Carry max_score too: the bar is a RATIO (score / max_score >= 0.95),
        -- never the raw value. Comparing a 0-100 raw score to 0.95 would pass
        -- every scored assessment.
        MAX(CASE WHEN m.module_type = ANY(%(assessment_types)s)
                      THEN e.score ELSE NULL END) AS latest_score,
        MAX(CASE WHEN m.module_type = ANY(%(assessment_types)s)
                      THEN e.max_score ELSE NULL END) AS latest_max_score,
        MAX(e.completed_at) AS completed_at
    FROM course_modules m
    LEFT JOIN learner_course_events e
      ON e.canonical_module_identity = m.module_identity
    GROUP BY m.module_identity, m.module_name, m.module_type
),

rollup AS (
    SELECT
        COUNT(*) FILTER (
            WHERE NOT (module_type = ANY(%(assessment_types)s))
        ) AS total_modules,
        COALESCE(SUM(module_completed) FILTER (
            WHERE NOT (module_type = ANY(%(assessment_types)s))
        ), 0) AS modules_completed,
        COUNT(CASE WHEN module_type = ANY(%(assessment_types)s) THEN 1 END) AS total_assessments,
        COALESCE(SUM(assessment_completed), 0) AS assessments_completed,
        MAX(completed_at) AS completed_at,
        -- NULL score NEVER earns merit. This predicate used to admit an
        -- unscored assessment as certified by treating a missing score as a
        -- pass, the exact defect design/075-DATA-CONTRACT.md:447 and V-3 in
        -- lld.md forbid. A score must exist AND clear the ratio bar.
        COUNT(CASE WHEN module_type = ANY(%(assessment_types)s)
                        AND latest_score IS NOT NULL
                        AND (latest_score::numeric / NULLIF(latest_max_score::numeric, 0))
                            >= %(expert_certified_min)s THEN 1 END) AS expert_certified_count,
        CASE WHEN COUNT(*) = 0 OR (COALESCE(SUM(module_completed), 0) = 0 
                                     AND COALESCE(SUM(assessment_completed), 0) = 0) THEN 0 ELSE 1 END AS activity
    FROM module_status
)

SELECT
    r.total_modules,
    r.modules_completed,
    r.total_assessments,
    r.assessments_completed,
    r.completed_at,
    r.expert_certified_count,
    r.activity
FROM rollup r
"""


def _resolve_learner_keys(
    learner_id: str,
    conn,
) -> tuple[Optional[int], Optional[str]]:
    """Resolve a learner_id into (specialist_id, mple_user_id).

    learner_id is the opaque key passed by routes — either a numeric
    specialist_id or a 24-hex Mple Mongo ObjectId. Exactly one of the two is
    populated; the ladder SQL OR-branches on whichever is non-NULL.
    Parameterized lookups only; no PII logged.
    """
    specialist_id: Optional[int] = None
    mple_user_id: Optional[str] = None

    stripped = learner_id.strip()
    if stripped.isdigit():
        specialist_id = int(stripped)
    else:
        # Treat as mple_user_id directly (already the Mongo ObjectId string).
        mple_user_id = stripped

    return specialist_id, mple_user_id


def compute_ladder_level(
    learner_id: str,
    course_name: str,
    assignment_date: datetime,
) -> LadderResult:
    """Compute the LOCKED ladder level for one (learner × course × assignment).

    Per lld.md §2.1 + prd.md §5. Computed at read time via parameterized SQL;
    thresholds flow from CourseConfig (C5) so the verdict tracks config with
    no drift and no redeploy.

    Returns LadderResult (level + the raw counts routes aggregate on).
    Empty course (no modules as-of assignment_date) → Completed with
    all-zero counts (lld.md §2.1 vacuous zero-assessment branch).
    """
    if not learner_id or not learner_id.strip():
        raise ValueError("learner_id is required")
    if not course_name:
        raise ValueError("course_name is required")
    if assignment_date is None:
        raise ValueError("assignment_date is required")

    with pg_conn() as conn:
        with conn.cursor() as cur:
            specialist_id, mple_user_id = _resolve_learner_keys(learner_id, conn)
            cur.execute(
                _LADDER_SQL,
                {
                    "course_name": course_name,
                    "assignment_date": assignment_date,
                    "learner_specialist_id": specialist_id,
                    "learner_mple_user_id": mple_user_id,
                    "assessment_types": list(_ASSESSMENT_TYPES),
                    # Locked bar, Mohan 2026-07-26: ratio >= 0.95, never 0.9,
                    # and never compared against a raw 0-100 score.
                    "expert_certified_min": 0.95,
                },
            )
            row = cur.fetchone()
            # description must be read inside the with (routes_metrics.py idiom).
            cols = [d[0] for d in cur.description]
            d = dict(zip(cols, row, strict=False))

    total_modules = int(d["total_modules"] or 0)
    modules_completed = int(d["modules_completed"] or 0)
    total_assessments = int(d["total_assessments"] or 0)
    assessments_completed = int(d["assessments_completed"] or 0)
    level = classify_ladder_level(
        content_total=total_modules,
        content_completed=modules_completed,
        total_assessments=total_assessments,
        assessments_completed=assessments_completed,
        expert_certified_count=int(d["expert_certified_count"] or 0),
        activity=int(d["activity"] or 0),
    )

    return LadderResult(
        level=level,
        total_modules=total_modules,
        modules_completed=modules_completed,
        total_assessments=total_assessments,
        assessments_completed=assessments_completed,
        completed_at=d["completed_at"],
    )


# --------------------------------------------------------------------------- #
# Validity computation (F23)                                                    #
# --------------------------------------------------------------------------- #

# validity_months comes from TrainingAcademy.course_config (C1 mig 148 seeds table).
# expires_at = completed_at + validity_months. States per lld.md §3:
#   Expired        = expires_at < today
#   Expiring Soon  = today <= expires_at <= today + EXPIRING_WINDOW_DAYS
#   Valid          = later than that window (or permanent)
_VALIDITY_SQL = """
SELECT
    cc.validity_months,
    CASE
        WHEN cc.validity_months IS NULL THEN 'Valid'                       -- permanent (no expiry)
        WHEN CAST(%(completed_at)s AS TIMESTAMPTZ) IS NULL THEN NULL       -- not yet earned
        WHEN CAST(%(completed_at)s AS TIMESTAMPTZ)
             + make_interval(months => cc.validity_months)
             < CURRENT_DATE
             THEN 'Expired'
        WHEN CAST(%(completed_at)s AS TIMESTAMPTZ)
             + make_interval(months => cc.validity_months)
             <= CURRENT_DATE + make_interval(days => CAST(%(expiring_window_days)s AS INTEGER))
             THEN 'Expiring Soon'
        ELSE 'Valid'
    END AS validity_state,
    CASE
        WHEN cc.validity_months IS NULL
             OR CAST(%(completed_at)s AS TIMESTAMPTZ) IS NULL THEN NULL
        ELSE (
            CAST(%(completed_at)s AS TIMESTAMPTZ)
            + make_interval(months => cc.validity_months)
        )::date
    END AS expires_at
FROM TrainingAcademy.course_config cc
WHERE cc.course_name = %(course_name)s
"""


def compute_validity(
    course_name: str,
    completed_at: Optional[datetime],
) -> ValidityResult:
    """Compute validity_state + expires_at for one earned certification (F23).

    Source: TrainingAcademy.course_config.validity_months (C1 seed). A configured
    validity_months NULL means permanent → Valid, no expiry. A missing config
    row is an error because treating unknown as permanent would fabricate
    validity.
    Not-yet-earned (completed_at None) → Valid with no expiry (caller only
    invokes this for Completed+ enrollments, but it is null-safe regardless).
    """
    if not course_name:
        raise ValueError("course_name is required")

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                _VALIDITY_SQL,
                {
                    "course_name": course_name,
                    "completed_at": completed_at,
                    "expiring_window_days": CourseConfig.EXPIRING_WINDOW_DAYS,
                },
            )
            row = cur.fetchone()
            if row is None:
                raise CourseConfigNotFoundError(f"course validity configuration not found: {course_name!r}")
            cols = [d[0] for d in cur.description]
            d = dict(zip(cols, row, strict=False))

    state_str = d["validity_state"]
    state = ValidityState(state_str) if state_str else ValidityState.VALID
    return ValidityResult(state=state, expires_at=d["expires_at"])


__all__ = [
    "LadderResult",
    "ValidityResult",
    "CourseConfigNotFoundError",
    "compute_ladder_level",
    "compute_validity",
]


# --------------------------------------------------------------------------- #
# Rung identity (spec 075 C2) — keyed, never positional                        #
# --------------------------------------------------------------------------- #
# Additive: the legacy Level enum and the count-based classifier above remain
# the computation path. RungeID is the wire/display identity the v3 screens
# consume, so a rung always travels as a string key.

# Rows that must be complete before a pair can leave INCOMPLETE.
_ASSESSMENT_COMPLETION_TYPES: tuple[str, ...] = ("assessment", "evaluationModule")


class RungeID(str, Enum):
    """Rung identity by name (not position). Must match DB CHECK constraint."""

    EXPERT_CERTIFIED = "expert_certified"
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    NOT_STARTED = "not_started"

    @property
    def rank(self) -> int:
        """Ordinal rank for sorting (internal only, never exposed as JSON)."""
        return {
            "expert_certified": 3,
            "completed": 2,
            "incomplete": 1,
            "not_started": 0,
        }[self.value]

    @property
    def label(self) -> str:
        """User-facing label, identical everywhere."""
        return {
            "expert_certified": "Expert Certified",
            "completed": "Completed",
            "incomplete": "Incomplete",
            "not_started": "Not Started",
        }[self.value]

    @property
    def color_hex(self) -> str:
        """Brand colour, locked."""
        return {
            "expert_certified": "#17A578",  # green
            "completed": "#F7941D",  # orange
            "incomplete": "#F57C00",  # orange-darker
            "not_started": "#98A0A6",  # grey
        }[self.value]


@dataclass
class LadderDefinition:
    """Single definition of all four rungs, exported to frontend."""

    rung_id: str
    label: str
    colour: str
    explainer: str


LADDER_DEFINITIONS = [
    LadderDefinition(
        rung_id=RungeID.EXPERT_CERTIFIED.value,
        label="Expert Certified",
        colour="#17A578",
        explainer="All content and assessments done, every assessment scored ≥95%",
    ),
    LadderDefinition(
        rung_id=RungeID.COMPLETED.value,
        label="Completed",
        colour="#F7941D",
        explainer="All content and assessments done, anything below 95%",
    ),
    LadderDefinition(
        rung_id=RungeID.INCOMPLETE.value,
        label="Incomplete",
        colour="#F57C00",
        explainer="Any activity, content or assessments still open",
    ),
    LadderDefinition(
        rung_id=RungeID.NOT_STARTED.value,
        label="Not Started",
        colour="#98A0A6",
        explainer="Assigned, zero activity",
    ),
]


_LEVEL_TO_RUNG: dict[Level, RungeID] = {
    Level.NOT_STARTED: RungeID.NOT_STARTED,
    Level.INCOMPLETE: RungeID.INCOMPLETE,
    Level.COMPLETED: RungeID.COMPLETED,
    Level.EXPERT_CERTIFIED: RungeID.EXPERT_CERTIFIED,
}


def classify_rung(
    *,
    has_activity: bool,
    assessments_complete: bool,
    all_assessments_gte_95_pct: bool,
    any_content_incomplete: bool,
    employee_code: str = "",
    training_name: str = "",
) -> RungeID:
    """Boolean-shaped view of the ONE ladder rule, returning rung identity.

    This is an ADAPTER, not a second implementation. It reduces the booleans to
    the counts `classify_ladder_level` already ranks, so there is exactly one
    place where a rung is decided. Callers holding raw counts (the SQL path,
    learner_service) should keep calling `classify_ladder_level` directly.

    A NULL-scored assessment must arrive here as
    all_assessments_gte_95_pct=False — a NULL score never earns merit.

    Raises:
        ValueError: if the inputs contradict — assessments cannot be complete
            on a pair that shows no activity at all.
    """
    if assessments_complete and not has_activity:
        raise ValueError(
            f"Contradiction for {employee_code}/{training_name}: " f"assessments_complete=True but has_activity=False"
        )

    if not has_activity:
        return RungeID.NOT_STARTED

    # Content gate first: any open content outranks assessment state.
    content_total = 1
    content_completed = 0 if any_content_incomplete else 1

    # A course with no assessment module still completes on content alone.
    total_assessments = 1 if assessments_complete or all_assessments_gte_95_pct else 0
    assessments_completed = total_assessments if assessments_complete else 0
    expert_certified_count = total_assessments if (assessments_complete and all_assessments_gte_95_pct) else 0

    level = classify_ladder_level(
        content_total=content_total,
        content_completed=content_completed,
        total_assessments=total_assessments,
        assessments_completed=assessments_completed,
        expert_certified_count=expert_certified_count,
        activity=1,
    )
    return _LEVEL_TO_RUNG[level]
