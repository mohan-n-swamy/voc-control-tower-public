"""Canonical TrainingAcademy compliance over each learner's current course state.

Compliance is deliberately narrower than the historical ladder/funnel grain:
one active learner contributes at most one row per course, using their latest
assignment wave, plus configured required courses with no assignment.
Unassigned courses have no attained ladder level, assignment date or due date.
Reassignments remain distinct in S2 history, but they must
not inflate a live compliance denominator.

Mandatory applicability uses three explicit signals:

* assignment-wave department membership in ``course_config.dept_mandatory``;
  or
* an explicit assignment-wave designation/course row in ``training_matrix``; or
* the normalized assignment designation in named ``role_mandatory`` policies.

Organisation attributes come from
``training.assignment_department_attribution_v``.  Department and designation
may be exact historical values; manager and location are explicitly labelled
current-registry fallbacks until an approved interval history source exists.
Coverage is returned with the metric so callers cannot present fallback values
as exact assignment-time history.

Empty audience arrays mean no audience. Migration 179 names occupational
roles; exact uppercase designation matching avoids treating account access
roles (user/manager/admin) as occupations or guessing designation synonyms.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Sequence

from src.services.academy_api.deps import pg_conn
from src.services.academy_api.service.freshness_service import last_successful_module_sync_at
from src.services.academy_api.service.ladder_service import LADDER_CASE_SQL

logger = logging.getLogger("academy-api.matrix")

_ASSESSMENT_TYPES: tuple[str, ...] = ("assessment", "evaluation")
# 4-tier per migration 177: expert_certified absorbs Certified; Distinction
# folded into completed.
_COMPLETED_LEVELS: tuple[str, ...] = (
    "expert_certified",
    "completed",
)


# Shared S2 rule for set-based TrainingAcademy queries.  Aliases are code-owned SQL
# identifiers, never request values.  The validation keeps accidental query
# interpolation from widening this helper's safety boundary.
def mandatory_applicability_sql(
    learner_alias: str,
    config_alias: str = "cc",
    matrix_alias: str = "tm",
) -> str:
    aliases = (learner_alias, config_alias, matrix_alias)
    if any(not alias.isidentifier() for alias in aliases):
        raise ValueError("mandatory SQL aliases must be identifiers")
    return f"""COALESCE((
    {config_alias}.course_name IS NOT NULL
    AND (
        {learner_alias}.department = ANY(
            COALESCE({config_alias}.dept_mandatory, ARRAY[]::text[])
        )
        OR UPPER(BTRIM({learner_alias}.designation)) = ANY(
            COALESCE({config_alias}.role_mandatory, ARRAY[]::text[])
        )
        OR COALESCE({matrix_alias}.mandatory, FALSE)
    )
), FALSE)"""


MANDATORY_APPLICABILITY_SQL = mandatory_applicability_sql("learner_course")


_COMPLIANCE_SQL = f"""
WITH active_learners AS (
    -- spec 206: spine = all active MPLE users (ur.is_active), every department,
    -- not just FieldSpecialist. Former active_identity gate JOINed specialist_360.identity
    -- and dropped non-FieldSpecialist learners; identity is no longer the inclusion test.
    SELECT ur.employee_code,
           ur.mple_user_id,
           COALESCE(NULLIF(BTRIM(ur.department), ''), 'Unknown') AS department,
           COALESCE(NULLIF(BTRIM(ur.designation), ''), 'Unknown') AS designation,
           LOWER(NULLIF(BTRIM(ur.reporting_manager_id), '')) AS manager_email,
           COALESCE(NULLIF(BTRIM(ur.head_qtr), ''), NULLIF(BTRIM(ur.zone), ''),
                    NULLIF(BTRIM(ur.region), '')) AS location
      FROM training.user_registry ur
      LEFT JOIN TrainingAcademy.learner_exclusion_list lex
        ON lex.employee_code = ur.employee_code
     WHERE lex.employee_code IS NULL
       AND ur.is_active = TRUE
       AND COALESCE(ur.email, '') NOT ILIKE '%%@mple.ai'
), latest_assignment_keys AS (
    -- Live compliance grain: one latest assignment per learner and course.
    SELECT DISTINCT ON (al.employee_code, assignment.training_name)
           al.employee_code,
           al.mple_user_id,
           assignment.department_at_assignment AS department,
           assignment.designation_at_assignment AS designation,
           LOWER(TRIM(assignment.manager_at_assignment)) AS manager_email,
           assignment.location_at_assignment AS location,
           assignment.attribution_exact AS department_attribution_exact,
           assignment.designation_attribution_exact,
           assignment.manager_attribution_exact,
           assignment.location_attribution_exact,
           assignment.training_name,
           assignment.assigned_at
      FROM active_learners al
      JOIN training.assignment_department_attribution_v assignment
        ON assignment.mple_user_id = al.mple_user_id
     WHERE EXISTS (
           SELECT 1
             FROM training.mple_module_event current_event
            WHERE current_event.mple_user_id = assignment.mple_user_id
              AND current_event.training_name = assignment.training_name
              AND current_event.assigned_at = assignment.assigned_at
              AND current_event.is_current_curriculum = TRUE
       )
     ORDER BY al.employee_code, assignment.training_name, assignment.assigned_at DESC
), latest_assignments AS (
    -- Scope after selecting the latest wave. Filtering earlier would resurrect
    -- an obsolete assignment from a learner's prior department or manager.
    SELECT *
      FROM latest_assignment_keys
     WHERE (
           %(dept)s::text IS NULL
           OR department = %(dept)s
       )
       AND (
           COALESCE(cardinality(%(managers)s::text[]), 0) = 0
           OR manager_email = ANY(%(managers)s::text[])
       )
       AND (
           %(location)s::text IS NULL
           OR location = %(location)s
       )
), current_course_events AS (
    SELECT la.employee_code,
           la.department,
           la.designation,
           la.manager_email,
           la.location,
           la.department_attribution_exact,
           la.designation_attribution_exact,
           la.manager_attribution_exact,
           la.location_attribution_exact,
           la.training_name,
           la.assigned_at,
           curriculum.module_identity,
           curriculum.module_name,
           curriculum.module_type,
           COALESCE(mme.completed, FALSE) AS completed,
           COALESCE(
               mme.score,
               NULLIF(mme.raw_payload ->> 'score', '')::numeric
           ) AS score,
           -- Ladder input: expert_certified is score/max_score >= 0.95, so the
           -- ratio has to travel with the score. max_score defaults to 100,
           -- which is what every row carries today.
           COALESCE(
               mme.score,
               NULLIF(mme.raw_payload ->> 'score', '')::numeric
           ) / NULLIF(
               COALESCE(mme.max_score, NULLIF(mme.raw_payload ->> 'max_score', '')::numeric, 100), 0
           ) AS score_ratio
      FROM latest_assignments la
      JOIN training.current_curriculum_module_v curriculum
        ON curriculum.training_name = la.training_name
      LEFT JOIN training.academy_module_event_v mme
        ON mme.mple_user_id = la.mple_user_id
       AND mme.training_name = la.training_name
       AND mme.assigned_at = la.assigned_at
       AND mme.is_current_curriculum = TRUE
       AND mme.canonical_module_identity = curriculum.module_identity
), module_status AS (
    -- Never collapse modules into module_type.  One row per natural-key module
    -- keeps raw module counts and ladder counts reconciled.
    SELECT employee_code,
           department,
           designation,
           manager_email,
           location,
           department_attribution_exact,
           designation_attribution_exact,
           manager_attribution_exact,
           location_attribution_exact,
           training_name,
           assigned_at,
           module_identity,
           module_name,
           module_type,
           MAX(CASE WHEN completed THEN 1 ELSE 0 END) AS module_completed,
           MAX(CASE
               WHEN module_type = ANY(%(assessment_types)s) AND completed THEN 1
               ELSE 0
           END) AS assessment_completed,
           MAX(CASE
               WHEN module_type = ANY(%(assessment_types)s) THEN score
               ELSE NULL
           END) AS latest_score,
           MAX(CASE
               WHEN module_type = ANY(%(assessment_types)s) THEN score_ratio
               ELSE NULL
           END) AS latest_score_ratio,
           -- Any evidence the learner touched this module, for the ladder's
           -- not_started tier.
           MAX(CASE
               WHEN completed OR score IS NOT NULL THEN 1 ELSE 0
           END) AS module_activity
      FROM current_course_events
     GROUP BY employee_code, department, designation, manager_email, location,
              department_attribution_exact, designation_attribution_exact,
              manager_attribution_exact, location_attribution_exact,
              training_name, assigned_at, module_identity, module_name, module_type
), course_rollup AS (
    SELECT employee_code,
           department,
           designation,
           manager_email,
           location,
           department_attribution_exact,
           designation_attribution_exact,
           manager_attribution_exact,
           location_attribution_exact,
           training_name,
           assigned_at,
           COUNT(*) FILTER (
               WHERE NOT (module_type = ANY(%(assessment_types)s))
           ) AS content_total,
           COALESCE(SUM(module_completed) FILTER (
               WHERE NOT (module_type = ANY(%(assessment_types)s))
           ), 0) AS content_completed,
           COUNT(*) FILTER (
               WHERE module_type = ANY(%(assessment_types)s)
           ) AS total_assessments,
           COALESCE(SUM(assessment_completed) FILTER (
               WHERE module_type = ANY(%(assessment_types)s)
           ), 0) AS assessments_completed,
           -- 4-tier ladder input. Replaces the retired 5-tier certified_count /
           -- distinction_count pair, whose certified_min / distinction_min
           -- placeholders were never supplied in params — psycopg raised
           -- "query parameter missing" and /summary returned 500.
           COUNT(*) FILTER (
               WHERE module_type = ANY(%(assessment_types)s)
                 AND latest_score_ratio >= 0.95
           ) AS expert_certified_count,
           COALESCE(SUM(module_activity), 0) AS activity
      FROM module_status
     GROUP BY employee_code, department, designation, manager_email, location,
              department_attribution_exact, designation_attribution_exact,
              manager_attribution_exact, location_attribution_exact,
              training_name, assigned_at
), current_course_ladder AS (
    SELECT learner_course.*,
           {MANDATORY_APPLICABILITY_SQL} AS is_mandatory,
           {LADDER_CASE_SQL} AS ladder_level
      FROM course_rollup learner_course
      LEFT JOIN TrainingAcademy.course_config cc
        ON cc.course_name = learner_course.training_name
      LEFT JOIN TrainingAcademy.training_matrix tm
        ON tm.course_name = learner_course.training_name
       AND tm.designation_code = learner_course.designation
), required_unassigned AS (
    -- Policy applies before assignment exists. Current roster attributes are
    -- fallback context, never fabricated assignment-time history or due dates.
    SELECT al.employee_code, cc.course_name
      FROM active_learners al
      CROSS JOIN TrainingAcademy.course_config cc
      LEFT JOIN TrainingAcademy.training_matrix tm
        ON tm.course_name = cc.course_name AND tm.designation_code = al.designation
     WHERE {mandatory_applicability_sql("al")}
       AND NOT EXISTS (
           SELECT 1 FROM latest_assignment_keys assigned
            WHERE assigned.employee_code = al.employee_code
              AND assigned.training_name = cc.course_name
       )
), mandatory_current AS (
    SELECT employee_code, training_name, department, designation,
           department_attribution_exact, designation_attribution_exact,
           manager_attribution_exact, location_attribution_exact, ladder_level
      FROM current_course_ladder
     WHERE is_mandatory
    UNION ALL
    SELECT al.employee_code, required.course_name, al.department, al.designation,
           FALSE, FALSE, FALSE, FALSE, NULL::text
      FROM required_unassigned required
      JOIN active_learners al ON al.employee_code = required.employee_code
     WHERE (%(dept)s::text IS NULL OR al.department = %(dept)s)
       AND (COALESCE(cardinality(%(managers)s::text[]), 0) = 0
            OR al.manager_email = ANY(%(managers)s::text[]))
       AND (%(location)s::text IS NULL OR al.location = %(location)s)
), department_rollup AS (
    SELECT department,
           COUNT(*) AS mandatory_assignments_total,
           COUNT(*) FILTER (
               WHERE ladder_level = ANY(%(completed_levels)s)
           ) AS compliant_count
      FROM mandatory_current
     GROUP BY department
), designation_rollup AS (
    SELECT designation,
           COUNT(*) AS mandatory_assignments_total,
           COUNT(*) FILTER (
               WHERE ladder_level = ANY(%(completed_levels)s)
           ) AS compliant_count
      FROM mandatory_current
     GROUP BY designation
), totals AS (
    SELECT COUNT(*) AS mandatory_assignments_total,
           COUNT(*) FILTER (
               WHERE ladder_level = ANY(%(completed_levels)s)
           ) AS compliant_count
      FROM mandatory_current
), attribution_rollup AS (
    SELECT COUNT(*) AS total_count,
           COUNT(*) FILTER (WHERE department_attribution_exact) AS department_exact_count,
           COUNT(*) FILTER (WHERE designation_attribution_exact) AS designation_exact_count,
           COUNT(*) FILTER (WHERE manager_attribution_exact) AS manager_exact_count,
           COUNT(*) FILTER (WHERE location_attribution_exact) AS location_exact_count
      FROM mandatory_current
)
SELECT ROUND(
           100.0 * totals.compliant_count
           / NULLIF(totals.mandatory_assignments_total, 0),
           2
       ) AS pct_compliant,
       totals.mandatory_assignments_total,
       totals.compliant_count,
       COALESCE(
           (
               SELECT jsonb_agg(
                   jsonb_build_object(
                       'department', department,
                       'pct_compliant', ROUND(
                           100.0 * compliant_count
                           / NULLIF(mandatory_assignments_total, 0),
                           2
                       ),
                       'mandatory_assignments_total', mandatory_assignments_total,
                       'compliant_count', compliant_count
                   ) ORDER BY department
               )
                 FROM department_rollup
           ),
           '[]'::jsonb
       ) AS by_department,
       COALESCE(
           (
               SELECT jsonb_agg(
                   jsonb_build_object(
                       'designation', designation,
                       'pct_compliant', ROUND(
                           100.0 * compliant_count
                           / NULLIF(mandatory_assignments_total, 0),
                           2
                       ),
                       'mandatory_assignments_total', mandatory_assignments_total,
                       'compliant_count', compliant_count
                   ) ORDER BY designation
               )
                 FROM designation_rollup
           ),
           '[]'::jsonb
       ) AS by_designation
       , jsonb_build_array(
           jsonb_build_object(
               'dimension', 'department',
               'exact_count', attribution_rollup.department_exact_count,
               'fallback_count', attribution_rollup.total_count - attribution_rollup.department_exact_count,
               'total_count', attribution_rollup.total_count,
               'pct_exact', COALESCE(ROUND(
                   100.0 * attribution_rollup.department_exact_count
                   / NULLIF(attribution_rollup.total_count, 0), 2
               ), 0)
           ),
           jsonb_build_object(
               'dimension', 'designation',
               'exact_count', attribution_rollup.designation_exact_count,
               'fallback_count', attribution_rollup.total_count - attribution_rollup.designation_exact_count,
               'total_count', attribution_rollup.total_count,
               'pct_exact', COALESCE(ROUND(
                   100.0 * attribution_rollup.designation_exact_count
                   / NULLIF(attribution_rollup.total_count, 0), 2
               ), 0)
           ),
           jsonb_build_object(
               'dimension', 'manager',
               'exact_count', attribution_rollup.manager_exact_count,
               'fallback_count', attribution_rollup.total_count - attribution_rollup.manager_exact_count,
               'total_count', attribution_rollup.total_count,
               'pct_exact', COALESCE(ROUND(
                   100.0 * attribution_rollup.manager_exact_count
                   / NULLIF(attribution_rollup.total_count, 0), 2
               ), 0)
           ),
           jsonb_build_object(
               'dimension', 'location',
               'exact_count', attribution_rollup.location_exact_count,
               'fallback_count', attribution_rollup.total_count - attribution_rollup.location_exact_count,
               'total_count', attribution_rollup.total_count,
               'pct_exact', COALESCE(ROUND(
                   100.0 * attribution_rollup.location_exact_count
                   / NULLIF(attribution_rollup.total_count, 0), 2
               ), 0)
           )
       ) AS attribution_coverage
  FROM totals
 CROSS JOIN attribution_rollup
