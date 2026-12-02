"""academy_api — learner profile hub reads (v1 SEE).

Implements lld.md §1.6 LearnerProfileResponse assembly:
  1. Resolve identity from training.user_registry + specialist_360.identity
     (name, designation, dept, DOJ, photo; manager null-safe until PW4).
     The FieldSpecialist identity match is a LEFT lateral: registry learners with
     no active identity row render with null DOJ/photo, never 404.
  2. List distinct (training_name, assigned_at) enrollments for the learner.
  3. Phase 3: ladder, per-module scores, and validity for EVERY assignment
     wave come from two set-based scans — one grouped wave rollup with the
     shared LADDER_CASE_SQL inline (the same reconciliation shape as
     training_service / manager_service) and one wave-keyed score scan.
     No per-enrollment compute_ladder_level / compute_validity round trips.
  4. Group into Completed+ / In-Progress / Not-Started per prd.md §5 +
     design/Learner Profile.html:19.

Auth: none here — pure service module. Routes own X-Auth-Email /
require_internal_key. No PII logged (employee_code + aggregate counts only;
never email / phone / scores per-row).

SQL: parameterized only (%(name)s). Zero f-string / .format SQL.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any, Optional
from zoneinfo import ZoneInfo

from src.services.academy_api.deps import pg_conn
from src.services.academy_api.models import (
    CourseEnrollment,
    LearnerProfileResponse,
    ScoreDetail,
    ValidityState,
)
from src.services.academy_api.service.config_loader import CourseConfig
from src.services.academy_api.service.freshness_service import LAST_SUCCESSFUL_MODULE_SYNC_SQL
from src.services.academy_api.service.ladder_service import (
    LADDER_CASE_SQL,
)

logger = logging.getLogger("academy-api.learner")

# Ladder levels that count as Completed+ (prd.md §5; lld.md §1.6 comment).
# 4-tier per migration 177: expert_certified absorbs Certified; Distinction
# folded into completed.
_COMPLETED_LEVELS: frozenset[str] = frozenset(
    {
        "expert_certified",
        "completed",
    }
)

# UI display level when ladder returns Assigned but learner has started work
# (prd.md §5: "Assigned = never completed (UI splits In-Progress / Not-Started)").
_IN_PROGRESS_UI = "In-Progress"
# 4-tier ladder values (migration 177); Assigned/Audited no longer exist.
_NOT_STARTED = "not_started"
_INCOMPLETE = "incomplete"
_ASSESSMENT_TYPES: frozenset[str] = frozenset({"assessment", "evaluation"})
_IST = ZoneInfo("Asia/Kolkata")


class LearnerNotFoundError(LookupError):
    """Raised when employee_code is absent from training.user_registry.

    Routes map this to HTTP 404. Message carries employee_code only (no PII).
    """

    def __init__(self, employee_code: str) -> None:
        self.employee_code = employee_code
        super().__init__(f"learner not found: employee_code={employee_code!r}")


# --------------------------------------------------------------------------- #
# SQL — identity + enrollment list + set-based wave rollup + scores             #
# --------------------------------------------------------------------------- #

# Identity join: user_registry (PK employee_code) ↔ specialist_360.identity.emp_id.
# Columns verified live against mig 060 (user_registry) + mig 050 (identity).
# LEFT JOIN LATERAL (hotfix 2026-07-20): a registry learner with no active
# specialist_360.identity row must still render — the lateral columns (doj,
# photo_url, specialist_id) arrive NULL and the assembly below is null-safe for
# them. Only a missing user_registry row yields LearnerNotFoundError → 404.
# The active-row predicates (is_deleted / leaver_date) stay INSIDE the
# lateral so they filter the identity match, never the registry row.
# Uploaded F36 photo metadata takes precedence over the upstream identity URL.
# The storage key is opaque/path-safe; its GET endpoint is authenticated.
_IDENTITY_SQL = f"""
SELECT
    ur.employee_code,
    ur.mple_user_id,
    ur.name,
    ur.designation,
    COALESCE(ur.department, '') AS dept,
    ur.phone_number AS phone,
    ur.email,
    COALESCE(NULLIF(ur.head_qtr, ''), NULLIF(ur.zone, ''), ur.region) AS location,
    ur.reporting_manager_id AS reporting_manager,
    i.doj,
    COALESCE(
        '/v1/TrainingAcademy/learner-photo/file/' || lp.storage_key,
        i.photo_url
    ) AS photo_url,
    i.specialist_id,
    em.hub_name,
    em.city_code,
    em.mobile_number AS specialist_phone,
    em.shift_name,
    em.status AS specialist_status,
    em.leaver_date,
    hmo.name_canonical AS hmo_name,
    hmo.emp_id AS hmo_emp_id,
    cm.collection_type AS collection_type,
    cm.at_home AS draws_at_home,
    cm.in_clinic AS draws_in_clinic,
    cm.camps AS draws_camps,
    cm.occ AS draws_occ,
    ({LAST_SUCCESSFUL_MODULE_SYNC_SQL}) AS last_synced_at
