"""Course explorer and timestamp-derived trends for TrainingAcademy v1 SEE.

All SQL is static and parameterized.  `mple_module_event` uses source array
position as curriculum identity when available (mig 161), with an explicit
legacy name fallback; every CTE groups by learner/course/assignment wave
before calculating a ladder.
No learner identity, email, phone, score, or course name is logged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# ruff: noqa: E501, E702
from src.services.academy_api.cache import (
    TTL_FILTER_OPTIONS,
    cache_disabled,
    get_cached,
    response_key,
    set_cached,
)
from src.services.academy_api.deps import pg_conn
from src.services.academy_api.models import (
    DaysToLevelDistribution,
    LadderTrend,
    Level,
    ModuleBreakdown,
    MonthlybucketRow,
    TrainingDetailResponse,
    TrainingLearnerRow,
    TrainingLearnersResponse,
    TrainingListItem,
    TrainingListResponse,
    TrickleDownDistribution,
)
from src.services.academy_api.service.freshness_service import last_successful_module_sync_at
from src.services.academy_api.service.ladder_service import LADDER_CASE_SQL
from src.services.academy_api.service.location_sql import LOCATION_SQL

__all__ = [
    "TrainingNotFoundError",
    "TrainingDetailInternals",
    "get_training_filter_options",
    "get_training_list",
    "get_training_list_with_options",
    "get_training_detail",
    "get_training_detail_bundle",
    "get_training_learners",
]


class TrainingNotFoundError(ValueError):
    """Raised only when the supplied training id is blank."""


@dataclass(frozen=True)
class TrainingDetailInternals:
    """Detail fields assembled alongside the stable core response."""

    ladder_counts: dict[str, int]
    module_rows: list[dict[str, Any]]
    department_breakdown: list[dict[str, Any]]


_LIST_LADDER_LEVELS = tuple(level.value for level in Level)


_LOCATION_SQL = LOCATION_SQL

# One denominator for every S2 aggregate: the mandatory cohort gates only
# (active identity, not excluded, not a vendor account).  Phase 2 moved the
# optional request filters one CTE downstream (_COHORT_FILTER_SQL over
# filtered_events) so the single active_events scan also feeds the unfiltered
# filter-options panel of the combined course-list query.
# spec 206: learner spine = all active MPLE users (ur.is_active), not just
# FieldSpecialist. The former EXISTS(specialist_360.identity) gate dropped every non-FieldSpecialist
# learner (CRM, B2C, ops, trainers); identity is no longer the inclusion test.
_ACTIVE_COHORT_PREDICATE_SQL = """
ur.is_active = TRUE
AND lex.employee_code IS NULL
AND (ur.email IS NULL OR ur.email NOT LIKE '%%@mple.ai')
""".strip()

# Optional request filters, applied to the materialized cohort columns of
# active_events (phase 2).  Semantics are identical to the former inline
# predicates: training/department were wave attributes already and
# manager/location are per-user registry attributes, so filtering one CTE
# later cannot change the rows of any wave that passes.
_COHORT_FILTER_SQL = """
(
    CAST(%(training_id)s AS TEXT) IS NULL
    OR training_name = CAST(%(training_id)s AS TEXT)
)
AND (
    CAST(%(department)s AS TEXT) IS NULL
    OR cohort_department = CAST(%(department)s AS TEXT)
)
AND (
    CAST(%(manager)s AS TEXT) IS NULL
    OR LOWER(cohort_manager_email) = LOWER(CAST(%(manager)s AS TEXT))
)
AND (
    CAST(%(location)s AS TEXT) IS NULL
    OR cohort_location = CAST(%(location)s AS TEXT)
)
""".strip()

_ACTIVE_EVENTS_SQL = f"""
SELECT
    mme.event_id,
    mme.specialist_id,
    mme.mple_user_id,
    mme.employee_code,
    mme.training_name,
    mme.training_published_at,
    mme.module_name,
    mme.module_type,
    mme.completed,
    mme.assigned_at,
    mme.completed_at,
    mme.raw_payload,
    mme.sync_run_id,
    mme.source_pull_id,
    mme.ingested_at,
    mme.refreshed_at,
    mme.score,
    mme.max_score,
    mme.attempts,
    mme.module_position,
    mme.is_current_curriculum,
    mme.module_identity,
    mme.max_attempts,
    mme.canonical_module_identity,
    -- training.academy_module_event_v has time_spent_seconds but it is NULL
    -- for every row (probed 2026-07-28), so override with explicit NULL to
    -- avoid ambiguity when this column is joined with other tables.
    -- The median-time panels select it downstream; NULL keeps those panels
    -- honest (no data) instead of raising UndefinedColumn and 500'ing.
    NULL::numeric AS time_spent_seconds,
    assignment_cohort.department_at_assignment AS cohort_department,
    assignment_cohort.department_at_assignment AS cohort_department_canonical,
    assignment_cohort.attribution_exact AS cohort_department_attribution_exact,
    assignment_cohort.attribution_source AS cohort_department_attribution_source,
    {_LOCATION_SQL} AS cohort_location,
    ur.reporting_manager_id AS cohort_manager_email
FROM training.academy_module_event_v mme
JOIN training.user_registry ur ON ur.mple_user_id = mme.mple_user_id
JOIN training.assignment_department_attribution_v assignment_cohort
  ON assignment_cohort.mple_user_id = mme.mple_user_id
 AND assignment_cohort.training_name = mme.training_name
 AND assignment_cohort.assigned_at = mme.assigned_at
LEFT JOIN TrainingAcademy.learner_exclusion_list lex ON lex.employee_code = ur.employee_code
WHERE {_ACTIVE_COHORT_PREDICATE_SQL}
  AND mme.is_current_curriculum = TRUE