"""


@dataclass(frozen=True)
class DepartmentCompliance:
    """Current mandatory learner-course compliance for one department."""

    department: str
    pct_compliant: Optional[float]
    mandatory_assignments_total: int
    compliant_count: int


@dataclass(frozen=True)
class DesignationCompliance:
    """Current mandatory learner-course compliance for one designation."""

    designation: str
    pct_compliant: Optional[float]
    mandatory_assignments_total: int
    compliant_count: int


@dataclass(frozen=True)
class AttributionCoverage:
    """Exact-versus-fallback assignment attribution for one dimension."""

    dimension: str
    exact_count: int
    fallback_count: int
    total_count: int
    pct_exact: float


@dataclass(frozen=True)
class ComplianceMetrics:
    """Shared S1/S7 compliance result.

    ``mandatory_assignments_total`` is retained for the locked internal shape,
    but counts required unique learner-course states, including unassigned
    people, not historical waves.
    """

    pct_compliant: Optional[float]
    mandatory_assignments_total: int
    compliant_count: int
    by_department: tuple[DepartmentCompliance, ...]
    by_designation: tuple[DesignationCompliance, ...]
    attribution_coverage: tuple[AttributionCoverage, ...] = ()
    last_synced_at: Optional[datetime] = None


def _coerce_pct(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(float(value), 2)


def get_compliance_metrics(
    dept: Optional[str] = None,
    managers: Optional[Sequence[str]] = None,
    location: Optional[str] = None,
    timeout_ms: Optional[int] = None,
) -> ComplianceMetrics:
    """Compute current mandatory-only compliance for S1 and S7."""
    normalized_dept = dept.strip() if dept is not None else None
    if dept is not None and not normalized_dept:
        raise ValueError("dept must be a non-empty code or None")

    normalized_managers = sorted({manager.strip().lower() for manager in (managers or ()) if manager.strip()})
    normalized_location = location.strip() if location is not None else None
    if location is not None and not normalized_location:
        raise ValueError("location must be a non-empty value or None")
    params = {
        "dept": normalized_dept,
        "managers": normalized_managers,
        "location": normalized_location,
        "assessment_types": list(_ASSESSMENT_TYPES),
        "completed_levels": list(_COMPLETED_LEVELS),
    }

    with pg_conn() as conn:
        with conn.cursor() as cur:
            # Caller can cap this one statement (e.g. my-team's secondary compliance
            # KPI) so a slow org-wide pass fails fast and degrades instead of eating
            # the connection's full 25s budget. int-validated; SET takes no bind param.
            if timeout_ms is not None and int(timeout_ms) > 0:
                # Plain SET (not LOCAL) because the pool may run autocommit, where
                # LOCAL is a no-op. deps.pg_conn re-applies the default 25s on the
                # NEXT checkout, so this tighter cap does not leak to other requests.
                cur.execute(f"SET statement_timeout = '{int(timeout_ms)}ms'")
            last_synced_at = last_successful_module_sync_at(cur)
            cur.execute(_COMPLIANCE_SQL, params)
            row = cur.fetchone()

    if row is None:
        return ComplianceMetrics(None, 0, 0, (), (), last_synced_at=last_synced_at)

    pct_raw, total, compliant, departments_json, designations_json, coverage_json = row
    by_department = tuple(
        DepartmentCompliance(
            department=str(item["department"]),
            pct_compliant=_coerce_pct(item["pct_compliant"]),
            mandatory_assignments_total=int(item["mandatory_assignments_total"] or 0),
            compliant_count=int(item["compliant_count"] or 0),
        )
        for item in (departments_json or ())
    )
    by_designation = tuple(
        DesignationCompliance(
            designation=str(item["designation"]),
            pct_compliant=_coerce_pct(item["pct_compliant"]),
            mandatory_assignments_total=int(item["mandatory_assignments_total"] or 0),
            compliant_count=int(item["compliant_count"] or 0),
        )
        for item in (designations_json or ())
    )
    attribution_coverage = tuple(
        AttributionCoverage(
            dimension=str(item["dimension"]),
            exact_count=int(item["exact_count"] or 0),
            fallback_count=int(item["fallback_count"] or 0),
            total_count=int(item["total_count"] or 0),
            pct_exact=_coerce_pct(item["pct_exact"]) or 0.0,
        )
        for item in (coverage_json or ())
    )
    metrics = ComplianceMetrics(
        pct_compliant=_coerce_pct(pct_raw),
        mandatory_assignments_total=int(total or 0),
        compliant_count=int(compliant or 0),
        by_department=by_department,
        by_designation=by_designation,
        attribution_coverage=attribution_coverage,
        last_synced_at=last_synced_at,
    )
    logger.info(
        "compliance metrics: mandatory_current=%d compliant=%d departments=%d designations=%d",
        metrics.mandatory_assignments_total,
        metrics.compliant_count,
        len(metrics.by_department),
        len(metrics.by_designation),
    )
    return metrics


__all__ = [
    "MANDATORY_APPLICABILITY_SQL",
    "AttributionCoverage",
    "ComplianceMetrics",
    "DepartmentCompliance",
    "DesignationCompliance",
    "get_compliance_metrics",
    "mandatory_applicability_sql",
]