FROM training.user_registry ur
LEFT JOIN LATERAL (
    SELECT i.doj, i.photo_url, i.specialist_id
      FROM specialist_360.identity i
     WHERE i.emp_id = ur.employee_code
       AND i.is_deleted = FALSE
       AND i.leaver_date IS NULL
     ORDER BY i.doj DESC NULLS LAST
     LIMIT 1
) i ON TRUE
-- LATERAL dedup (2026-07-29 adversarial finding): emp_id has NO unique
-- constraint on specialist.master — 297 emp_ids have duplicate rows in prod
-- (worst 11). A plain join fans out and fetchone() picks an arbitrary row.
-- Pick the live record: active+not-deleted first, then newest specialist_id.
LEFT JOIN LATERAL (
    SELECT m2.specialist_id, m2.hub_id, m2.hub_name, m2.city_code,
           m2.mobile_number, m2.shift_name, m2.status, m2.leaver_date
      FROM specialist.master m2
     WHERE m2.emp_id = ur.employee_code
     ORDER BY (m2.status = 'active' AND m2.is_deleted = FALSE) DESC,
              m2.specialist_id DESC
     LIMIT 1
) em ON TRUE
-- HMO via the LIVE scheduler pointer (hubs.hmo_specialist_id → master). Do NOT
-- read em.hmo_name: it has no writer since mig 105 and drifts (audit 2026-07-29).
LEFT JOIN specialist.hubs eh ON eh.hub_id = em.hub_id
LEFT JOIN specialist.master hmo ON hmo.specialist_id = eh.hmo_specialist_id
-- Behavioral collection mode (mig 185, nightly collection_type_sync worker).
LEFT JOIN specialist.collection_type_30d cm ON cm.specialist_id = em.specialist_id
LEFT JOIN TrainingAcademy.learner_photo lp
       ON lp.employee_code = ur.employee_code
WHERE ur.employee_code = %(employee_code)s
  AND COALESCE(ur.email, '') NOT LIKE '%%@mple.ai'
  AND NOT EXISTS (
      SELECT 1
        FROM TrainingAcademy.learner_exclusion_list lex
       WHERE lex.employee_code = ur.employee_code
  )
"""

# Distinct (course × assignment wave) for this learner. Natural key grain
# matches mig 093 + prd.md §5 (re-assignment = distinct line item).
_ENROLLMENTS_SQL = """
SELECT
    mme.training_name,
    mme.assigned_at,
    COUNT(*) AS module_row_count,
    COUNT(*) FILTER (WHERE mme.completed) AS modules_completed_raw,
    MAX(mme.refreshed_at) AS last_refreshed_at,
    MAX(cc.completion_window_days) AS completion_window_days,
    MAX(cc.onboarding_window_days) AS onboarding_window_days
FROM training.mple_module_event mme
LEFT JOIN TrainingAcademy.course_config cc ON cc.course_name = mme.training_name
WHERE (
        mme.mple_user_id = %(mple_user_id)s
        OR LOWER(mme.employee_code) = LOWER(%(employee_code)s)
      )
  AND mme.is_current_curriculum = TRUE
