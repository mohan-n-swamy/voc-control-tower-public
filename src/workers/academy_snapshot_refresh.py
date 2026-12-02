"""
academy_snapshot_refresh — rebuild of TrainingAcademy.learner_course_snapshot (mig 166).

Durable fix for the followups/capability 504 incident: the wave × curriculum
reconciliation the two endpoints used to run per request is precomputed here,
once per successful full module sync. GET /v1/TrainingAcademy/followups and
/v1/TrainingAcademy/capability read the snapshot with a plain indexed course
predicate instead of expanding every active learner × course wave × module.

Grain: one row per (employee_code, training_name, assigned_at) — the current
assignment wave per learner × course (the same collapse the old live SQL did
with DISTINCT ON ... assigned_at DESC).

Refresh paths:
  1. PRIMARY — mple_module_sync calls refresh_learner_course_snapshot() inside
     its finalize transaction (after the training.sync_run UPDATE, before the
     commit) whenever a full-scope run ends clean. Event rows, run telemetry
     and the snapshot become visible atomically, and the stamped synced_at IS
     the run's own watermark by construction.
  2. MANUAL — this CLI (python -m src.workers.academy_snapshot_refresh) for
     operator-triggered rebuilds, e.g. after a course_config/training_matrix
     migration (due_date / is_mandatory are frozen at refresh time).

The rebuild is DELETE + INSERT SELECT in ONE transaction (the caller's). API
readers keep the last committed snapshot until the commit lands; they never
see a half-built table. An empty snapshot (never refreshed) is served as an
honest 503 by the endpoints — never a silent fallback to the live path.

Watermark contract: synced_at on every row = last_successful_module_sync_at()
(mode='module_detail', run_scope='full', exit_code=0, zero errors/not-found,
full user coverage) — the same value the API reports as last_synced_at. A
RuntimeError from that query (no qualifying full sync ever) aborts the
refresh without touching the existing snapshot.

The pipeline below is the pre-snapshot followups/capability reconciliation
verbatim (active cohort → current waves → attribution → current-curriculum
reconcile → counts → LADDER_CASE_SQL → due/mandatory CASE) minus per-endpoint
shaping. LADDER_CASE_SQL and mandatory_applicability_sql stay single-sourced
from the service layer so the snapshot can never drift from the ladder canon.

Exit codes (per src/workers/_cli.py):
  0 = OK
  1 = UPSTREAM (DB connect / rebuild failure)
  2 = DATA (no qualifying full module-sync watermark; refresh refused)
"""

from __future__ import annotations

import logging
from datetime import datetime

import typer

from src.services.academy_api.service.freshness_service import last_successful_module_sync_at
from src.services.academy_api.service.ladder_service import LADDER_CASE_SQL
from src.services.academy_api.service.matrix_service import mandatory_applicability_sql
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import AcademySnapshotRefreshSummary

# ---------------------------------------------------------------------------
# Rebuild SQL
# ---------------------------------------------------------------------------

# Same alias contract as the pre-snapshot endpoints: mandatory applicability
# reads ae.department against cc (course_config) + tm (training_matrix).
_MANDATORY_SQL = mandatory_applicability_sql("ae")

