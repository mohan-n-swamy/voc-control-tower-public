"""Manager-pivot service — F20 compliance ranking by team (LLD §2).

Computes manager × team mandatory-assignment completion % (worst-first),
team size, overdue-learner count, and last-nudge timestamp. Null-manager
learners are excluded from manager denominators (never guessed).

All metrics are computed in one set-based SQL pass. The event join uses the
registry's canonical ``mple_user_id`` bridge; ladder, mandatory-assignment,
and due-date semantics match the live My Team / Follow-ups surfaces.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from src.services.academy_api.deps import pg_conn
from src.services.academy_api.service.freshness_service import last_successful_module_sync_at
from src.services.academy_api.service.ladder_service import LADDER_CASE_SQL
from src.services.academy_api.service.location_sql import LOCATION_SQL
from src.services.academy_api.service.matrix_service import mandatory_applicability_sql


@dataclass(frozen=True)
class ManagerPivotRow:
    """One manager's team summary (LLD §2 output row)."""

    manager_email: str
    manager_name: str
    team_size: int  # active learners with reporting_manager_id = manager_email
    complete_pct: float  # [0.0, 100.0], mandatory assignments only
    overdue_count: int  # learners with ≥1 overdue mandatory assignment
    last_nudge_sent_at: Optional[datetime]  # MAX(nudge_send_log.sent_at) for this team


_LOCATION_SQL = LOCATION_SQL
# 4-tier per migration 177 (expert_certified absorbs Certified; Distinction folded in).
_COMPLETED_LEVELS_SQL = "('expert_certified', 'completed')"
_MANDATORY_APPLICABILITY_SQL = mandatory_applicability_sql("ar")