GROUP BY mme.training_name, mme.assigned_at
ORDER BY mme.assigned_at DESC, mme.training_name ASC
"""

# Phase 3: per-wave ladder for EVERY enrollment wave of one learner in a
# single grouped scan (replaces the per-enrollment compute_ladder_level round
# trips). Wave grain + curriculum reconciliation mirror
# ladder_service._LADDER_SQL: the current published curriculum drives the
# LEFT JOIN so missing learner rows stay explicitly incomplete, and the
# shared LADDER_CASE_SQL classifies each wave from the same six aliases the
# other set-based surfaces use. Validity (F23) folds in via one
# course_config join — same CASE semantics as ladder_service._VALIDITY_SQL
# (NULL validity_months = permanent; missing config row is surfaced through
# config_present and raised by the caller, never fabricated as permanent).
_WAVE_LADDER_SQL = f"""
WITH learner_waves AS (
    SELECT DISTINCT training_name, assigned_at
      FROM training.mple_module_event
     WHERE (
            mple_user_id = %(mple_user_id)s
            OR LOWER(employee_code) = LOWER(%(employee_code)s)
          )
       AND is_current_curriculum = TRUE
), course_modules AS (
    SELECT cm.training_name,
           cm.module_identity,
           cm.module_type
      FROM training.current_curriculum_module_v cm
      JOIN learner_waves lw ON lw.training_name = cm.training_name
), learner_events AS (
    SELECT ev.training_name,
           ev.assigned_at,
           ev.canonical_module_identity,
           ev.completed,
           ev.completed_at,
           COALESCE(ev.score, NULLIF(ev.raw_payload ->> 'score', '')::numeric) AS score,
           COALESCE(ev.max_score, NULLIF(ev.raw_payload ->> 'max_score', '')::numeric) AS max_score
      FROM training.academy_module_event_v ev
      JOIN learner_waves lw
        ON lw.training_name = ev.training_name
       AND lw.assigned_at = ev.assigned_at
     WHERE (
            ev.mple_user_id = %(mple_user_id)s
            OR LOWER(ev.employee_code) = LOWER(%(employee_code)s)
          )
       AND ev.is_current_curriculum = TRUE
), module_status AS (
    SELECT lw.training_name,
           lw.assigned_at,
           cm.module_identity,
           cm.module_type,
           MAX(CASE WHEN le.completed THEN 1 ELSE 0 END) AS module_completed,
           MAX(CASE WHEN cm.module_type = ANY(%(assessment_types)s)
                         AND le.completed THEN 1 ELSE 0 END) AS assessment_completed,
           -- latest attempt = MAX(score) per assessment module within the wave (S5).
           -- Carry max_score too: the expert bar is a RATIO (score/max_score
           -- >= 0.95), never the raw value (ladder_service lock, Mohan 2026-07-26).
           MAX(CASE WHEN cm.module_type = ANY(%(assessment_types)s)
                         THEN le.score ELSE NULL END) AS latest_score,
           MAX(CASE WHEN cm.module_type = ANY(%(assessment_types)s)
                         THEN le.max_score ELSE NULL END) AS latest_max_score,
           MAX(le.completed_at) AS completed_at
      FROM learner_waves lw
      JOIN course_modules cm
        ON cm.training_name = lw.training_name
      LEFT JOIN learner_events le
        ON le.training_name = lw.training_name
       AND le.assigned_at = lw.assigned_at
       AND le.canonical_module_identity = cm.module_identity
     GROUP BY lw.training_name, lw.assigned_at, cm.module_identity, cm.module_type
), rollup AS (
    SELECT training_name,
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
           COALESCE(SUM(assessment_completed), 0) AS assessments_completed,
           MAX(completed_at) AS completed_at,
           -- Post-mig-177 4-tier ladder: the only merit count is
           -- expert_certified (ratio >= expert_certified_min, and a NULL
           -- score NEVER earns merit — design/075-DATA-CONTRACT.md:447 / V-3).
           -- Mirrors ladder_service._LADDER_SQL verbatim; the retired
           -- certified_count/distinction_count aliases (pre-177) were dead
           -- inputs LADDER_CASE_SQL no longer reads — their params were never
           -- passed, 500ing this endpoint since PR #120 (fixed 2026-07-30).
           COUNT(*) FILTER (
               WHERE module_type = ANY(%(assessment_types)s)
                     AND latest_score IS NOT NULL
                     AND (latest_score::numeric / NULLIF(latest_max_score::numeric, 0))
                         >= %(expert_certified_min)s
           ) AS expert_certified_count,
           CASE WHEN COUNT(*) = 0 OR (COALESCE(SUM(module_completed), 0) = 0
                                        AND COALESCE(SUM(assessment_completed), 0) = 0)
                THEN 0 ELSE 1 END AS activity
      FROM module_status
     GROUP BY training_name, assigned_at
), wave_rollup AS (
    -- Every enrollment wave yields exactly one row; a wave whose course has
    -- no current curriculum row keeps the vacuous all-zero rollup, which the
    -- post-177 ladder CASE classifies as not_started (activity = 0) — same
    -- semantics as ladder_service.classify_ladder_level.
    SELECT lw.training_name,
           lw.assigned_at,
           COALESCE(r.content_total, 0) AS content_total,
           COALESCE(r.content_completed, 0) AS content_completed,
           COALESCE(r.total_assessments, 0) AS total_assessments,
           COALESCE(r.assessments_completed, 0) AS assessments_completed,
           COALESCE(r.expert_certified_count, 0) AS expert_certified_count,
           COALESCE(r.activity, 0) AS activity,
           r.completed_at
      FROM learner_waves lw
      LEFT JOIN rollup r
        ON r.training_name = lw.training_name
       AND r.assigned_at = lw.assigned_at
)
SELECT w.training_name,
       w.assigned_at,
       w.content_total,
       w.content_completed,
       w.total_assessments,
       w.assessments_completed,
       w.completed_at,
       {LADDER_CASE_SQL} AS ladder_level,
       (cc.course_name IS NOT NULL) AS config_present,
       CASE
           WHEN cc.validity_months IS NULL THEN 'Valid'                  -- permanent (no expiry)
           WHEN w.completed_at IS NULL THEN NULL                         -- not yet earned
           WHEN w.completed_at + make_interval(months => cc.validity_months)
                < CURRENT_DATE
                THEN 'Expired'
           WHEN w.completed_at + make_interval(months => cc.validity_months)
                <= CURRENT_DATE + make_interval(days => CAST(%(expiring_window_days)s AS INTEGER))
                THEN 'Expiring Soon'
           ELSE 'Valid'
       END AS validity_state,
       CASE
           WHEN cc.validity_months IS NULL
                OR w.completed_at IS NULL THEN NULL
           ELSE (
               w.completed_at + make_interval(months => cc.validity_months)
           )::date
       END AS validity_expires_at
  FROM wave_rollup w
  LEFT JOIN TrainingAcademy.course_config cc ON cc.course_name = w.training_name