""".strip()

# S8 reconciliation shared by every S2 metric.  Assignment waves come from the
# filtered active cohort, while the curriculum comes from the latest published
# current course rows across the organization.  Missing learner events for a
# newly-added position become explicit incomplete rows; renamed positions join
# by canonical identity.  The event view maps unambiguous legacy names to it.
# Phase 2: filtered_events sits between active_events and the reconciliation
# so the unfiltered cohort scan is reusable (filter options) while every
# metric panel still sees exactly the requested slice.
_RECONCILED_EVENTS_CTES_SQL = f"""
active_events AS (
    {_ACTIVE_EVENTS_SQL}
), filtered_events AS (
    SELECT *
      FROM active_events
     WHERE {_COHORT_FILTER_SQL}
), assignment_waves AS (
    SELECT training_name,
           mple_user_id,
           assigned_at,
           MAX(cohort_department) AS cohort_department,
           MAX(cohort_department_canonical) AS cohort_department_canonical,
           BOOL_AND(cohort_department_attribution_exact) AS cohort_department_attribution_exact,
           MAX(cohort_department_attribution_source) AS cohort_department_attribution_source,
           MAX(cohort_location) AS cohort_location,
           MAX(cohort_manager_email) AS cohort_manager_email
      FROM filtered_events
     GROUP BY training_name, mple_user_id, assigned_at
), course_curriculum AS (
    SELECT curriculum.*
      FROM training.current_curriculum_module_v curriculum
     WHERE EXISTS (
         SELECT 1
           FROM assignment_waves aw
          WHERE aw.training_name = curriculum.training_name
     )
), reconciled_events AS (
    SELECT aw.training_name,
           aw.mple_user_id,
           aw.assigned_at,
           aw.cohort_department,
           aw.cohort_department_canonical,
           aw.cohort_department_attribution_exact,
           aw.cohort_department_attribution_source,
           aw.cohort_location,
           aw.cohort_manager_email,
           curriculum.training_published_at,
           curriculum.module_identity,
           curriculum.module_position,
           curriculum.module_name,
           curriculum.module_type,
           COALESCE(event.completed, FALSE) AS completed,
           event.completed_at,
           event.score,
           event.max_score,
           event.attempts,
           -- Carried from active_events (see the note there); the
           -- avg-module-time panel reads it off reconciled_events.
           event.time_spent_seconds,
           COALESCE(event.raw_payload, '{{}}'::jsonb) AS raw_payload
      FROM assignment_waves aw
      JOIN course_curriculum curriculum USING (training_name)
      LEFT JOIN filtered_events event
        ON event.training_name = aw.training_name
       AND event.mple_user_id = aw.mple_user_id
       AND event.assigned_at = aw.assigned_at
       AND event.canonical_module_identity = curriculum.module_identity
)
""".strip()

# Filter-option aggregates over the UNFILTERED active cohort.  Shared by the
# standalone options query (cache-miss fallback) and the combined course-list
# statement (phase 2), so both return byte-identical option payloads.
_FILTER_OPTIONS_CTES_SQL = """
departments AS (
    SELECT DISTINCT cohort_department_canonical AS department
      FROM active_events
     WHERE NULLIF(cohort_department_canonical, '') IS NOT NULL
), locations AS (
    SELECT DISTINCT cohort_location AS location
      FROM active_events
     WHERE NULLIF(cohort_location, '') IS NOT NULL
), manager_emails AS (
    SELECT DISTINCT cohort_manager_email AS email
      FROM active_events
     WHERE NULLIF(cohort_manager_email, '') IS NOT NULL
), managers AS (
    SELECT me.email, COALESCE(NULLIF(mgr.name, ''), me.email) AS name
      FROM manager_emails me
      LEFT JOIN LATERAL (
          SELECT candidate.name
            FROM training.user_registry candidate
           WHERE LOWER(candidate.email) = LOWER(me.email)
           ORDER BY candidate.employee_code
           LIMIT 1
      ) mgr ON TRUE
)
""".strip()

_FILTER_OPTIONS_SELECT_SQL = """
(SELECT COALESCE(jsonb_agg(department ORDER BY department), '[]'::jsonb) FROM departments) AS departments,
    (SELECT COALESCE(jsonb_agg(location ORDER BY location), '[]'::jsonb) FROM locations) AS locations,
    (SELECT COALESCE(jsonb_agg(jsonb_build_object('email', email, 'name', name) ORDER BY name, email), '[]'::jsonb) FROM managers) AS managers
""".strip()

_FILTER_OPTIONS_SQL = f"""
WITH active_events AS (
    {_ACTIVE_EVENTS_SQL}
), {_FILTER_OPTIONS_CTES_SQL}
SELECT
    {_FILTER_OPTIONS_SELECT_SQL}