_MANAGER_PIVOT_SQL = f"""
WITH active_roster AS (
    SELECT DISTINCT ON (ur.employee_code)
           ur.employee_code,
           ur.mple_user_id,
           ur.designation,
           ur.department,
           LOWER(TRIM(ur.reporting_manager_id)) AS manager_email,
           ei.specialist_id,
           ei.doj
      FROM training.user_registry ur
      -- spec 206: identity LEFT-JOINed for specialist_id/doj enrichment only; spine
      -- = ur.is_active (all active MPLE users, every dept, not just FieldSpecialist).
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
       AND (
           %(location)s::text IS NULL
           OR {_LOCATION_SQL} = %(location)s
       )
       AND (
           %(department)s::text IS NULL
           OR ur.department = %(department)s
       )
     ORDER BY ur.employee_code, ei.updated_at DESC NULLS LAST, ei.specialist_id DESC
), current_assignment_keys AS (
    -- Pick the current learner/course wave before curriculum reconciliation.
    SELECT DISTINCT ON (ar.employee_code, mme.training_name)
           ar.employee_code,
           ar.mple_user_id,
           ar.designation,
           ar.department,
           ar.manager_email,
           ar.doj,
           mme.training_name,
           mme.assigned_at
      FROM active_roster ar
      JOIN training.mple_module_event mme
        ON mme.mple_user_id = ar.mple_user_id
       AND mme.is_current_curriculum = TRUE
     ORDER BY ar.employee_code, mme.training_name, mme.assigned_at DESC
), reconciled_events AS (
    -- Missing rows for a newly-added current module stay explicitly incomplete.
    SELECT assignment.employee_code,
           assignment.designation,
           assignment.department,
           assignment.manager_email,
           assignment.doj,
           assignment.training_name,
           assignment.assigned_at,
           curriculum.module_identity,
           curriculum.module_position,
           curriculum.module_name,
           curriculum.module_type,
           COALESCE(event.completed, FALSE) AS completed,
           event.score,
           COALESCE(event.raw_payload, '{{}}'::jsonb) AS raw_payload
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
    SELECT ar.employee_code,
           ar.manager_email,
           ar.doj,
           ar.training_name,
           ar.assigned_at,
           COUNT(*) FILTER (
               WHERE ar.module_type NOT IN ('assessment', 'evaluation')
           ) AS content_total,
           COUNT(*) FILTER (
               WHERE ar.module_type NOT IN ('assessment', 'evaluation')
                 AND ar.completed
           ) AS content_completed,
           COUNT(*) FILTER (
               WHERE ar.module_type IN ('assessment', 'evaluation')
           ) AS total_assessments,
           COUNT(*) FILTER (
               WHERE ar.module_type IN ('assessment', 'evaluation')
                 AND ar.completed
           ) AS assessments_completed,
           COUNT(*) FILTER (
               WHERE ar.module_type IN ('assessment', 'evaluation')
                 AND COALESCE(
                     ar.score,
                     NULLIF(ar.raw_payload ->> 'score', '')::numeric
                 ) > %(certified_min)s
           ) AS certified_count,
           COUNT(*) FILTER (
               WHERE ar.module_type IN ('assessment', 'evaluation')
                 AND COALESCE(
                     ar.score,
                     NULLIF(ar.raw_payload ->> 'score', '')::numeric
                 ) >= %(distinction_min)s
           ) AS distinction_count,
           MAX(cc.completion_window_days) AS completion_window_days,
           MAX(cc.onboarding_window_days) AS onboarding_window_days,
           BOOL_OR(
               {_MANDATORY_APPLICABILITY_SQL}
           ) AS is_mandatory
      FROM reconciled_events ar
      LEFT JOIN TrainingAcademy.course_config cc
        ON cc.course_name = ar.training_name
      LEFT JOIN TrainingAcademy.training_matrix tm
        ON tm.course_name = ar.training_name
       AND tm.designation_code = ar.designation
     GROUP BY ar.employee_code, ar.manager_email, ar.doj,
              ar.training_name, ar.assigned_at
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
), manager_rollup AS (
    SELECT ar.manager_email,
           COUNT(DISTINCT ar.employee_code) AS team_size,
           COALESCE(
               ROUND(
                   100.0 * COUNT(w.employee_code) FILTER (
                       WHERE w.is_mandatory
                         AND w.ladder_level IN {_COMPLETED_LEVELS_SQL}
                   )
                   / NULLIF(COUNT(w.employee_code) FILTER (WHERE w.is_mandatory), 0),
                   1
               ),
               0.0
           ) AS complete_pct,
           COUNT(DISTINCT ar.employee_code) FILTER (
               WHERE w.is_mandatory
                 AND w.ladder_level NOT IN {_COMPLETED_LEVELS_SQL}
                 AND w.due_date < (NOW() AT TIME ZONE 'Asia/Kolkata')::date
           ) AS overdue_count
      FROM active_roster ar
      LEFT JOIN current_levels w
        ON w.employee_code = ar.employee_code
       AND w.manager_email = ar.manager_email
     GROUP BY ar.manager_email
), manager_names AS (
    SELECT LOWER(TRIM(email)) AS manager_email,
           MIN(NULLIF(name, '')) AS manager_name
      FROM training.user_registry
     WHERE NULLIF(TRIM(email), '') IS NOT NULL
     GROUP BY LOWER(TRIM(email))
), nudge_rollup AS (
    SELECT ar.manager_email,
           MAX(nsl.sent_at) AS last_nudge_sent_at
      FROM active_roster ar
      JOIN TrainingAcademy.nudge_send_log nsl
        ON nsl.specialist_id = ar.specialist_id
     GROUP BY ar.manager_email
), ranked AS (
    SELECT mr.*,
           SUM(mr.team_size) OVER () AS total_learners
      FROM manager_rollup mr
)
SELECT r.manager_email,
       COALESCE(mn.manager_name, r.manager_email) AS manager_name,
       r.team_size,
       r.complete_pct,
       r.overdue_count,
       nr.last_nudge_sent_at,
       r.total_learners
  FROM ranked r
  LEFT JOIN manager_names mn ON mn.manager_email = r.manager_email
  LEFT JOIN nudge_rollup nr ON nr.manager_email = r.manager_email
 ORDER BY r.complete_pct ASC, r.manager_email ASC
 LIMIT %(limit)s
"""


def _optional_filter(value: Optional[str]) -> Optional[str]:
    """Normalize a blank route filter to SQL NULL."""

    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


def get_manager_pivot(
    location: Optional[str] = None,
    dept: Optional[str] = None,
    limit: int = 100,
) -> tuple[list[ManagerPivotRow], datetime, int]:
    """Return limited manager rows, sync timestamp, and pre-limit team total."""

    params = {
        "location": _optional_filter(location),
        "department": _optional_filter(dept),
        "limit": limit,
    }
    with pg_conn() as conn:
        with conn.cursor() as cur:
            last_synced_at = last_successful_module_sync_at(cur)
            cur.execute(_MANAGER_PIVOT_SQL, params)
            rows = cur.fetchall()

    managers = [
        ManagerPivotRow(
            manager_email=row[0],
            manager_name=row[1],
            team_size=int(row[2] or 0),
            complete_pct=float(row[3] or 0.0),
            overdue_count=int(row[4] or 0),
            last_nudge_sent_at=row[5],
        )
        for row in rows
    ]
    total_learners = int(rows[0][6] or 0) if rows else 0
    return managers, last_synced_at, total_learners