# psycopg pyformat escaping: %% renders a literal % (NOT ILIKE '%%@mple.ai'
# -> NOT ILIKE '%@mple.ai'), matching the route SQL this pipeline replaces.
REBUILD_SQL = f"""
INSERT INTO TrainingAcademy.learner_course_snapshot (
    employee_code,
    mple_user_id,
    learner_name,
    training_name,
    assigned_at,
    content_total,
    content_completed,
    total_assessments,
    assessments_completed,
    certified_count,
    distinction_count,
    has_activity,
    avg_assessment_score,
    completed_at,
    ladder_level,
    due_date,
    is_mandatory,
    department,
    designation,
    location,
    manager_email_at_assignment,
    department_attribution_exact,
    designation_attribution_exact,
    location_attribution_exact,
    manager_attribution_exact,
    synced_at
)
WITH active_identity AS (
    -- FieldSpecialist doj ENRICHMENT only (drives the onboarding-window due-date). No
    -- longer the inclusion gate — spec 206. A learner with no active identity
    -- row (non-FieldSpecialist) simply has doj = NULL and uses the completion-window
    -- branch of due_date.
    SELECT DISTINCT ON (ei.emp_id) ei.emp_id, ei.doj
      FROM specialist_360.identity ei
     WHERE ei.is_deleted = FALSE
       AND ei.leaver_date IS NULL
     ORDER BY ei.emp_id, ei.updated_at DESC NULLS LAST, ei.specialist_id DESC
), active_users AS (
    -- Learner spine = ALL active MPLE users (ur.is_active), every department,
    -- not just FieldSpecialist (spec 206). FieldSpecialist identity LEFT-JOINed for doj only.
    SELECT DISTINCT ON (ur.employee_code)
           ur.employee_code, ur.mple_user_id, ur.name, identity.doj
      FROM training.user_registry ur
      LEFT JOIN active_identity identity ON identity.emp_id = ur.employee_code
      LEFT JOIN TrainingAcademy.learner_exclusion_list lex
             ON lex.employee_code = ur.employee_code
     WHERE lex.employee_code IS NULL
       AND ur.is_active = TRUE
       AND (ur.email IS NULL OR ur.email NOT ILIKE '%%@mple.ai')
     ORDER BY ur.employee_code
), assignment_waves AS (
    SELECT DISTINCT source_event.employee_code,
           source_event.mple_user_id,
           source_event.training_name,
           source_event.assigned_at,
           au.doj,
           au.name AS learner_name
      FROM training.mple_module_event source_event
      JOIN active_users au
        ON au.employee_code = source_event.employee_code
       AND au.mple_user_id = source_event.mple_user_id
     WHERE source_event.is_current_curriculum = TRUE
), current_assignment_waves AS MATERIALIZED (
    -- MATERIALIZED: the planner estimates rows=1 through the stacked _v views
    -- (assignment_department_attribution_v, current_curriculum_module_v) and
    -- picks nested loops that re-drive the whole view join per source row —
    -- a 13-min combinatorial blow-up on 24k mple_module_event rows. Pinning
    -- these two CTEs forces each to resolve once into a real, counted result
    -- so the downstream joins run on true cardinalities.
    SELECT DISTINCT ON (employee_code, training_name) *
      FROM assignment_waves
     ORDER BY employee_code, training_name, assigned_at DESC
), wave_attribution AS MATERIALIZED (
    -- Resolve the department-attribution view ONCE per wave. It internally
    -- joins user_registry_history twice; left on the inner side of the
    -- curriculum nested loop it was re-driven per module (the actual blow-up).
    SELECT aw.employee_code, aw.mple_user_id, aw.learner_name,
           aw.training_name, aw.assigned_at, aw.doj,
           aa.department_at_assignment AS department,
           aa.designation_at_assignment AS designation,
           aa.location_at_assignment AS location,
           aa.manager_at_assignment AS reporting_manager_id,
           aa.attribution_exact AS department_attribution_exact,
           aa.designation_attribution_exact,
           aa.location_attribution_exact,
           aa.manager_attribution_exact
      FROM current_assignment_waves aw
      JOIN training.assignment_department_attribution_v aa
        ON aa.mple_user_id = aw.mple_user_id
       AND aa.training_name = aw.training_name
       AND aa.assigned_at = aw.assigned_at
), attributed_events AS MATERIALIZED (
    SELECT aw.employee_code, aw.mple_user_id, aw.learner_name,
           aw.training_name, aw.assigned_at, aw.doj,
           curriculum.module_identity,
           curriculum.module_type,
           COALESCE(mme.completed, FALSE) AS completed,
           mme.completed_at,
           mme.score,
           mme.attempts,
           COALESCE(mme.raw_payload, '{{}}'::jsonb) AS raw_payload,
           aw.department,
           aw.designation,
           aw.location,
           aw.reporting_manager_id,
           aw.department_attribution_exact,
           aw.designation_attribution_exact,
           aw.location_attribution_exact,
           aw.manager_attribution_exact
      FROM wave_attribution aw
      JOIN training.current_curriculum_module_v curriculum
        ON curriculum.training_name = aw.training_name
      LEFT JOIN training.academy_module_event_v mme
        ON mme.mple_user_id = aw.mple_user_id
       AND mme.training_name = aw.training_name
       AND mme.assigned_at = aw.assigned_at
       AND mme.is_current_curriculum = TRUE
       AND mme.canonical_module_identity = curriculum.module_identity
), waves AS (
    SELECT ae.employee_code, ae.mple_user_id, ae.learner_name,
           ae.training_name, ae.assigned_at, ae.doj,
           ae.department, ae.designation, ae.location,
           ae.reporting_manager_id,
           ae.department_attribution_exact,
           ae.designation_attribution_exact,
           ae.location_attribution_exact,
           ae.manager_attribution_exact,
           COUNT(DISTINCT ae.module_identity) FILTER (
               WHERE ae.module_type NOT IN ('assessment', 'evaluation')
           ) AS content_total,
           COUNT(DISTINCT ae.module_identity) FILTER (
               WHERE ae.module_type NOT IN ('assessment', 'evaluation')
                 AND ae.completed
           ) AS content_completed,
           COUNT(DISTINCT ae.module_identity) FILTER (
               WHERE ae.module_type IN ('assessment', 'evaluation')
           ) AS total_assessments,
           COUNT(DISTINCT ae.module_identity) FILTER (
               WHERE ae.module_type IN ('assessment', 'evaluation')
                 AND ae.completed
           ) AS assessments_completed,
           -- Retired 5-tier grades. The certified_count / distinction_count
           -- columns survive on TrainingAcademy.learner_course_snapshot (mig 166,
           -- NOT NULL) but no 4-tier consumer reads them; the old FILTERs
           -- referenced certified_min / distinction_min bind params this
           -- refresh never supplied, so every finalize raised "query
           -- parameter missing" and rolled the whole sync back (DB froze
           -- 2026-07-26). Zeroed here, mirroring training_service.py's
           -- 4-tier migration. Drop the columns in a follow-up migration.
           0 AS certified_count,
           0 AS distinction_count,
           -- 4-tier ladder input (LADDER_CASE_SQL reads expert_certified_count).
           -- Bar is a RATIO score/max_score >= 0.95 (Mohan 2026-07-26, locked),
           -- never a raw 0-100 score; mirrors training_service.py.
           COUNT(DISTINCT ae.module_identity) FILTER (
               WHERE ae.module_type IN ('assessment', 'evaluation')
                 AND ae.completed
                 AND COALESCE(
                     ae.score,
                     NULLIF(ae.raw_payload ->> 'score', '')::numeric
                 ) / NULLIF(
                     COALESCE(
                         NULLIF(ae.raw_payload ->> 'max_score', '')::numeric,
                         100
                     ), 0
                 ) >= 0.95
           ) AS expert_certified_count,
           ROUND(AVG(COALESCE(
               ae.score,
               NULLIF(ae.raw_payload ->> 'score', '')::numeric
           )) FILTER (
               WHERE ae.module_type IN ('assessment', 'evaluation')
           ), 2) AS avg_assessment_score,
           MAX(ae.completed_at) FILTER (WHERE ae.completed) AS completed_at,
           BOOL_OR(
               ae.completed
               OR ae.completed_at IS NOT NULL
               OR COALESCE(ae.attempts, NULLIF(ae.raw_payload ->> 'attempts', '')::numeric::int, 0) > 0
               OR COALESCE(ae.score, NULLIF(ae.raw_payload ->> 'score', '')::numeric) IS NOT NULL
           ) AS has_activity,
           MAX(cc.completion_window_days) AS completion_window_days,
           MAX(cc.onboarding_window_days) AS onboarding_window_days,
           BOOL_OR({_MANDATORY_SQL}) AS is_mandatory
      FROM attributed_events ae
      LEFT JOIN TrainingAcademy.course_config cc ON cc.course_name = ae.training_name
      LEFT JOIN TrainingAcademy.training_matrix tm
        ON tm.course_name = ae.training_name
       AND tm.designation_code = ae.designation
     GROUP BY ae.employee_code, ae.mple_user_id, ae.learner_name,
              ae.training_name, ae.assigned_at, ae.doj,
              ae.department, ae.designation, ae.location,
              ae.reporting_manager_id,
              ae.department_attribution_exact,
              ae.designation_attribution_exact,
              ae.location_attribution_exact,
              ae.manager_attribution_exact
), levels AS (
    -- LADDER_CASE_SQL reads `activity` (0/1); it must be a projected column of
    -- the row the CASE runs over, not a sibling alias in the same SELECT — so
    -- derive it in an inner query first (same idiom as training_service.py).
    SELECT wa.*, {LADDER_CASE_SQL} AS ladder_level,
           CASE
             WHEN (assigned_at AT TIME ZONE 'Asia/Kolkata')::date = doj
              AND onboarding_window_days IS NOT NULL
             THEN doj + onboarding_window_days
             WHEN completion_window_days IS NOT NULL
             THEN (assigned_at AT TIME ZONE 'Asia/Kolkata')::date
                  + completion_window_days
           END AS due_date
      FROM (
          SELECT w.*, CASE WHEN w.has_activity THEN 1 ELSE 0 END AS activity
            FROM waves w
      ) wa
)
SELECT l.employee_code, l.mple_user_id, l.learner_name, l.training_name, l.assigned_at,
       l.content_total, l.content_completed, l.total_assessments, l.assessments_completed,
       l.certified_count, l.distinction_count, l.has_activity, l.avg_assessment_score,
       l.completed_at, l.ladder_level, l.due_date, l.is_mandatory,
       l.department, l.designation, l.location, l.reporting_manager_id,
       l.department_attribution_exact, l.designation_attribution_exact,
       l.location_attribution_exact, l.manager_attribution_exact,
       %(synced_at)s
  FROM levels l
""".strip()