"""

# Phase 3: per-module score breakdown for EVERY wave of the learner in one
# scan (replaces the per-enrollment score query). The module set is the
# canonical current curriculum (training.current_curriculum_module_v — the
# same contract ladder_service._LADDER_SQL reconciles against), joined per
# wave to the learner's latest event per canonical module identity. COALESCE
# mirrors C6 score extraction so pre/post mig-149 backfill is correct.
_SCORES_SQL = """
WITH learner_waves AS (
    SELECT DISTINCT training_name, assigned_at
      FROM training.mple_module_event
     WHERE (
            mple_user_id = %(mple_user_id)s
            OR LOWER(employee_code) = LOWER(%(employee_code)s)
          )
       AND is_current_curriculum = TRUE
), course_modules AS (
    SELECT cm.training_name,
           cm.module_identity,
           cm.module_position,
           cm.module_name,
           cm.module_type
      FROM training.current_curriculum_module_v cm
      JOIN learner_waves lw ON lw.training_name = cm.training_name
), learner_events AS (
    SELECT DISTINCT ON (ev.training_name, ev.assigned_at, ev.canonical_module_identity)
           ev.training_name,
           ev.assigned_at,
           ev.canonical_module_identity,
           COALESCE(ev.score, NULLIF(ev.raw_payload ->> 'score', '')::numeric) AS score,
           COALESCE(ev.max_score, NULLIF(ev.raw_payload ->> 'max_score', '')::numeric) AS max_score,
           COALESCE(ev.attempts, NULLIF(ev.raw_payload ->> 'attempts', '')::numeric::int) AS attempts,
           ev.time_spent_seconds,
           ev.max_attempts,
           ev.completed_at,
           ev.completed
      FROM training.academy_module_event_v ev
      JOIN learner_waves lw
        ON lw.training_name = ev.training_name
       AND lw.assigned_at = ev.assigned_at
     WHERE (
            ev.mple_user_id = %(mple_user_id)s
            OR LOWER(ev.employee_code) = LOWER(%(employee_code)s)
          )
       AND ev.is_current_curriculum = TRUE
     ORDER BY ev.training_name, ev.assigned_at, ev.canonical_module_identity, ev.refreshed_at DESC
)
SELECT cm.training_name,
       lw.assigned_at,
       COALESCE(
           NULLIF(cm.module_name, ''),
           'Untitled module ' || COALESCE(cm.module_position::text, '')
       ) AS module_name,
       cm.module_type,
       le.score,
       le.max_score,
       le.attempts,
       le.time_spent_seconds,
       le.max_attempts,
       le.completed_at,
       COALESCE(le.completed, FALSE) AS completed
  FROM learner_waves lw
  JOIN course_modules cm
    ON cm.training_name = lw.training_name
  LEFT JOIN learner_events le
    ON le.training_name = lw.training_name
   AND le.assigned_at = lw.assigned_at
   AND le.canonical_module_identity = cm.module_identity
 ORDER BY cm.training_name, lw.assigned_at,
          cm.module_position NULLS LAST, cm.module_name, cm.module_identity