"""


# PW2 (C2) backfills score/max_score/attempts. COALESCE keeps the read correct
# during the migration and preserves S5's latest attempt representation.
# Phase 2: the final SELECT returns ONE row — the course rollup as a jsonb
# array plus the filter-options payload — so list + options cost a single
# cohort scan and a single round-trip (options stay unfiltered, as before).
_COURSE_LIST_SQL = f"""
WITH {_RECONCILED_EVENTS_CTES_SQL}, current_events AS (
    SELECT DISTINCT ON (training_name, mple_user_id, module_identity) *
      FROM reconciled_events
     ORDER BY training_name, mple_user_id, module_identity, assigned_at DESC
), course_rollup AS (
    SELECT training_name,
           COUNT(*) AS headcount_assigned,
           COUNT(*) FILTER (WHERE has_activity) AS headcount_adopted,
           COUNT(*) FILTER (
               WHERE ladder_level IN ('expert_certified', 'completed')
           ) AS headcount_completed,
           COUNT(*) FILTER (WHERE ladder_level = 'expert_certified') AS headcount_certified,
           ROUND(100.0 * COUNT(*) FILTER (WHERE has_activity) / NULLIF(COUNT(*), 0), 2) AS pct_adopted,
           ROUND(100.0 * COUNT(*) FILTER (
               WHERE ladder_level IN ('expert_certified', 'completed')
           ) / NULLIF(COUNT(*), 0), 2) AS pct_completed,
           ROUND(100.0 * COUNT(*) FILTER (WHERE ladder_level = 'expert_certified') / NULLIF(COUNT(*), 0), 2) AS pct_certified,
           ROUND(AVG(avg_score), 2) AS avg_score,
           JSONB_BUILD_OBJECT(
               'expert_certified', COUNT(*) FILTER (WHERE ladder_level = 'expert_certified'),
               'completed', COUNT(*) FILTER (WHERE ladder_level = 'completed'),
               'incomplete', COUNT(*) FILTER (WHERE ladder_level = 'incomplete'),
               'not_started', COUNT(*) FILTER (WHERE ladder_level = 'not_started')
           ) AS ladder_counts,
           ROUND((
               percentile_cont(0.5) WITHIN GROUP (
                   ORDER BY EXTRACT(EPOCH FROM (completed_at - assigned_at)) / 86400.0
               ) FILTER (
                   WHERE ladder_level = 'expert_certified'
                     AND completed_at IS NOT NULL
                     AND completed_at >= assigned_at
               )
           )::numeric, 2) AS median_days,
           ROUND((
               percentile_cont(0.5) WITHIN GROUP (
                   ORDER BY COALESCE(time_spent_seconds, 0)
               ) FILTER (
                   WHERE COALESCE(time_spent_seconds, 0) > 0
               )
           )::numeric, 0)::int AS median_time_spent_seconds
    FROM (
        SELECT DISTINCT ON (training_name, mple_user_id) wave_levels.*
        FROM (
            -- Two nesting levels, not one: a SELECT-list alias is not visible
            -- to sibling expressions in the same SELECT, so `activity` must be
            -- projected by an inner query before LADDER_CASE_SQL can read it.
            SELECT wave_activity.*, {LADDER_CASE_SQL} AS ladder_level
            FROM (
                SELECT wave_rollups.*,
                       CASE WHEN has_activity THEN 1 ELSE 0 END AS activity
                FROM (
                SELECT training_name, mple_user_id, assigned_at,
                       ROUND(AVG(COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)), 2) AS avg_score,
                       COUNT(*) FILTER (WHERE module_type NOT IN ('assessment','evaluation')) AS content_total,
                       COUNT(*) FILTER (WHERE module_type NOT IN ('assessment','evaluation') AND completed) AS content_completed,
                       COUNT(*) FILTER (WHERE module_type IN ('assessment','evaluation')) AS total_assessments,
                       COUNT(*) FILTER (WHERE module_type IN ('assessment','evaluation') AND completed) AS assessments_completed,
                       -- 4-tier ladder input. Replaces the retired 5-tier
                       -- certified_count / distinction_count pair, which
                       -- referenced certified_min / distinction_min
                       -- placeholders that _params() never supplied — every
                       -- call raised "query parameter missing" and 500'd.
                       COUNT(*) FILTER (WHERE module_type IN ('assessment','evaluation')
                            AND COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)
                              / NULLIF(COALESCE(NULLIF(raw_payload ->> 'max_score', '')::numeric, 100), 0) >= 0.95
                       ) AS expert_certified_count,
                       BOOL_OR(
                           completed
                           OR completed_at IS NOT NULL
                           OR COALESCE(attempts, NULLIF(raw_payload ->> 'attempts', '')::numeric::int, 0) > 0
                           OR COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric) IS NOT NULL
                       ) AS has_activity,
                       MAX(completed_at) FILTER (WHERE completed) AS completed_at,
                       -- Per-wave total, read by the median-time panel above.
                       -- Always NULL today (see the reconciled_events note).
                       SUM(time_spent_seconds) AS time_spent_seconds
                      FROM filtered_events
                     GROUP BY training_name, mple_user_id, assigned_at
                ) wave_rollups
            ) wave_activity
        ) wave_levels
        ORDER BY training_name, mple_user_id, assigned_at DESC
    ) current_people
    GROUP BY training_name
), course_modules AS (
    SELECT training_name, COUNT(DISTINCT module_identity) AS module_count
      FROM current_events
     GROUP BY training_name
), module_rollup AS (
    SELECT training_name, module_type, COUNT(DISTINCT module_identity) AS count,
           COUNT(*) AS assignment_count,
           COUNT(*) FILTER (WHERE completed) AS completed_count,
           ROUND(100.0 * COUNT(*) FILTER (WHERE completed) / NULLIF(COUNT(*), 0), 2) AS pct_completed,
           COALESCE(SUM(COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)), 0) AS score_sum,
           COUNT(COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)) AS score_count,
           ROUND(AVG(COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)), 2) AS avg_score
    FROM current_events GROUP BY training_name, module_type
), course_rows AS (
    SELECT c.training_name, cm.module_count, c.headcount_assigned,
           c.headcount_adopted, c.headcount_completed, c.headcount_certified,
           c.pct_adopted, c.pct_completed, c.pct_certified, c.avg_score,
           c.ladder_counts, c.median_days, c.median_time_spent_seconds,
           COALESCE(jsonb_agg(jsonb_build_object('module_type', m.module_type, 'count', m.count,
               'assignment_count', m.assignment_count, 'completed_count', m.completed_count,
               'pct_completed', m.pct_completed, 'score_sum', m.score_sum,
               'score_count', m.score_count, 'avg_score', m.avg_score) ORDER BY m.module_type)
               FILTER (WHERE m.module_type IS NOT NULL), '[]'::jsonb) AS modules
    FROM course_rollup c
    JOIN course_modules cm USING (training_name)
    LEFT JOIN module_rollup m USING (training_name)
    GROUP BY c.training_name, cm.module_count, c.headcount_assigned,
             c.headcount_adopted, c.headcount_completed, c.headcount_certified,
             c.pct_adopted, c.pct_completed, c.pct_certified, c.avg_score,
             c.ladder_counts, c.median_days, c.median_time_spent_seconds
), {_FILTER_OPTIONS_CTES_SQL}
SELECT
    (SELECT COALESCE(jsonb_agg(to_jsonb(course_rows) ORDER BY course_rows.training_name), '[]'::jsonb) FROM course_rows) AS courses,
    {_FILTER_OPTIONS_SELECT_SQL}