_DELETE_SQL = "DELETE FROM TrainingAcademy.learner_course_snapshot"


# ---------------------------------------------------------------------------
# Refresh primitive (caller's transaction, caller's commit boundary)
# ---------------------------------------------------------------------------


def lock_snapshot_refresh(conn) -> None:
    """Serialize policy projection and full rebuild inside the caller transaction."""
    with conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(166, 1)")


def refresh_course_policy_snapshot(conn, course_name: str) -> None:
    """Publish changed policy against existing learner waves atomically with its save.

    This changes policy-derived fields only; the upstream synced_at remains truthful.
    The shared lock prevents a concurrent full rebuild publishing an older policy.
    """
    mandatory = mandatory_applicability_sql("s")
    with conn.cursor() as cur:
        cur.execute(
            f"""
            UPDATE TrainingAcademy.learner_course_snapshot target
               SET is_mandatory = {mandatory},
                   due_date = CASE
                     WHEN (s.assigned_at AT TIME ZONE 'Asia/Kolkata')::date = identity.doj
                       AND cc.onboarding_window_days IS NOT NULL
                     THEN identity.doj + cc.onboarding_window_days
                     WHEN cc.completion_window_days IS NOT NULL
                     THEN (s.assigned_at AT TIME ZONE 'Asia/Kolkata')::date + cc.completion_window_days
                   END
              FROM TrainingAcademy.learner_course_snapshot s
              JOIN TrainingAcademy.course_config cc ON cc.course_name = s.training_name
              LEFT JOIN TrainingAcademy.training_matrix tm
                ON tm.course_name = s.training_name AND tm.designation_code = s.designation
              LEFT JOIN LATERAL (
                  SELECT ei.doj FROM specialist_360.identity ei
                   WHERE ei.emp_id = s.employee_code AND ei.is_deleted = FALSE
                     AND ei.leaver_date IS NULL
                   ORDER BY ei.updated_at DESC NULLS LAST, ei.specialist_id DESC LIMIT 1
              ) identity ON TRUE
             WHERE s.training_name = %s
               AND target.employee_code = s.employee_code
               AND target.training_name = s.training_name
               AND target.assigned_at = s.assigned_at
        """,
            (course_name,),
        )