"""


# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


def _row_to_dict(cur: Any, row: Any) -> dict[str, Any]:
    """psycopg tuple + description → dict. Mirrors TelephonyProvider_api/penalty_api idiom."""
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


def _ui_ladder_level(raw_level: str, modules_completed: int) -> str:
    """Map C6 ladder level → profile-hub display level.

    prd.md §5: not_started splits UI In-Progress / Not-Started.
    4-tier per migration 177:
      prog = lvl===incomplete OR (lvl===not_started AND started)
      ns   = lvl===not_started AND NOT started
    Display string for started-but-not_started is "In-Progress" (lld.md §1.6
    CourseEnrollment.ladder_level comment).
    """
    if raw_level == _NOT_STARTED and modules_completed > 0:
        return _IN_PROGRESS_UI
    return raw_level


def _bucket_for(ui_level: str, modules_completed: int) -> str:
    """Return 'completed' | 'in_progress' | 'not_started'.

    lld.md §1.6, restated for the 4-tier ladder (migration 177):
      enrollments_completed   # completed + expert_certified
      enrollments_in_progress # incomplete, or not_started with observed progress
      enrollments_not_started # not_started, never opened

    The retired tier `Audited` does NOT correspond to `incomplete`. Measured on
    production 2026-07-26: all 191 old-Audited rows had
    content_completed >= content_total and landed in completed (163) or
    expert_certified (28) — none in incomplete. Every current `incomplete` row
    was formerly `Assigned`. Audited sat ABOVE Completed in the old rank order.
    """
    if ui_level in _COMPLETED_LEVELS:
        return "completed"
    # 4-tier per migration 177: 'incomplete' = started but modules pending.
    if ui_level == _INCOMPLETE:
        return "in_progress"
    if ui_level == _IN_PROGRESS_UI:
        return "in_progress"
    # _ui_ladder_level already remapped started-but-not_started → In-Progress.
    return "not_started"


def _avg_score(scores: list[ScoreDetail]) -> Optional[float]:
    """Mean of non-null assessment scores; content modules are unscored."""
    vals = [s.score for s in scores if s.module_type.lower() in _ASSESSMENT_TYPES and s.score is not None]
    if not vals:
        return None
    return round(sum(vals) / len(vals), 2)


def _sum_attempts(scores: list[ScoreDetail]) -> Optional[int]:
    """Total assessment attempts; null when no assessment attempt is recorded."""
    vals = [s.attempts for s in scores if s.module_type.lower() in _ASSESSMENT_TYPES and s.attempts is not None]
    if not vals:
        return None
    return int(sum(vals))


def _fetch_wave_rollups(
    cur: Any,
    *,
    mple_user_id: str,
    employee_code: str,
) -> dict[tuple[str, datetime], dict[str, Any]]:
    """One scan → {(training_name, assigned_at): ladder + validity row}."""
    cur.execute(
        _WAVE_LADDER_SQL,
        {
            "mple_user_id": mple_user_id,
            "employee_code": employee_code,
            "assessment_types": sorted(_ASSESSMENT_TYPES),
            "expiring_window_days": CourseConfig.EXPIRING_WINDOW_DAYS,
            # Locked bar, Mohan 2026-07-26 (ladder_service): ratio >= 0.95,
            # never 0.9, never compared against a raw 0-100 score.
            "expert_certified_min": 0.95,
        },
    )
    out: dict[tuple[str, datetime], dict[str, Any]] = {}
    for row in cur.fetchall():
        d = _row_to_dict(cur, row)
        out[(d["training_name"], d["assigned_at"])] = d
    return out


def _fetch_scores(
    cur: Any,
    *,
    mple_user_id: str,
    employee_code: str,
) -> dict[tuple[str, datetime], list[ScoreDetail]]:
    """One scan → {(training_name, assigned_at): ordered ScoreDetail list}.

    Row-level gating is unchanged: every curriculum item carries completion,
    but only assessment/evaluation rows expose score/max_score/attempts.
    """
    cur.execute(
        _SCORES_SQL,
        {
            "mple_user_id": mple_user_id,
            "employee_code": employee_code,
        },
    )
    out: dict[tuple[str, datetime], list[ScoreDetail]] = {}
    for row in cur.fetchall():
        d = _row_to_dict(cur, row)
        module_type = str(d["module_type"] or "")
        is_assessment = module_type.lower() in _ASSESSMENT_TYPES
        key = (d["training_name"], d["assigned_at"])
        out.setdefault(key, []).append(
            ScoreDetail(
                module_name=d["module_name"],
                module_type=module_type,
                score=d["score"] if is_assessment else None,
                max_score=d["max_score"] if is_assessment else None,
                attempts=d["attempts"] if is_assessment else None,
                completed_at=d["completed_at"],
                completed=bool(d["completed"]),
            )
        )
    return out


def _build_enrollment(
    *,
    course_name: str,
    assignment_date: datetime,
    completion_window_days: Optional[int],
    learner_doj: Optional[date],
    onboarding_window_days: Optional[int],
    scores: list[ScoreDetail],
    wave: dict[str, Any],
) -> CourseEnrollment:
    """One CourseEnrollment from the set-based wave rollup + score list.

    ``wave`` is one _WAVE_LADDER_SQL row: ladder level + content/assessment
    counts (C6 LADDER_CASE_SQL inline) + validity fields folded in from
    TrainingAcademy.course_config. Semantics match the retired per-enrollment
    compute_ladder_level / compute_validity calls, including the hard error
    when a Completed+ course has no validity configuration row.
    """
    raw_level = str(wave["ladder_level"])
    total_modules = int(wave["content_total"] or 0)
    modules_completed = int(wave["content_completed"] or 0)
    total_assessments = int(wave["total_assessments"] or 0)
    completed_at = wave["completed_at"]
    ui_level = _ui_ladder_level(raw_level, modules_completed)

    # Incomplete courses have not attained a credential, so validity cannot
    # truthfully be Valid / Expiring / Expired yet.
    validity_expires_at = None
    if ui_level in _COMPLETED_LEVELS:
        if not wave["config_present"]:
            # The course has no validity configuration yet (one of the "not
            # configured" courses on the Course-config page). Previously this
            # raised and 500'd the learner's ENTIRE profile — so any learner who
            # completed an unconfigured course could not be viewed at all. Degrade
            # this ONE course's validity to "Config pending" and keep the profile
            # loading; L&D still sees it needs a policy on the config page.
            validity_state = "Config pending"
        else:
            state_str = wave["validity_state"]
            validity_state = ValidityState(state_str).value if state_str else ValidityState.VALID.value
            validity_expires_at = wave["validity_expires_at"]
    else:
        validity_state = "Not attained"

    assignment_day = (
        assignment_date.astimezone(_IST).date() if assignment_date.tzinfo is not None else assignment_date.date()
    )
    due_date = None
    if learner_doj is not None and onboarding_window_days is not None and assignment_day == learner_doj:
        due_date = learner_doj + timedelta(days=int(onboarding_window_days))
    elif completion_window_days is not None:
        due_date = assignment_day + timedelta(days=int(completion_window_days))

    # Calculate days_overdue: present only when due_date is in the past AND
    # rung NOT IN ('completed', 'expert_certified'). Never negative.
    days_overdue: Optional[int] = None
    if due_date is not None and ui_level not in _COMPLETED_LEVELS:
        today = datetime.now(_IST).date()
        if due_date < today:
            days_overdue = int((today - due_date).days)

    completion_pct = round(100.0 * modules_completed / total_modules, 2) if total_modules else 0.0

    return CourseEnrollment(
        training_id=course_name,  # lld.md §1.1: training_id = training_name (Mple key)
        training_name=course_name,
        # Display count means every curriculum item (content + assessments).
        # Ladder completion still evaluates the two sets separately.
        module_count=total_modules + total_assessments,
        ladder_level=ui_level,
        validity_state=validity_state,
        validity_expires_at=validity_expires_at,
        assigned_at=assignment_date,
        due_date=due_date,
        completed_at=completed_at,
        completion_pct=completion_pct,
        avg_score=_avg_score(scores),
        attempts=_sum_attempts(scores),
        days_overdue=days_overdue,
        scores=scores,
    )


# --------------------------------------------------------------------------- #
# Public API                                                                    #
# --------------------------------------------------------------------------- #


def get_learner_profile(employee_code: str) -> LearnerProfileResponse:
    """Assemble the full Learner Profile Hub payload (lld.md §1.6).

    Phase 3: four statements total — identity, enrollment waves, one
    set-based ladder/validity rollup across every wave, one set-based score
    scan across every wave (the last two are skipped when the learner has no
    enrollments). No per-enrollment queries remain.

    Parameters
    ----------
    employee_code:
        Canonical HR/Mple employee code (training.user_registry PK;
        1:1 with specialist_360.identity.emp_id when FieldSpecialist).

    Returns
    -------
    LearnerProfileResponse
        Identity + latest-per-course enrollment buckets + full assignment
        history + overall current-course completion_pct.

    Raises
    ------
    ValueError
        employee_code empty / blank.
    LearnerNotFoundError
        No row in training.user_registry for this code (routes → 404).
    """
    if not employee_code or not str(employee_code).strip():
        raise ValueError("employee_code is required")
    code = str(employee_code).strip()

    with pg_conn() as conn:
        with conn.cursor() as cur:
            # 1. Identity --------------------------------------------------
            cur.execute(_IDENTITY_SQL, {"employee_code": code})
            id_row = cur.fetchone()
            if id_row is None:
                logger.info(
                    "learner_not_found employee_code=%s",
                    code,
                )
                raise LearnerNotFoundError(code)
            identity = _row_to_dict(cur, id_row)

            mple_user_id: str = identity["mple_user_id"]

            # 2. Enrollment waves ------------------------------------------
            cur.execute(
                _ENROLLMENTS_SQL,
                {
                    "mple_user_id": mple_user_id,
                    "employee_code": code,
                },
            )
            enroll_rows = cur.fetchall()
            enroll_dicts = [_row_to_dict(cur, r) for r in enroll_rows]

            # 3. Set-based ladder + validity + scores for every wave -------
            # History retains every assignment wave. Current status and KPIs
            # select only the newest wave per course (qa-trace ruling:
            # people, not assignment waves).
            history_with_modules: list[tuple[CourseEnrollment, int]] = []

            if enroll_dicts:
                wave_rollups = _fetch_wave_rollups(
                    cur,
                    mple_user_id=mple_user_id,
                    employee_code=code,
                )
                scores_by_wave = _fetch_scores(
                    cur,
                    mple_user_id=mple_user_id,
                    employee_code=code,
                )

                for er in enroll_dicts:
                    course_name: str = er["training_name"]
                    assigned_at: datetime = er["assigned_at"]
                    wave_key = (course_name, assigned_at)
                    enrollment = _build_enrollment(
                        course_name=course_name,
                        assignment_date=assigned_at,
                        completion_window_days=er.get("completion_window_days"),
                        learner_doj=identity.get("doj"),
                        onboarding_window_days=er.get("onboarding_window_days"),
                        scores=scores_by_wave.get(wave_key, []),
                        wave=wave_rollups[wave_key],
                    )
                    modules_done = int(er.get("modules_completed_raw") or 0)
                    history_with_modules.append((enrollment, modules_done))

    history_with_modules.sort(key=lambda item: item[0].assigned_at, reverse=True)
    enrollment_history = [enrollment for enrollment, _ in history_with_modules]

    latest_by_course: dict[str, tuple[CourseEnrollment, int]] = {}
    for enrollment, modules_done in history_with_modules:
        latest_by_course.setdefault(enrollment.training_name, (enrollment, modules_done))

    completed: list[CourseEnrollment] = []
    in_progress: list[CourseEnrollment] = []
    not_started: list[CourseEnrollment] = []
    for enrollment, modules_done in latest_by_course.values():
        bucket = _bucket_for(enrollment.ladder_level, modules_done)
        if bucket == "completed":
            completed.append(enrollment)
        elif bucket == "in_progress":
            in_progress.append(enrollment)
        else:
            not_started.append(enrollment)

    # 4. Overall completion % = mean of latest assignment per unique course.
    current_enrollments = completed + in_progress + not_started
    if current_enrollments:
        overall_pct = round(
            sum(e.completion_pct for e in current_enrollments) / len(current_enrollments),
            2,
        )
    else:
        overall_pct = 0.0

    last_synced = identity.get("last_synced_at")
    if last_synced is None:
        raise RuntimeError("training sync freshness unavailable")

    name = identity.get("name") or ""
    designation = identity.get("designation") or ""
    dept = identity.get("dept") or ""

    logger.info(
        "learner_profile employee_code=%s current_courses=%d history_waves=%d "
        "completed=%d in_progress=%d not_started=%d",
        code,
        len(current_enrollments),
        len(enrollment_history),
        len(completed),
        len(in_progress),
        len(not_started),
    )

    return LearnerProfileResponse(
        employee_code=code,
        specialist_id=identity.get("specialist_id"),
        name=name,
        designation=designation,
        dept=dept,
        doj=identity.get("doj"),
        phone=identity.get("phone"),
        email=identity.get("email"),
        location=identity.get("location"),
        reporting_manager=identity.get("reporting_manager"),
        hub_name=identity.get("hub_name"),
        city_code=identity.get("city_code"),
        specialist_phone=identity.get("specialist_phone"),
        shift_name=identity.get("shift_name"),
        specialist_status=identity.get("specialist_status"),
        leaver_date=identity.get("leaver_date"),
        hmo_name=identity.get("hmo_name"),
        hmo_emp_id=identity.get("hmo_emp_id"),
        collection_type=identity.get("collection_type"),
        draws_at_home=identity.get("draws_at_home"),
        draws_in_clinic=identity.get("draws_in_clinic"),
        draws_camps=identity.get("draws_camps"),
        draws_occ=identity.get("draws_occ"),
        photo_url=identity.get("photo_url"),
        completion_pct=overall_pct,
        enrollments_completed=completed,
        enrollments_in_progress=in_progress,
        enrollments_not_started=not_started,
        enrollment_history=enrollment_history,
        last_synced_at=last_synced,
    )


__all__ = [
    "LearnerNotFoundError",
    "get_learner_profile",
]