"""

# Phase 2: all six LLD §1.3 panels in ONE statement.  The retired per-panel
# queries (_DETAIL/_MODULES/_DEPARTMENT/_TRENDS/_VELOCITY/_MONTHLY) each
# rebuilt the reconciliation CTE; here reconciled_events materializes once and
# every panel reads it through the shared waves/ladder/current_people
# projections.  Panel SQL is verbatim from the retired queries — same FILTER
# clauses, percentile_cont, generate_series bucketing, ladder CASE — only the
# final SELECT changed: one row of jsonb panels, decoded by psycopg into dicts.
_DETAIL_BUNDLE_SQL = f"""
WITH {_RECONCILED_EVENTS_CTES_SQL}, waves AS (
    SELECT mple_user_id,
           assigned_at,
           COALESCE(NULLIF(cohort_department_canonical, ''), 'Unknown') AS department,
           COUNT(*) FILTER (WHERE module_type NOT IN ('assessment', 'evaluation')) AS content_total,
           COUNT(*) FILTER (WHERE module_type NOT IN ('assessment', 'evaluation') AND completed) AS content_completed,
           COUNT(*) FILTER (WHERE module_type IN ('assessment', 'evaluation')) AS total_assessments,
           COUNT(*) FILTER (WHERE module_type IN ('assessment', 'evaluation') AND completed) AS assessments_completed,
           COUNT(*) FILTER (WHERE module_type IN ('assessment', 'evaluation')
              AND COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)
                / NULLIF(COALESCE(NULLIF(raw_payload ->> 'max_score', '')::numeric, 100), 0) >= 0.95
           ) AS expert_certified_count,
           BOOL_OR(
               completed
               OR completed_at IS NOT NULL
               OR COALESCE(attempts, NULLIF(raw_payload ->> 'attempts', '')::numeric::int, 0) > 0
               OR COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric) IS NOT NULL
           ) AS has_activity,
           MAX(completed_at) FILTER (WHERE completed) AS completed_at,
           MAX(completed_at) FILTER (
               WHERE module_type NOT IN ('assessment','evaluation') AND completed
           ) AS content_completed_at,
           MAX(completed_at) FILTER (
               WHERE module_type IN ('assessment','evaluation') AND completed
           ) AS assessment_completed_at,
           ROUND(AVG(COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)), 2) AS avg_score,
           ROUND(AVG(COALESCE(time_spent_seconds, 0)), 2) AS avg_module_time_spent_seconds,
           BOOL_AND(cohort_department_attribution_exact) AS attribution_exact
    FROM reconciled_events
    GROUP BY mple_user_id, assigned_at, COALESCE(NULLIF(cohort_department_canonical, ''), 'Unknown')
), waves_activity AS (
    -- Separate CTE, not a sibling alias: LADDER_CASE_SQL reads `activity`, and
    -- a SELECT-list alias is not visible within its own SELECT.
    SELECT waves.*, CASE WHEN has_activity THEN 1 ELSE 0 END AS activity
    FROM waves
), ladder AS (
    SELECT *, {LADDER_CASE_SQL} AS ladder_level
    FROM waves_activity
), current_people AS (
    SELECT DISTINCT ON (mple_user_id) *
      FROM ladder
     ORDER BY mple_user_id, assigned_at DESC
), detail_panel AS (
    SELECT COUNT(*) AS headcount_assigned,
           COUNT(*) FILTER (WHERE has_activity) AS headcount_adopted,
           COUNT(*) FILTER (WHERE ladder_level IN ('expert_certified', 'completed')) AS headcount_completed,
           COUNT(*) FILTER (WHERE ladder_level = 'expert_certified') AS headcount_certified,
           COUNT(*) FILTER (WHERE ladder_level = 'not_started') AS ladder_not_started,
           COUNT(*) FILTER (WHERE ladder_level = 'incomplete') AS ladder_incomplete,
           COUNT(*) FILTER (WHERE ladder_level = 'completed') AS ladder_completed,
           COUNT(*) FILTER (WHERE ladder_level = 'expert_certified') AS ladder_expert_certified,
           ROUND(100.0 * COUNT(*) FILTER (WHERE has_activity) / NULLIF(COUNT(*), 0), 2) AS pct_adopted,
           ROUND(100.0 * COUNT(*) FILTER (WHERE ladder_level IN ('expert_certified', 'completed')) / NULLIF(COUNT(*), 0), 2) AS pct_completed,
           ROUND(AVG(avg_score), 2) AS avg_score,
           ROUND((
               percentile_cont(0.5) WITHIN GROUP (
                   ORDER BY COALESCE(avg_module_time_spent_seconds, 0)
               ) FILTER (
                   WHERE COALESCE(avg_module_time_spent_seconds, 0) > 0
               )
           )::numeric, 0)::int AS median_time_spent_seconds
    FROM current_people
), current_events AS (
    SELECT DISTINCT ON (training_name, mple_user_id, module_identity) *
      FROM reconciled_events
     ORDER BY training_name, mple_user_id, module_identity, assigned_at DESC
), modules_panel AS (
    SELECT module_identity, module_position, module_name, module_type,
           COUNT(*) AS assignment_count,
           COUNT(*) FILTER (WHERE completed) AS completed_count,
           ROUND(100.0 * COUNT(*) FILTER (WHERE completed) / NULLIF(COUNT(*), 0), 2) AS pct_completed,
           SUM(COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)) AS score_sum,
           COUNT(COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)) AS score_count,
           ROUND(AVG(COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)), 2) AS avg_score
    FROM current_events
    GROUP BY module_identity, module_position, module_name, module_type
), department_panel AS (
    SELECT department,
           COUNT(*) AS headcount_assigned,
           COUNT(*) FILTER (WHERE has_activity) AS headcount_adopted,
           COUNT(*) FILTER (
               WHERE ladder_level IN ('expert_certified', 'completed')
           ) AS headcount_completed,
           ROUND(100.0 * COUNT(*) FILTER (WHERE has_activity) / NULLIF(COUNT(*), 0), 2) AS pct_adopted,
           ROUND(100.0 * COUNT(*) FILTER (
               WHERE ladder_level IN ('expert_certified', 'completed')
           ) / NULLIF(COUNT(*), 0), 2) AS pct_completed,
           COUNT(*) FILTER (WHERE attribution_exact) AS attribution_exact_count,
           COUNT(*) AS attribution_total_count,
           ROUND(
               100.0 * COUNT(*) FILTER (WHERE attribution_exact) / NULLIF(COUNT(*), 0),
               2
           ) AS attribution_coverage_pct
      FROM current_people
     GROUP BY department
), trend_weeks AS (
    SELECT generate_series(date_trunc('week', NOW()) - interval '11 weeks', date_trunc('week', NOW()), interval '1 week')::date AS period_date
), trend_events AS (
    SELECT mple_user_id, assigned_at, module_type, completed, completed_at,
           COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric) AS score,
           COALESCE(NULLIF(raw_payload ->> 'max_score', '')::numeric, 100) AS max_score
      FROM reconciled_events
), trend_bucketed AS (
    SELECT w.period_date, e.mple_user_id, e.assigned_at,
           COUNT(*) FILTER (WHERE e.module_type NOT IN ('assessment','evaluation')) AS content_total,
           COUNT(*) FILTER (WHERE e.module_type NOT IN ('assessment','evaluation') AND e.completed AND e.completed_at::date <= w.period_date) AS content_completed,
           COUNT(*) FILTER (WHERE e.module_type IN ('assessment','evaluation')) AS total_assessments,
           COUNT(*) FILTER (WHERE e.module_type IN ('assessment','evaluation') AND e.completed AND e.completed_at::date <= w.period_date) AS assessments_completed,
           -- 4-tier ladder input (see the note on _COURSE_LIST_SQL).
           COUNT(*) FILTER (WHERE e.module_type IN ('assessment','evaluation') AND e.completed AND e.completed_at::date <= w.period_date
                AND e.score / NULLIF(e.max_score, 0) >= 0.95) AS expert_certified_count,
           -- As-of activity: any module completed by period_date. The wave-level
           -- has_activity flag is not available at a point in time, so the
           -- as-of completion count is the trend equivalent.
           COUNT(*) FILTER (WHERE e.completed AND e.completed_at::date <= w.period_date) AS activity
      FROM trend_weeks w
      JOIN trend_events e ON e.assigned_at::date <= w.period_date
     GROUP BY w.period_date, e.mple_user_id, e.assigned_at
), trend_levels AS (
    SELECT period_date, mple_user_id, assigned_at, {LADDER_CASE_SQL} AS ladder_level
      FROM trend_bucketed
), trend_current AS (
    SELECT DISTINCT ON (period_date, mple_user_id)
           period_date, mple_user_id, assigned_at, ladder_level
      FROM trend_levels
     ORDER BY period_date, mple_user_id, assigned_at DESC
), trend_counts AS (
    SELECT period_date, ladder_level, COUNT(*) AS headcount
      FROM trend_current
     GROUP BY period_date, ladder_level
), trends_panel AS (
    SELECT period_date,
           ladder_level,
           headcount,
           ROUND(
               100.0 * headcount / NULLIF(SUM(headcount) OVER (PARTITION BY period_date), 0),
               2
           ) AS pct_of_assigned
      FROM trend_counts
), completed_waves AS (
    SELECT *,
           GREATEST(content_completed_at, assessment_completed_at) AS final_completed_at
      FROM current_people
), metric_events AS (
    -- from_level/to_level are FUNNEL HOP LABELS for the velocity panel, not
    -- ladder tiers: 'Assignment' is the journey start, never compared against
    -- ladder_level. Named to avoid colliding with the retired 'Assigned' tier.
    SELECT 0 AS hop_order,
           'Content complete'::text AS ladder_level,
           'Assignment'::text AS from_level,
           'Content complete'::text AS to_level,
           EXTRACT(EPOCH FROM (content_completed_at - assigned_at)) / 86400.0 AS days
      FROM completed_waves
     WHERE content_total > 0
       AND content_completed = content_total
       AND content_completed_at >= assigned_at
    UNION ALL
    SELECT 1,
           'Assessments complete',
           'Content complete',
           'Assessments complete',
           EXTRACT(EPOCH FROM (assessment_completed_at - content_completed_at)) / 86400.0
      FROM completed_waves
     WHERE content_total > 0
       AND content_completed = content_total
       AND total_assessments > 0
       AND assessments_completed = total_assessments
       AND assessment_completed_at >= content_completed_at
    UNION ALL
    SELECT 2,
           ladder_level,
           'Assignment',
           ladder_level,
           EXTRACT(EPOCH FROM (final_completed_at - assigned_at)) / 86400.0
      FROM completed_waves
    WHERE final_completed_at >= assigned_at
       AND ladder_level IN ('expert_certified','completed')
), trickle_down_events AS (
    SELECT EXTRACT(EPOCH FROM (final_completed_at - assigned_at)) / 86400.0 AS days
      FROM completed_waves
     WHERE final_completed_at >= assigned_at
       AND ladder_level IN ('expert_certified','completed')
), velocity_distributions AS (
    SELECT hop_order,
           ladder_level,
           from_level,
           to_level,
           COUNT(*) AS sample_size,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY days) AS median_days,
           percentile_cont(0.9) WITHIN GROUP (ORDER BY days) AS p90_days,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY days) AS p95_days
      FROM metric_events
     GROUP BY hop_order, ladder_level, from_level, to_level
    UNION ALL
    SELECT 3 AS hop_order,
           'Completed or better'::text AS ladder_level,
           'Assignment'::text AS from_level,
           'Completed or better'::text AS to_level,
           COUNT(*) AS sample_size,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY days) AS median_days,
           percentile_cont(0.9) WITHIN GROUP (ORDER BY days) AS p90_days,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY days) AS p95_days
      FROM trickle_down_events
), months AS (
    SELECT generate_series(
               date_trunc('month', MIN(assigned_at)),
               date_trunc('month', NOW()),
               interval '1 month'
           )::date AS month_date
      FROM reconciled_events
), month_bucketed AS (
    SELECT m.month_date,
           e.mple_user_id,
           e.assigned_at,
           COUNT(*) FILTER (WHERE e.module_type NOT IN ('assessment','evaluation')) AS content_total,
           COUNT(*) FILTER (
               WHERE e.module_type NOT IN ('assessment','evaluation')
                 AND e.completed
                 AND e.completed_at < m.month_date + interval '1 month'
           ) AS content_completed,
           COUNT(*) FILTER (WHERE e.module_type IN ('assessment','evaluation')) AS total_assessments,
           COUNT(*) FILTER (
               WHERE e.module_type IN ('assessment','evaluation')
                 AND e.completed
                 AND e.completed_at < m.month_date + interval '1 month'
           ) AS assessments_completed,
           -- 4-tier ladder input (see the note on _COURSE_LIST_SQL).
           COUNT(*) FILTER (
               WHERE e.module_type IN ('assessment','evaluation')
                 AND e.completed
                 AND e.completed_at < m.month_date + interval '1 month'
                 AND COALESCE(e.score, NULLIF(e.raw_payload ->> 'score', '')::numeric)
                   / NULLIF(COALESCE(NULLIF(e.raw_payload ->> 'max_score', '')::numeric, 100), 0) >= 0.95
           ) AS expert_certified_count,
           -- As-of activity (see the note on trend_bucketed).
           COUNT(*) FILTER (
               WHERE e.completed
                 AND e.completed_at < m.month_date + interval '1 month'
           ) AS activity
      FROM months m
      JOIN reconciled_events e
        ON e.assigned_at < m.month_date + interval '1 month'
     GROUP BY m.month_date, e.mple_user_id, e.assigned_at
), month_levels AS (
    SELECT month_date, mple_user_id, assigned_at,
           {LADDER_CASE_SQL} AS ladder_level
      FROM month_bucketed
), month_current AS (
    SELECT DISTINCT ON (month_date, mple_user_id)
           month_date, mple_user_id, assigned_at, ladder_level
      FROM month_levels
     ORDER BY month_date, mple_user_id, assigned_at DESC
), month_raw_counts AS (
    SELECT month_date,
           ladder_level,
           COUNT(*) AS n
      FROM month_current
     GROUP BY month_date, ladder_level
), ladder_levels(ladder_level) AS (
    VALUES ('expert_certified'), ('completed'), ('incomplete'), ('not_started')
), month_dense_counts AS (
    SELECT months.month_date,
           ladder_levels.ladder_level,
           COALESCE(month_raw_counts.n, 0) AS n
      FROM months
     CROSS JOIN ladder_levels
     LEFT JOIN month_raw_counts
       ON month_raw_counts.month_date = months.month_date
      AND month_raw_counts.ladder_level = ladder_levels.ladder_level
), month_percentages AS (
    SELECT month_date,
           ladder_level,
           ROUND(100.0 * n / NULLIF(SUM(n) OVER (PARTITION BY month_date), 0), 2) AS pct_of_month
      FROM month_dense_counts
), monthly_panel AS (
    SELECT month_date,
           ladder_level,
           pct_of_month,
           ROUND(
               pct_of_month - LAG(pct_of_month) OVER (
                   PARTITION BY ladder_level ORDER BY month_date
               ),
               2
           ) AS mom_delta_pct_points
      FROM month_percentages
), module_funnel_raw AS (
    -- For each module position in order, count cumulative people who finished
    -- that module or earlier (anyone completing module N must have completed N-1 first).
    -- "Finished" shares the ladder's basis so the last row equals the Completed
    -- card: content modules need completed=TRUE, while an assessment counts once
    -- attempted with a recorded score — MPLE leaves completed=FALSE on passed
    -- assessments whose flag never flips (observed prod 2026-08-24: a learner
    -- with score 90, attempts 2, completed FALSE counted as course-complete by
    -- the ladder but invisible to a strict completed-only funnel).
    SELECT module_position,
           module_name,
           COUNT(DISTINCT mple_user_id) FILTER (WHERE finished_position >= module_position) AS people_finished
      FROM (
        SELECT mple_user_id, module_position, module_name,
               MAX(module_position) FILTER (
                   WHERE completed
                      OR (module_type IN ('assessment', 'evaluation')
                          AND (COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric) IS NOT NULL
                               OR COALESCE(attempts, NULLIF(raw_payload ->> 'attempts', '')::numeric::int, 0) > 0))
               ) OVER (PARTITION BY mple_user_id) AS finished_position
          FROM current_events
      ) subq
     WHERE finished_position IS NOT NULL
     GROUP BY module_position, module_name
     ORDER BY module_position
), module_funnel_panel AS (
    SELECT module_position,
           module_name,
           people_finished,
           LAG(people_finished, 1) OVER (ORDER BY module_position) AS previous_finished,
           COALESCE(people_finished - LAG(people_finished, 1) OVER (ORDER BY module_position), NULL) AS drop_from_previous
      FROM module_funnel_raw
), score_bands_raw AS (
    -- Calculate distribution across score bands: >=90, 70-89, 50-69, <50
    SELECT
           COUNT(*) FILTER (WHERE score >= 90) AS band_ge_90,
           COUNT(*) FILTER (WHERE score >= 70 AND score < 90) AS band_70_89,
           COUNT(*) FILTER (WHERE score >= 50 AND score < 70) AS band_50_69,
           COUNT(*) FILTER (WHERE score < 50) AS band_lt_50,
           COUNT(*) AS scored_count,
           ROUND(AVG(score), 2) AS avg_score,
           ROUND(AVG(attempts), 2) AS avg_attempts
      FROM (
        SELECT COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric) AS score,
               COALESCE(attempts, NULLIF(raw_payload ->> 'attempts', '')::numeric::int) AS attempts
          FROM current_events
         WHERE module_type IN ('assessment', 'evaluation')
           AND COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric) IS NOT NULL
      ) score_data
), score_bands_panel AS (
    SELECT jsonb_build_object(
        'band_ge_90', band_ge_90,
        'band_70_89', band_70_89,
        'band_50_69', band_50_69,
        'band_lt_50', band_lt_50,
        'avg_score', avg_score,
        'avg_attempts', avg_attempts,
        'scored_count', scored_count
    ) AS score_bands_obj
      FROM score_bands_raw
), certification_split_panel AS (
    SELECT jsonb_build_object(
        'ladder_not_started', ladder_not_started,
        'ladder_incomplete', ladder_incomplete,
        'ladder_completed', ladder_completed,
        'ladder_expert_certified', ladder_expert_certified
    ) AS certification_split_obj
      FROM detail_panel
)
SELECT
    (SELECT to_jsonb(detail_panel) FROM detail_panel) AS detail,
    (SELECT COALESCE(jsonb_agg(to_jsonb(modules_panel) ORDER BY modules_panel.module_position NULLS LAST, modules_panel.module_name, modules_panel.module_type), '[]'::jsonb) FROM modules_panel) AS modules,
    (SELECT COALESCE(jsonb_agg(to_jsonb(department_panel) ORDER BY department_panel.headcount_assigned DESC, department_panel.department), '[]'::jsonb) FROM department_panel) AS department,
    (SELECT COALESCE(jsonb_agg(to_jsonb(trends_panel) ORDER BY trends_panel.period_date, trends_panel.ladder_level), '[]'::jsonb) FROM trends_panel) AS trends,
    (SELECT COALESCE(jsonb_agg(jsonb_build_object(
        'ladder_level', ladder_level,
        'from_level', from_level,
        'to_level', to_level,
        'sample_size', sample_size,
        'median_days', median_days,
        'p90_days', p90_days,
        'p95_days', p95_days
    ) ORDER BY hop_order, ladder_level), '[]'::jsonb) FROM velocity_distributions) AS velocity,
    (SELECT COALESCE(jsonb_agg(to_jsonb(monthly_panel) ORDER BY monthly_panel.month_date, monthly_panel.ladder_level), '[]'::jsonb) FROM monthly_panel) AS monthly,
    (SELECT COALESCE(jsonb_agg(jsonb_build_object(
        'module_position', module_position,
        'module_name', module_name,
        'people_finished', people_finished,
        'drop_from_previous', drop_from_previous
    ) ORDER BY module_position), '[]'::jsonb) FROM module_funnel_panel) AS module_funnel,
    (SELECT score_bands_obj FROM score_bands_panel) AS score_bands,
    (SELECT certification_split_obj FROM certification_split_panel) AS certification_split