def refresh_learner_course_snapshot(conn) -> tuple[int, datetime]:
    """Rebuild the snapshot inside *conn*'s open transaction; never commits.

    Returns (rows_inserted, synced_at). Raises RuntimeError when no qualifying
    full module sync exists — callers must let the transaction roll back so a
    snapshot without a truthful watermark is never published.
    """
    lock_snapshot_refresh(conn)
    with conn.cursor() as cur:
        synced_at: datetime = last_successful_module_sync_at(cur)
        cur.execute(_DELETE_SQL)
        cur.execute(
            REBUILD_SQL,
            {
                "synced_at": synced_at,
            },
        )
        inserted = cur.rowcount
    return inserted, synced_at


# ---------------------------------------------------------------------------
# DB helper (psycopg sync — mirrors mple_module_sync pattern)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_training via src.lib.sync_db (test patch target)."""
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_training", autocommit=False)


# ---------------------------------------------------------------------------
# CLI — manual refresh (e.g. after a course_config / training_matrix migration)
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="TrainingAcademy-snapshot-refresh",
    help=(
        "Rebuild TrainingAcademy.learner_course_snapshot (DELETE + INSERT SELECT, one "
        "transaction). Normally runs inside mple_module_sync's finalize; use "
        "this CLI only for operator-triggered rebuilds."
    ),
    add_completion=False,
)