"""

# Per-learner roster for one course (Course.tsx learner table): the LATEST
# assignment wave per learner off the shared reconciliation, laddered with the
# same LADDER_CASE_SQL the detail bundle uses.  completed_at mirrors the
# bundle's completion decision — NULL until every content module is complete.
# hub_name comes off specialist.master via LATERAL: emp_id is NON-unique there
# (297 emp_ids carry duplicate rows in prod — see learner_service), so a plain
# join would fan the roster out; LATERAL picks exactly one hub per learner,
# preferring the live row.
_TRAINING_LEARNERS_SQL = f"""
WITH {_RECONCILED_EVENTS_CTES_SQL}, learner_waves AS (
    SELECT mple_user_id,
           assigned_at,
           COALESCE(NULLIF(MAX(cohort_department), ''), 'Unknown') AS department,
           COUNT(*) FILTER (WHERE module_type NOT IN ('assessment','evaluation')) AS content_total,
           COUNT(*) FILTER (WHERE module_type NOT IN ('assessment','evaluation') AND completed) AS content_completed,
           COUNT(*) FILTER (WHERE module_type IN ('assessment','evaluation')) AS total_assessments,
           COUNT(*) FILTER (WHERE module_type IN ('assessment','evaluation') AND completed) AS assessments_completed,
           -- 4-tier ladder input (see the note on _COURSE_LIST_SQL).
           COUNT(*) FILTER (WHERE module_type IN ('assessment','evaluation')
                AND COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)
                  / NULLIF(COALESCE(NULLIF(raw_payload ->> 'max_score', '')::numeric, 100), 0) >= 0.95
           ) AS expert_certified_count,
           BOOL_OR(
               completed
               OR completed_at IS NOT NULL
               OR COALESCE(attempts, NULLIF(raw_payload ->> 'attempts', '')::numeric::int, 0) > 0
               OR COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric) IS NOT NULL
           ) AS has_activity,
           MAX(completed_at) FILTER (
               WHERE module_type NOT IN ('assessment','evaluation') AND completed
           ) AS content_completed_at,
           ROUND(AVG(
               100.0 * COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)
                 / NULLIF(COALESCE(NULLIF(raw_payload ->> 'max_score', '')::numeric, 100), 0)
           ) FILTER (
               WHERE module_type IN ('assessment','evaluation')
                 AND COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric) IS NOT NULL
           ), 2) AS avg_score,
           MAX(COALESCE(attempts, NULLIF(raw_payload ->> 'attempts', '')::numeric::int)) FILTER (
               WHERE module_type IN ('assessment','evaluation')
           ) AS attempts
      FROM reconciled_events
     GROUP BY mple_user_id, assigned_at
), latest_waves AS (
    SELECT DISTINCT ON (mple_user_id) *
      FROM learner_waves
     ORDER BY mple_user_id, assigned_at DESC
), latest_wave_activity AS (
    -- Separate CTE, not a sibling alias: LADDER_CASE_SQL reads `activity`, and
    -- a SELECT-list alias is not visible within its own SELECT.
    SELECT latest_waves.*, CASE WHEN has_activity THEN 1 ELSE 0 END AS activity
      FROM latest_waves
)
SELECT ur.employee_code,
       ur.name AS learner_name,
       lw.department,
       hub.hub_name,
       {LADDER_CASE_SQL} AS ladder_level,
       lw.assigned_at,
       CASE
           WHEN lw.content_total > 0 AND lw.content_completed = lw.content_total
           THEN lw.content_completed_at
       END AS completed_at,
       COALESCE(ROUND(
           100.0 * (lw.content_completed + lw.assessments_completed)
           / NULLIF(lw.content_total + lw.total_assessments, 0),
           2
       ), 0) AS completion_pct,
       lw.avg_score,
       lw.attempts
  FROM latest_wave_activity lw
  JOIN training.user_registry ur ON ur.mple_user_id = lw.mple_user_id
  LEFT JOIN LATERAL (
      SELECT m.hub_name
        FROM specialist.master m
       WHERE m.emp_id = ur.employee_code
         AND NULLIF(m.hub_name, '') IS NOT NULL
       ORDER BY (m.status = 'active' AND m.is_deleted = FALSE) DESC, m.specialist_id DESC
       LIMIT 1
  ) hub ON TRUE
 ORDER BY completion_pct ASC, ur.name, ur.employee_code