@app.command()
def main(
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        help="DEBUG | INFO | WARNING | ERROR",
    ),
) -> None:
    """Rebuild TrainingAcademy.learner_course_snapshot; exits non-zero unless it commits."""
    log = setup_worker_logging("TrainingAcademy-snapshot-refresh")
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    try:
        conn = _get_pg_conn()
    except Exception as exc:
        log.error("db_connect_failed", extra={"reason": str(exc)[:200]})
        summary = AcademySnapshotRefreshSummary(status="error", error=f"DB connect: {exc}")
        summary.exit_code = int(ExitCode.UPSTREAM)
        emit_summary(summary)
        raise typer.Exit(code=int(ExitCode.UPSTREAM))

    try:
        with conn:  # commits on clean exit, rolls back on any exception
            rows_rebuilt, synced_at = refresh_learner_course_snapshot(conn)
    except RuntimeError as exc:
        # No qualifying full module sync has ever completed — refuse to stamp
        # rows without a truthful watermark (existing snapshot left untouched).
        log.error("snapshot_refresh_no_watermark", extra={"reason": str(exc)[:200]})
        summary = AcademySnapshotRefreshSummary(status="error", error=str(exc))
        summary.exit_code = int(ExitCode.DATA)
        emit_summary(summary)
        raise typer.Exit(code=int(ExitCode.DATA))
    except Exception as exc:
        log.exception("snapshot_refresh_failed")
        summary = AcademySnapshotRefreshSummary(status="error", error=f"Refresh: {exc}")
        summary.exit_code = int(ExitCode.UPSTREAM)
        emit_summary(summary)
        raise typer.Exit(code=int(ExitCode.UPSTREAM))

    log.info(
        "academy_snapshot_refreshed",
        extra={"rows_rebuilt": rows_rebuilt, "synced_at": synced_at.isoformat()},
    )
    summary = AcademySnapshotRefreshSummary(
        status="ok",
        rows_rebuilt=rows_rebuilt,
        synced_at=synced_at.isoformat(),
    )
    summary.exit_code = int(ExitCode.OK)
    emit_summary(summary)
    raise typer.Exit(code=int(ExitCode.OK))


if __name__ == "__main__":
    app()