"""


def _rows(cur: Any) -> list[dict[str, Any]]:
    return [dict(zip([d[0] for d in cur.description], row, strict=False)) for row in cur.fetchall()]


def _clean_filter(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _params(
    training_id: str | None,
    *,
    department: str | None = None,
    manager: str | None = None,
    location: str | None = None,
) -> dict[str, Any]:
    return {
        "training_id": _clean_filter(training_id),
        "department": _clean_filter(department),
        "manager": _clean_filter(manager),
        "location": _clean_filter(location),
    }


def _last_synced_at(cur: Any):
    return last_successful_module_sync_at(cur)


def _filter_options_cache_key() -> str | None:
    """Return the watermark-keyed filter-options cache key, or None to bypass.

    None means compute live: cache disabled, or the freshness watermark is
    unavailable (the live path then behaves exactly as before — this function
    never raised on a missing watermark and still does not).
    """
    if cache_disabled():
        return None
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                synced = _last_synced_at(cur)
    except Exception:
        return None
    return response_key("training_filter_options", synced)


def _normalize_options(payload: dict[str, Any]) -> dict[str, list[Any]]:
    return {
        "departments": list(payload["departments"] or []),
        "locations": list(payload["locations"] or []),
        "managers": list(payload["managers"] or []),
    }


def get_training_filter_options(precomputed: dict[str, Any] | None = None) -> dict[str, list[Any]]:
    """Return live department/location/manager options from the S2 cohort.

    *precomputed* is the options payload of the combined course-list scan
    (phase 2): it skips the fallback query but is still written through to the
    same watermark-keyed cache, so key/TTL/bypass wiring is unchanged.
    """
    cache_key = _filter_options_cache_key()
    if precomputed is not None:
        result = _normalize_options(precomputed)
        if cache_key is not None:
            set_cached(cache_key, result, TTL_FILTER_OPTIONS)
        return result
    if cache_key is not None:
        cached = get_cached(cache_key)
        if cached is not None:
            return cached
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_FILTER_OPTIONS_SQL, _params(None))
            options = _rows(cur)[0]
    result = _normalize_options(options)
    if cache_key is not None:
        set_cached(cache_key, result, TTL_FILTER_OPTIONS)
    return result


def get_training_list_with_options(
    *,
    department: str | None = None,
    manager: str | None = None,
    location: str | None = None,
) -> tuple[TrainingListResponse, dict[str, list[Any]]]:
    """Return the LLD §1.2 course list plus the live filter-options payload.

    Phase 2: _COURSE_LIST_SQL is one statement — course rows and the
    unfiltered department/location/manager options come back in a single row
    of jsonb columns off a single cohort scan.
    """
    params = _params(None, department=department, manager=manager, location=location)
    with pg_conn() as conn, conn.transaction():
        with conn.cursor() as cur:
            # The 3-column join to assignment_department_attribution_v makes the
            # planner estimate ~2 rows for a ~64k-row cohort; with nested loops or
            # merge joins it compares ~41M row pairs and never finishes inside the
            # statement_timeout (PG 18, 2026-11-18). Hash joins run it in ~7s.
            cur.execute("SET LOCAL enable_nestloop = off")
            cur.execute("SET LOCAL enable_mergejoin = off")
            cur.execute(_COURSE_LIST_SQL, params)
            payload = _rows(cur)[0]
            synced = _last_synced_at(cur)
    response = TrainingListResponse(
        last_synced_at=synced,
        trainings=[_training_list_item(row) for row in (payload["courses"] or [])],
    )
    return response, _normalize_options(payload)


def get_training_list(
    *,
    department: str | None = None,
    manager: str | None = None,
    location: str | None = None,
) -> TrainingListResponse:
    """Return all active-denominator courses for LLD §1.2."""
    response, _ = get_training_list_with_options(
        department=department,
        manager=manager,
        location=location,
    )
    return response


def _training_list_item(row: dict[str, Any]) -> TrainingListItem:
    """Map one S2 row while enforcing exact ladder reconciliation."""
    raw_counts = dict(row["ladder_counts"] or {})
    if set(raw_counts) != set(_LIST_LADDER_LEVELS):
        raise RuntimeError("training list ladder counts are not an exact " f"{len(_LIST_LADDER_LEVELS)}-level map")
    ladder_counts = {level: int(raw_counts[level] or 0) for level in _LIST_LADDER_LEVELS}
    assigned = int(row["headcount_assigned"] or 0)
    if sum(ladder_counts.values()) != assigned:
        raise RuntimeError("training list ladder counts do not reconcile")

    return TrainingListItem(
        training_id=row["training_name"],
        training_name=row["training_name"],
        # NEEDS_LIVE_WIRE: category/audience have no versioned live source.
        category=None,
        audience=[],
        module_count=int(row["module_count"]),
        headcount_assigned=assigned,
        headcount_adopted=int(row["headcount_adopted"] or 0),
        headcount_completed=int(row["headcount_completed"] or 0),
        headcount_certified=int(row["headcount_certified"] or 0),
        pct_adopted=float(row["pct_adopted"] or 0),
        pct_completed=float(row["pct_completed"] or 0),
        pct_certified=float(row["pct_certified"] or 0),
        avg_score=float(row["avg_score"]) if row["avg_score"] is not None else None,
        ladder_counts=ladder_counts,
        median_days=float(row["median_days"]) if row["median_days"] is not None else None,
        modules=[ModuleBreakdown(**module) for module in (row["modules"] or [])],
    )


def _module_type_breakdowns(rows: list[dict[str, Any]]) -> list[ModuleBreakdown]:
    """Preserve current wire shape while detail SQL stays at module-name grain."""
    grouped: dict[str, dict[str, float | int]] = {}
    for row in rows:
        module_type = str(row["module_type"])
        bucket = grouped.setdefault(
            module_type,
            {"count": 0, "assigned": 0, "completed": 0, "score_sum": 0.0, "score_count": 0},
        )
        bucket["count"] += 1
        bucket["assigned"] += int(row["assignment_count"] or 0)
        bucket["completed"] += int(row["completed_count"] or 0)
        bucket["score_sum"] += float(row["score_sum"] or 0)
        bucket["score_count"] += int(row["score_count"] or 0)

    return [
        ModuleBreakdown(
            module_type=module_type,
            count=int(values["count"]),
            assignment_count=int(values["assigned"]),
            completed_count=int(values["completed"]),
            pct_completed=round(
                100.0 * int(values["completed"]) / int(values["assigned"]),
                2,
            )
            if values["assigned"]
            else 0.0,
            avg_score=round(float(values["score_sum"]) / int(values["score_count"]), 2)
            if values["score_count"]
            else None,
        )
        for module_type, values in sorted(grouped.items())
    ]


def _display_module_name(row: dict[str, Any]) -> str:
    """Keep source title when present; label an empty positional slot exactly."""
    source_name = str(row.get("module_name") or "").strip()
    if source_name:
        return source_name
    position = row.get("module_position")
    if position is None:
        raise RuntimeError("untitled module is missing curriculum position")
    return f"Untitled module {int(position)}"


def _detail_internals(
    detail: dict[str, Any],
    module_rows: list[dict[str, Any]],
    department_rows: list[dict[str, Any]],
) -> TrainingDetailInternals:
    ladder_counts = {
        "expert_certified": int(detail["ladder_expert_certified"] or 0),
        "completed": int(detail["ladder_completed"] or 0),
        "incomplete": int(detail["ladder_incomplete"] or 0),
        "not_started": int(detail["ladder_not_started"] or 0),
    }
    assigned = int(detail["headcount_assigned"] or 0)
    if sum(ladder_counts.values()) != assigned:
        raise RuntimeError("training detail ladder counts do not reconcile")

    return TrainingDetailInternals(
        ladder_counts=ladder_counts,
        module_rows=[
            {
                "module_name": _display_module_name(row),
                "module_type": row["module_type"],
                "assignment_count": int(row["assignment_count"] or 0),
                "completed_count": int(row["completed_count"] or 0),
                "pct_completed": float(row["pct_completed"] or 0),
                "avg_score": float(row["avg_score"]) if row["avg_score"] is not None else None,
            }
            for row in module_rows
        ],
        department_breakdown=[
            {
                "department": row["department"],
                "headcount_assigned": int(row["headcount_assigned"] or 0),
                "headcount_adopted": int(row["headcount_adopted"] or 0),
                "headcount_completed": int(row["headcount_completed"] or 0),
                "pct_adopted": float(row["pct_adopted"] or 0),
                "pct_completed": float(row["pct_completed"] or 0),
                "attribution_exact_count": int(row["attribution_exact_count"] or 0),
                "attribution_total_count": int(row["attribution_total_count"] or 0),
                "attribution_coverage_pct": float(row["attribution_coverage_pct"] or 0),
            }
            for row in department_rows
        ],
    )


def get_training_detail_bundle(
    training_id: str,
    *,
    department: str | None = None,
    manager: str | None = None,
    location: str | None = None,
) -> tuple[TrainingDetailResponse, TrainingDetailInternals]:
    """Return current detail response plus fields awaiting model/route wiring.

    Phase 2: one round-trip.  _DETAIL_BUNDLE_SQL materializes the
    reconciliation once and returns all six panels as jsonb columns of a
    single row; the assembly below consumes exactly the keys the six retired
    per-panel queries produced.
    """
    if not training_id or not training_id.strip():
        raise TrainingNotFoundError("training_id is required")
    course = training_id.strip()
    params = _params(course, department=department, manager=manager, location=location)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_DETAIL_BUNDLE_SQL, params)
            bundle = _rows(cur)[0]
            detail = bundle["detail"]
            module_rows = list(bundle["modules"] or [])
            modules = _module_type_breakdowns(module_rows)
            department_rows = list(bundle["department"] or [])
            trends = [LadderTrend(**r) for r in (bundle["trends"] or [])]
            velocity_rows = list(bundle["velocity"] or [])
            trickle_row = next(
                (row for row in velocity_rows if row["ladder_level"] == "Completed or better"),
                None,
            )
            if trickle_row is None:
                raise RuntimeError("training trickle-down distribution unavailable")
            velocity = [
                DaysToLevelDistribution(**row) for row in velocity_rows if row["ladder_level"] != "Completed or better"
            ]
            trickle_down = TrickleDownDistribution(
                sample_size=int(trickle_row["sample_size"] or 0),
                median_days=trickle_row["median_days"],
                p90_days=trickle_row["p90_days"],
            )
            monthly = [MonthlybucketRow(**r) for r in (bundle["monthly"] or [])]
            module_funnel = list(bundle["module_funnel"] or [])
            score_bands_obj = bundle["score_bands"] or {}
            certification_split_obj = bundle["certification_split"] or {}
            synced = _last_synced_at(cur)
    response = TrainingDetailResponse(
        training_id=course,
        training_name=course,
        module_count=sum(m.count for m in modules),
        headcount_assigned=int(detail["headcount_assigned"] or 0),
        headcount_adopted=int(detail["headcount_adopted"] or 0),
        headcount_completed=int(detail["headcount_completed"] or 0),
        headcount_certified=int(detail["headcount_certified"] or 0),
        pct_adopted=float(detail["pct_adopted"] or 0),
        pct_completed=float(detail["pct_completed"] or 0),
        avg_score=detail["avg_score"],
        modules=modules,
        ladder_trends=trends,
        days_to_level=velocity,
        trickle_down=trickle_down,
        monthly_buckets=monthly,
        module_funnel=module_funnel,
        score_bands=score_bands_obj,
        certification_split=certification_split_obj,
        last_synced_at=synced,
    )
    return response, _detail_internals(detail, module_rows, department_rows)


def _training_learner_row(row: dict[str, Any]) -> TrainingLearnerRow:
    """Map one roster row; numerics come back Decimal from psycopg."""
    return TrainingLearnerRow(
        employee_code=row["employee_code"],
        learner_name=row["learner_name"],
        department=row["department"],
        hub_name=row["hub_name"],
        ladder_level=row["ladder_level"],
        assigned_at=row["assigned_at"],
        completed_at=row["completed_at"],
        completion_pct=float(row["completion_pct"] or 0),
        avg_score=float(row["avg_score"]) if row["avg_score"] is not None else None,
        attempts=int(row["attempts"]) if row["attempts"] is not None else None,
    )


def get_training_learners(
    training_id: str,
    *,
    department: str | None = None,
    manager: str | None = None,
    location: str | None = None,
) -> TrainingLearnersResponse:
    """Return the per-learner roster for one course's latest assignment waves.

    Same blank-id contract as get_training_detail_bundle; an unknown course
    returns an empty roster (the shared reconciliation yields no waves).
    """
    if not training_id or not training_id.strip():
        raise TrainingNotFoundError("training_id is required")
    course = training_id.strip()
    params = _params(course, department=department, manager=manager, location=location)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_TRAINING_LEARNERS_SQL, params)
            rows = _rows(cur)
            synced = _last_synced_at(cur)
    return TrainingLearnersResponse(
        last_synced_at=synced,
        rows=[_training_learner_row(row) for row in rows],
    )


def get_training_detail(
    training_id: str,
    *,
    department: str | None = None,
    manager: str | None = None,
    location: str | None = None,
) -> TrainingDetailResponse:
    """Return LLD §1.3 response using one filtered cohort on every panel."""
    response, _ = get_training_detail_bundle(
        training_id,
        department=department,
        manager=manager,
        location=location,
    )
    return response
