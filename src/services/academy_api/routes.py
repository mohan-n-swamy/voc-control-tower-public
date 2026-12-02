"""academy_api core routes — v1 SEE (13 endpoints, read-only except photo).

LLD §1.1–1.13. Each handler is a thin SQL-over-training.mple_module_event
pass (21,356 rows, sub-second) that builds the LLD-verbatim Pydantic model —
except followups/capability, which read the precomputed per-wave
TrainingAcademy.learner_course_snapshot (mig 166; rebuilt inside the daily
mple_module_sync finalize transaction) instead of re-running the wave ×
curriculum reconciliation per request (504 durable fix).
Ladder/validity/overdue SQL live in ladder.py (C8) — imported, never
re-derived. Parameterized SQL ONLY (no f-string interpolation of user input;
the only f-strings are over trusted constants from config_loader.CourseConfig).

Auth: get_ctx (X-Auth-Email → tier) + require_internal_key for module-to-module.
PII: learner phone/email stay visible to every authenticated TrainingAcademy user per
the locked PRD ruling; the route still requires the normal auth dependency.
"""

from __future__ import annotations

import csv
import html
import json
import logging
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, Response
from prometheus_client import Counter, Histogram

from src.services.academy_api.cache import (
    TTL_ANALYTICS,
    TTL_SEARCH,
    cache_disabled,
    get_cached,
    response_key,
    set_cached,
)
from src.services.academy_api.config_loader import CourseConfig as config
from src.services.academy_api.deps import get_ctx, pg_conn
from src.services.academy_api.models import (  # C7 — LLD §1 verbatim
    AgentDrillDownRow,
    AllTeamsListResponse,
    AssignmentAttributionCoverage,
    AuditExportResponse,
    AuditExportRow,
    CapabilityLearner,
    CapabilityShortlistResponse,
    ComplianceReportResponse,
    CoursePolicyRow,
    CreateCoursePolicyRequest,
    DepartmentCoverage,
    DeptDrillDownResponse,
    DeptSummary,
    DigestReleaseResponse,
    DirectReportSummary,
    FollowupIndividual,
    FollowupLocationRollup,
    FollowupManagerRollup,
    FollowupsResponse,
    LadderLevelLegendItem,
    LearnerProfileResponse,
    LearnerSearchResponse,
    LearnerSearchResult,
    LegendResponse,
    Level,
    ListCourseConfigResponse,
    ManagerPivotResponse,
    MeResponse,
    ModuleBreakdown,
    MyTeamResponse,
    OrgKPI,
    PhotoUploadRequest,
    PhotoUploadResponse,
    SyncStatus,
    TeamListItem,
    TrainerFeedbackRequest,
    TrainerFeedbackResponse,
    TrainerProfileResponse,
    TrainingDepartmentBreakdown,
    TrainingDetailResponse,
    TrainingFilterOptions,
    TrainingLadderSummary,
    TrainingLearnersResponse,
    TrainingListResponse,
    TrainingModuleRow,
    TrainingSummary,
    UnconfiguredCoursesResponse,
    UpdateCoursePolicyRequest,
    UpdateCoursePolicyResponse,
)
from src.services.academy_api.photo_store import (
    PhotoTooLargeError,
    decode_photo,
    new_storage_key,
    photo_path,
    photo_url,
    read_photo,
    remove_photo,
    s3_enabled as photo_s3_enabled,
    write_photo_atomic,
)
from src.services.academy_api.service.dashboard_metrics import DASHBOARD_METRICS_SELECT_SQL, normalize_dashboard_metrics
from src.services.academy_api.service.freshness_service import last_successful_module_sync_at
from src.services.academy_api.service.ladder_service import (  # noqa: F401
    LADDER_CASE_SQL,
    CourseConfigNotFoundError,
)
from src.services.academy_api.service.learner_service import (  # noqa: F401
    LearnerNotFoundError,
    get_learner_profile,
)
from src.services.academy_api.service.location_sql import LOCATION_SQL
from src.services.academy_api.service.matrix_service import (
    get_compliance_metrics,
    mandatory_applicability_sql,
)
from src.services.academy_api.service.training_service import (
    TrainingNotFoundError,
    get_training_detail_bundle,
    get_training_filter_options,
    get_training_learners,
    get_training_list_with_options,
)
from src.shared.auth_gate import AccessContext, require_tier

router = APIRouter(prefix="/v1/TrainingAcademy", tags=["TrainingAcademy"])


# The one place the my-team rollup's positional ladder array is translated into
# rung identity. The SQL emits COUNT(*) FILTER (...) in this exact order; keep
# the two together or the mapping silently re-grades everyone.
_LADDER_COUNT_ORDER: tuple[str, ...] = (
    "expert_certified",
    "completed",
    "incomplete",
    "not_started",
)


def _ladder_counts_record(raw: object) -> dict[str, int]:
    """Turn the rollup's fixed-order count array into a keyed record.

    Always returns all four rungs, zero-filled, so a client never has to infer
    a missing rung from a short array. Anything unexpected degrades to zeros
    rather than raising — a manager's team view should not 500 because one
    rollup row came back malformed.
    """
    values = list(raw) if isinstance(raw, (list, tuple)) else []
    counts: dict[str, int] = {rung: 0 for rung in _LADDER_COUNT_ORDER}
    for rung, value in zip(_LADDER_COUNT_ORDER, values, strict=False):
        try:
            counts[rung] = int(value or 0)
        except (TypeError, ValueError):
            counts[rung] = 0
    return counts


# =========================================================================== #
# CTE: Canonical assigned learners (C4 — single source of truth)             #
# =========================================================================== #
# Used in every org/dept/training grain query. Excludes leavers,
# @mple.ai vendors, learner_exclusion_list, non-specialist-360 registry entries.
# Latest-wave reconciliation semantics: per-learner-per-course assignment in
# current_curriculum, projected onto canonical curriculum per routes.py L2.

ASSIGNED_LEARNERS_CTE = """
WITH active_learners AS (
    SELECT DISTINCT ur.employee_code,
           COALESCE(NULLIF(ur.department_canonical, ''), 'Unknown') AS department
      FROM training.user_registry ur
      LEFT JOIN TrainingAcademy.learner_exclusion_list lex
             ON ur.employee_code = lex.employee_code
     -- spec 206: spine = all active MPLE users, not just FieldSpecialist.
     WHERE ur.is_active = TRUE
       AND lex.employee_code IS NULL
       AND COALESCE(ur.email, '') NOT ILIKE '%%@mple.ai'
)
"""

# Summary-specific CTE with location scope support. Used ONLY by /summary endpoint.
# Other callers of active_learners must not be affected (this is isolated to summary()).
_LOCATION_SQL = LOCATION_SQL


def _make_assigned_learners_cte_summary(
    city: Optional[str] = None, department_filter: Optional[str] = None, hub_filter: Optional[str] = None
) -> str:
    """Build a summary-specific active_learners CTE with city/department/hub scope.

    Returns SQL that selects employee_code, department, cohort_location, hub_name from ur,
    scoped by null-safe city, department, and hub predicates. Hub requires a LEFT JOIN
    LATERAL to specialist.master (hub_name is NOT on user_registry NOR specialist_360.identity);
    LATERAL picks one hub per emp so the join is null-safe AND row-count-safe — headcount
    is unchanged when no hub filter is applied.
    """
    scope_predicates = []
    if city is not None:
        scope_predicates.append(f"(CAST(%(city)s AS TEXT) IS NULL OR {_LOCATION_SQL} = CAST(%(city)s AS TEXT))")
    if department_filter is not None:
        scope_predicates.append(
            "(CAST(%(department)s AS TEXT) IS NULL OR COALESCE(NULLIF(ur.department_canonical,''),'Unknown') = CAST(%(department)s AS TEXT))"
        )
    if hub_filter is not None:
        scope_predicates.append("(CAST(%(hub)s AS TEXT) IS NULL OR COALESCE(em.hub_name, '') = CAST(%(hub)s AS TEXT))")

    # Default: no scope predicates when all params are None
    scope_clause = " AND ".join(scope_predicates) if scope_predicates else "TRUE"

    return f"""
WITH active_learners AS (
    SELECT DISTINCT ur.employee_code,
           COALESCE(NULLIF(ur.department_canonical, ''), 'Unknown') AS department,
           {_LOCATION_SQL} AS cohort_location,
           COALESCE(em.hub_name, '') AS hub_name
      FROM training.user_registry ur
      LEFT JOIN TrainingAcademy.learner_exclusion_list lex
             ON ur.employee_code = lex.employee_code
      -- hub_name lives on specialist.master (NOT specialist_360.identity, which has no
      -- hub_name column). specialist.master has MULTIPLE rows per emp_id (67 emps
      -- carry >1, with differing hub_name), so a plain JOIN would multiply the
      -- cohort and double-count those learners in every aggregate. LATERAL
      -- picks exactly ONE hub per employee, keeping one row per learner.
      LEFT JOIN LATERAL (
          SELECT m.hub_name
            FROM specialist.master m
           WHERE m.emp_id = ur.employee_code
             AND NULLIF(m.hub_name, '') IS NOT NULL
           ORDER BY m.specialist_id
           LIMIT 1
      ) em ON TRUE
     -- spec 206: spine = all active MPLE users, not just FieldSpecialist.
     WHERE ur.is_active = TRUE
       AND lex.employee_code IS NULL
       AND COALESCE(ur.email, '') NOT ILIKE '%%@mple.ai'
       AND {scope_clause}
)
"""


logger = logging.getLogger("academy-api")

# --------------------------------------------------------------------------- #
# Metrics                                                                       #
# --------------------------------------------------------------------------- #

REQ_COUNTER = Counter(
    "academy_api_requests_total",
    "academy_api request count by endpoint + status",
    ["endpoint", "status"],
)
REQ_LATENCY = Histogram(
    "academy_api_request_latency_seconds",
    "academy_api latency seconds by endpoint",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)
CACHE_COUNTER = Counter(
    "academy_api_cache_total",
    "academy_api response-cache lookups by endpoint + result (hit|miss)",
    ["endpoint", "result"],
)

# Allowed values for capability `level` + `group_by` (denylist-free validation).
_LADDER_LEVEL_NAMES = {item["key"] for item in config.ladder_levels()}
_GROUP_BY_VALUES = {"location", "manager"}
# Ascending rank over the 4-tier ladder. "Audited" and "Completed with
# Distinction" are gone: Not Started -> Incomplete -> Completed -> Expert
# Certified.
_LADDER_RANK = {
    "not_started": 0,
    "incomplete": 1,
    "completed": 2,
    "expert_certified": 3,
}
_MANDATORY_DIRECT_REPORT_SQL = mandatory_applicability_sql("ae")
_MANDATORY_FOLLOWUP_SQL = mandatory_applicability_sql("ae")
_MANDATORY_AUDIT_SQL = mandatory_applicability_sql("ae")

# mig 166 snapshot: followups/capability read the precomputed per-(learner,
# course, current wave) reconciliation instead of expanding waves × curriculum
# per request (the 504 incident). The snapshot is rebuilt inside the daily
# mple_module_sync finalize transaction; until the first rebuild lands the
# endpoints fail closed with 503 — never a silent fallback to the live path.
_SNAPSHOT_READY_SQL = "SELECT EXISTS (SELECT 1 FROM TrainingAcademy.learner_course_snapshot)"
_SNAPSHOT_NOT_BUILT_DETAIL = (
    "Learner-course progress snapshot is not yet built. It is rebuilt after "
    "every successful full module sync; retry after the next sync completes."
)

# Process-local admission guard gives an immediate 409 for duplicate clicks.
# The worker also holds a Postgres advisory lock, covering multiple API workers
# and overlap with the scheduled systemd run.
_DIGEST_RELEASE_LOCK = threading.Lock()


def _run_digest_release(request_id: str) -> None:
    """Background task: publish only after the HTTP 202 has been sent."""
    try:
        from src.workers.academy_digest_worker import run_digest

        result = run_digest(mode="adhoc")
        if result.status not in {"ok", "busy", "already_published"}:
            logger.error(
                "TrainingAcademy.digest_release.failed",
                extra={"request_id": request_id, "status": result.status, "error": result.error},
            )
        else:
            logger.info(
                "TrainingAcademy.digest_release.finished",
                extra={"request_id": request_id, "status": result.status},
            )
    except Exception:
        logger.exception("TrainingAcademy.digest_release.crashed", extra={"request_id": request_id})
    finally:
        _DIGEST_RELEASE_LOCK.release()


def _last_synced_at(conn) -> datetime:
    """Return the last fully successful module sync, never a partial-write timestamp."""
    with conn.cursor() as cur:
        try:
            return last_successful_module_sync_at(cur)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc


def _response_cache_key(endpoint: str, **filters: Any) -> Optional[str]:
    """Return the watermark-keyed response cache key, or None to bypass caching.

    None means the handler runs exactly as before: cache disabled, or the
    freshness watermark is unavailable — the handler's own watermark call then
    preserves the existing error semantics (503 via _last_synced_at, or the
    service layer's RuntimeError).
    """
    if cache_disabled():
        return None
    try:
        with pg_conn() as conn:
            synced = _last_synced_at(conn)
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT COUNT(*), MD5(COALESCE(
                        jsonb_agg(to_jsonb(cc) ORDER BY course_name)::text, '[]'
                    )) AS policy_revision
                      FROM TrainingAcademy.course_config cc
                """)
                policy_count, policy_revision = cur.fetchone()
    except Exception:
        return None
    return response_key(endpoint, synced, policy_count=policy_count, policy_revision=policy_revision, **filters)


def _cache_lookup(endpoint: str, key: Optional[str], model_cls: type) -> Optional[Any]:
    """Return the cached payload re-validated into *model_cls*, or None on miss."""
    if key is None:
        return None
    cached = get_cached(key)
    if cached is None:
        CACHE_COUNTER.labels(endpoint=endpoint, result="miss").inc()
        return None
    CACHE_COUNTER.labels(endpoint=endpoint, result="hit").inc()
    return model_cls.model_validate(cached)


def _cache_store(key: Optional[str], response: Any, ttl_seconds: int) -> None:
    """Persist a response model as JSON under *key*; no-op when bypassed."""
    if key is not None:
        set_cached(key, response.model_dump(mode="json"), ttl_seconds)


def _assignment_attribution_coverage(
    assignment_waves: int,
    department_exact: int,
    designation_exact: int,
    location_exact: int,
    manager_exact: int,
) -> AssignmentAttributionCoverage:
    """Build explicit exact-history coverage; no denominator stays unavailable."""

    def pct(exact: int) -> Optional[float]:
        if assignment_waves == 0:
            return None
        return round(100.0 * exact / assignment_waves, 1)

    return AssignmentAttributionCoverage(
        assignment_waves=assignment_waves,
        department_exact=department_exact,
        department_pct_exact=pct(department_exact),
        designation_exact=designation_exact,
        designation_pct_exact=pct(designation_exact),
        location_exact=location_exact,
        location_pct_exact=pct(location_exact),
        manager_exact=manager_exact,
        manager_pct_exact=pct(manager_exact),
    )


# =========================================================================== #
# 1.1  GET /summary — Org KPIs                                                 #
# =========================================================================== #


# pii-mask: not-applicable — aggregate training counts and percentages only
@router.get(
    "/summary",
    summary="Org-wide KPI tiles (lld §1.1)",
    response_model=OrgKPI,
)
def summary(
    city: Optional[str] = Query(None),
    department: Optional[str] = Query(None),
    hub: Optional[str] = Query(None),
    ctx: AccessContext = Depends(get_ctx),
) -> OrgKPI:
    cache_key = _response_cache_key("summary", city=city, department=department, hub=hub)
    cached = _cache_lookup("summary", cache_key, OrgKPI)
    if cached is not None:
        REQ_COUNTER.labels(endpoint="summary", status="200").inc()
        return cached
    with REQ_LATENCY.labels(endpoint="summary").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Phase 2: ONE statement.  The latest-wave reconciliation is
                # materialized once and the org KPI scalar, per-learner ladder
                # rows, course rollup (formerly the S2 build_training_list
                # call), and department health all derive from it as jsonb
                # panels.  Reconciliation semantics are unchanged from the
                # three former inline queries: S3 denominator (leaver_date IS
                # NULL, not excluded, not a vendor account), latest assignment
                # wave per learner/course projected onto the canonical current
                # curriculum, ladder buckets via ladder.py.
                # Build a summary-specific CTE with city/department/hub scope filters.
                # Hub JOIN is to specialist_360.identity (LEFT JOIN, null-safe).
                assigned_learners_cte = _make_assigned_learners_cte_summary(
                    city=city, department_filter=department, hub_filter=hub
                )
                cur.execute(
                    f"""
                    {assigned_learners_cte},
                    assignment_waves AS (
                        SELECT DISTINCT source_event.employee_code,
                               source_event.mple_user_id,
                               source_event.training_name,
                               source_event.assigned_at
                          FROM training.mple_module_event source_event
                          JOIN active_learners al
                            ON al.employee_code = source_event.employee_code
                         WHERE source_event.is_current_curriculum = TRUE
                    ), current_assignments AS (
                        SELECT DISTINCT ON (employee_code, training_name)
                               employee_code, mple_user_id, training_name, assigned_at
                          FROM assignment_waves
                         ORDER BY employee_code, training_name, assigned_at DESC, mple_user_id
                    ), reconciled_events AS (
                        SELECT ca.employee_code, ca.training_name, ca.assigned_at,
                               curriculum.module_identity,
                               curriculum.module_type,
                               COALESCE(event.completed, FALSE) AS completed,
                               event.completed_at,
                               event.score,
                               event.attempts,
                               COALESCE(event.raw_payload, '{{}}'::jsonb) AS raw_payload
                          FROM current_assignments ca
                          JOIN training.current_curriculum_module_v curriculum
                            ON curriculum.training_name = ca.training_name
                          LEFT JOIN training.academy_module_event_v event
                            ON event.mple_user_id = ca.mple_user_id
                           AND event.training_name = ca.training_name
                           AND event.assigned_at = ca.assigned_at
                           AND event.is_current_curriculum = TRUE
                           AND event.canonical_module_identity = curriculum.module_identity
                    ), waves AS (
                        -- One row per learner/course from its latest assignment wave,
                        -- projected onto the canonical current curriculum.
                        SELECT
                            mme.employee_code,
                            mme.training_name,
                            mme.assigned_at,
                            COUNT(DISTINCT mme.module_identity) AS total_modules,
                            COUNT(DISTINCT mme.module_identity) FILTER (
                                WHERE mme.completed
                            ) AS modules_completed,
                            COUNT(DISTINCT mme.module_identity) FILTER (
                                WHERE mme.module_type NOT IN ('assessment', 'evaluation')
                            ) AS content_total,
                            COUNT(DISTINCT mme.module_identity) FILTER (
                                WHERE mme.module_type NOT IN ('assessment', 'evaluation')
                                  AND mme.completed
                            ) AS content_completed,
                            COUNT(DISTINCT mme.module_identity) FILTER (
                                WHERE mme.module_type IN ('assessment', 'evaluation')
                            ) AS total_assessments,
                            COUNT(DISTINCT mme.module_identity) FILTER (
                                WHERE mme.module_type IN ('assessment', 'evaluation')
                                  AND mme.completed
                            ) AS assessments_completed,
                            -- expert_certified_count: assessments scored at or
                            -- above the 0.95 bar migration 181 locked. (Write
                            -- the ratio, never a percent sign: psycopg scans
                            -- the whole string for placeholders, comments
                            -- included, so a lone percent character raises
                            -- "incomplete placeholder" and 500s the endpoint.)
                            -- The shared
                            -- ladder CASE READS this column — it does not build
                            -- it, despite the note below. Without it /summary
                            -- raised UndefinedColumn and 500'd, taking Dashboard
                            -- and Departments down. Verified against prod with
                            -- EXPLAIN before deploy.
                            COUNT(DISTINCT mme.module_identity) FILTER (
                                WHERE mme.module_type IN ('assessment', 'evaluation')
                                  AND COALESCE(
                                      mme.score,
                                      NULLIF(mme.raw_payload ->> 'score', '')::numeric
                                  ) / NULLIF(
                                      COALESCE(
                                          NULLIF(mme.raw_payload ->> 'max_score', '')::numeric,
                                          100
                                      ), 0
                                  ) >= 0.95
                            ) AS expert_certified_count,
                            -- certified_count / distinction_count removed: they
                            -- were the RETIRED 5-tier thresholds (Certified,
                            -- Completed with Distinction), which migration 177
                            -- collapsed into the 4-tier ladder. Nothing read
                            -- either column, but the SQL still referenced the
                            -- certified_min / distinction_min placeholders
                            -- while the params dict below is empty — so every
                            -- call to
                            -- /summary raised "query parameter missing" and
                            -- returned 500. That took the Dashboard and
                            -- Departments screens down with it.
                            --
                            -- The live ladder derives expert_certified from
                            -- expert_certified_count in ladder_service, which
                            -- carries its own threshold (0.95). Do not
                            -- reintroduce these two without a consumer.
                            ROUND(
                                100.0 * COUNT(DISTINCT mme.module_identity) FILTER (
                                    WHERE mme.module_type NOT IN ('assessment', 'evaluation')
                                      AND mme.completed
                                )
                                / NULLIF(COUNT(DISTINCT mme.module_identity) FILTER (
                                    WHERE mme.module_type NOT IN ('assessment', 'evaluation')
                                ), 0),
                                2
                            ) AS completion_pct,
                            BOOL_OR(
                                mme.completed
                                OR mme.completed_at IS NOT NULL
                                OR COALESCE(mme.attempts, NULLIF(mme.raw_payload ->> 'attempts', '')::numeric::int, 0) > 0
                                OR COALESCE(mme.score, NULLIF(mme.raw_payload ->> 'score', '')::numeric) IS NOT NULL
                            ) AS has_activity,
                            ROUND(AVG(COALESCE(
                                mme.score,
                                NULLIF(mme.raw_payload ->> 'score', '')::numeric
                            )), 2) AS avg_score
                          FROM reconciled_events mme
                         GROUP BY mme.employee_code, mme.training_name, mme.assigned_at
                    ),
                    levels_computed AS (
                        -- The shared ladder CASE tests a column named
                        -- `activity`; this query calls the same thing
                        -- `has_activity`. A sibling alias CANNOT satisfy it:
                        -- SQL does not expose a SELECT-list alias to other
                        -- expressions in the SAME SELECT, so aliasing it beside
                        -- the fragment still resolves `activity` against
                        -- `waves`, where it does not exist — UndefinedColumn,
                        -- /summary 500s, Dashboard and Departments with it.
                        --
                        -- The alias must live in an INNER scope, which is what
                        -- every other caller does (training_service,
                        -- manager_service and the snapshot worker all select
                        -- sub.* over a subquery that exposes `activity`).
                        --
                        -- NOTE: this block is inside an f-string. Never write
                        -- the fragment's placeholder name in braces in a
                        -- comment here: it interpolates, and a multi-line CASE
                        -- landing inside a `--` comment leaves a bare WHEN and
                        -- a syntax error.
                        SELECT
                            employee_code,
                            training_name,
                            assigned_at,
                            completion_pct,
                            has_activity,
                            avg_score,
                            {LADDER_CASE_SQL} AS ladder_level
                          FROM (
                            -- waves.* rather than an explicit list: the fragment
                            -- reads six inputs and `waves` is edited elsewhere;
                            -- naming them here would silently drop one the day
                            -- the CTE grows a column.
                            -- INT, not the raw boolean: the fragment tests
                            -- `activity = 0`, and every other caller feeds it an
                            -- integer flag (ladder_service builds
                            -- "THEN 0 ELSE 1 END AS activity"). The boolean
                            -- fails with "operator does not exist:
                            -- boolean = integer".
                            SELECT waves.*,
                                   CASE WHEN has_activity THEN 1 ELSE 0 END AS activity
                              FROM waves
                          ) AS waves_aliased
                    ), current_people AS (
                        SELECT DISTINCT ON (employee_code, training_name)
                               employee_code, training_name, assigned_at,
                               ladder_level, completion_pct, has_activity, avg_score
                          FROM levels_computed
                         ORDER BY employee_code, training_name, assigned_at DESC
                    ), learner_rollup AS (
                        SELECT employee_code,
                               ROUND(AVG(completion_pct), 2) AS completion_pct,
                               BOOL_OR(has_activity) AS adopted
                          FROM current_people
                         GROUP BY employee_code
                    ), dept_panel AS (
                        SELECT al.department,
                               COUNT(*) AS headcount,
                               COUNT(lr.employee_code) AS headcount_assigned,
                               ROUND(
                                   100.0 * COUNT(*) FILTER (WHERE lr.adopted)
                                   / NULLIF(COUNT(*) FILTER (WHERE lr.employee_code IS NOT NULL), 0),
                                   1
                               ) AS pct_adopted,
                               -- Department health includes every active person;
                               -- active people without an LMS assignment contribute 0.
                               ROUND(AVG(COALESCE(lr.completion_pct, 0)), 1) AS pct_completed
                          FROM active_learners al
                          LEFT JOIN learner_rollup lr ON lr.employee_code = al.employee_code
                         GROUP BY al.department
                    ), course_module_rollup AS (
                        SELECT training_name,
                               module_type,
                               COUNT(DISTINCT module_identity) AS count,
                               COUNT(*) AS assignment_count,
                               COUNT(*) FILTER (WHERE completed) AS completed_count,
                               ROUND(100.0 * COUNT(*) FILTER (WHERE completed) / NULLIF(COUNT(*), 0), 2) AS pct_completed,
                               COALESCE(SUM(COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)), 0) AS score_sum,
                               COUNT(COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)) AS score_count,
                               ROUND(AVG(COALESCE(score, NULLIF(raw_payload ->> 'score', '')::numeric)), 2) AS avg_score
                          FROM reconciled_events
                         GROUP BY training_name, module_type
                    ), course_rollup AS (
                        SELECT training_name,
                               COUNT(*) AS headcount_assigned,
                               ROUND(100.0 * COUNT(*) FILTER (
                                   WHERE ladder_level IN ('expert_certified', 'completed')
                               ) / NULLIF(COUNT(*), 0), 2) AS pct_completed,
                               ROUND(AVG(avg_score), 2) AS avg_score
                          FROM current_people
                         GROUP BY training_name
                    ), courses_panel AS (
                        SELECT c.training_name,
                               c.headcount_assigned,
                               c.pct_completed,
                               c.avg_score,
                               COALESCE(jsonb_agg(jsonb_build_object(
                                   'module_type', m.module_type,
                                   'count', m.count,
                                   'assignment_count', m.assignment_count,
                                   'completed_count', m.completed_count,
                                   'pct_completed', m.pct_completed,
                                   'score_sum', m.score_sum,
                                   'score_count', m.score_count,
                                   'avg_score', m.avg_score
                               ) ORDER BY m.module_type) FILTER (WHERE m.module_type IS NOT NULL), '[]'::jsonb) AS modules
                          FROM course_rollup c
                          LEFT JOIN course_module_rollup m USING (training_name)
                         GROUP BY c.training_name, c.headcount_assigned, c.pct_completed, c.avg_score
                    )
                    SELECT
                        (SELECT jsonb_build_object(
                            'headcount_assigned', (SELECT COUNT(DISTINCT employee_code) FROM active_learners),
                            'avg_score', (
                                SELECT ROUND(AVG(COALESCE(
                                    mme.score,
                                    NULLIF(mme.raw_payload ->> 'score', '')::numeric
                                )), 2)
                                  FROM reconciled_events mme
                                 WHERE mme.module_type IN ('assessment', 'evaluation')
                            )
                        )) AS org,
                        (SELECT COALESCE(jsonb_agg(
                                   to_jsonb(current_people) ORDER BY employee_code, training_name, assigned_at
                               ), '[]'::jsonb)
                           FROM current_people) AS people,
                        (SELECT COALESCE(jsonb_agg(to_jsonb(courses_panel) ORDER BY training_name), '[]'::jsonb)
                           FROM courses_panel) AS courses,
                        (SELECT COALESCE(jsonb_agg(to_jsonb(dept_panel) ORDER BY pct_completed DESC NULLS LAST, department), '[]'::jsonb)
                           FROM dept_panel) AS depts,
                        (SELECT COALESCE(jsonb_agg(DISTINCT cohort_location ORDER BY cohort_location), '[]'::jsonb)
                           FROM active_learners
                          WHERE cohort_location IS NOT NULL) AS locations,
                        (SELECT COALESCE(jsonb_agg(DISTINCT department ORDER BY department), '[]'::jsonb)
                           FROM active_learners
                          WHERE department IS NOT NULL) AS departments,
                        (SELECT COALESCE(jsonb_agg(DISTINCT hub_name ORDER BY hub_name), '[]'::jsonb)
                           FROM active_learners
                          WHERE hub_name != '') AS hubs,
                        {DASHBOARD_METRICS_SELECT_SQL} AS dashboard_metrics
                    """,
                    {"city": city, "department": department, "hub": hub},
                )
                payload_row = cur.fetchone()
                org_payload, people_rows, course_rows, dept_rows, locations, departments, hubs, dashboard_metrics = (
                    payload_row or ({}, [], [], [], [], [], [], None)
                )
                last_synced = _last_synced_at(conn)

    headcount_assigned = int(org_payload.get("headcount_assigned") or 0)
    org_avg_raw = org_payload.get("avg_score")
    org_avg_score = float(org_avg_raw) if org_avg_raw is not None else None

    # Convert the people panel to the row dicts the ladder/KPI assembly expects.
    levels: list[dict[str, Any]] = []
    for row in people_rows or []:
        levels.append(
            {
                "employee_code": row["employee_code"],
                "training_name": row["training_name"],
                "assigned_at": row["assigned_at"],
                "ladder_level": row["ladder_level"],
                # float() — jsonb/ROUND() may surface Decimal; coerce so the
                # avg_completion sum() below doesn't mix float + Decimal (TypeError).
                "completion_pct": float(row["completion_pct"]) if row["completion_pct"] is not None else 0.0,
                "has_activity": bool(row["has_activity"]),
            }
        )

    by_ladder: dict[str, int] = {item["key"]: 0 for item in config.ladder_levels()}
    training_ladder_counts: dict[str, dict[str, int]] = {}
    adopted = completed = not_started = 0
    learner_levels: dict[Any, list[dict]] = {}
    for row in levels:
        by_ladder[row["ladder_level"]] = by_ladder.get(row["ladder_level"], 0) + 1
        course_counts = training_ladder_counts.setdefault(
            row["training_name"], {item["key"]: 0 for item in config.ladder_levels()}
        )
        course_counts[row["ladder_level"]] = course_counts.get(row["ladder_level"], 0) + 1
        learner_levels.setdefault(row["employee_code"], []).append(row)
    completed_levels = {"expert_certified", "completed"}
    adopted = sum(1 for rows in learner_levels.values() if any(r["has_activity"] for r in rows))
    # The three funnel segments MUST partition the enrolled cohort exactly once each,
    # so they are cut on a single predicate ladder rather than two independent ones.
    # `completed` previously tested ladder_level while `not_started` tested has_activity;
    # a learner whose courses read completed but who carries no activity rows (legacy or
    # backfilled completions) satisfied BOTH, double-counting them and letting
    # `adopted - completed` go negative.
    not_started = sum(1 for rows in learner_levels.values() if all(not r["has_activity"] for r in rows))
    completed = sum(
        1
        for rows in learner_levels.values()
        if rows and any(r["has_activity"] for r in rows) and all(r["ladder_level"] in completed_levels for r in rows)
    )
    learners_doing = adopted - completed

    # Training rates use the assigned cohort, never the whole employee registry.
    # Active employees without an LMS assignment remain visible in HEADCOUNT but
    # cannot depress adoption/completion/average-completion percentages.
    assigned_learners = len(learner_levels)
    pct_adopted = round(100.0 * adopted / assigned_learners, 2) if assigned_learners else 0.0
    pct_completed = round(100.0 * completed / assigned_learners, 2) if assigned_learners else 0.0
    learner_completion = [
        sum(r["completion_pct"] for r in rows) / len(rows) for rows in learner_levels.values() if rows
    ]
    avg_completion = round(sum(learner_completion) / assigned_learners, 2) if assigned_learners else 0.0

    # Course bars derive from the same single reconciliation (phase 2) instead
    # of a second pass through the S2 list service, so org tiles, course bars,
    # and module-type totals can never disagree about the cohort.  The panel
    # mirrors the S2 contract: latest wave per learner/course, five-rung
    # ladder, module rollups at (training, module_type) grain.
    by_training = [
        TrainingSummary(
            training_id=course["training_name"],
            training_name=course["training_name"],
            headcount_assigned=int(course["headcount_assigned"] or 0),
            pct_completed=float(course["pct_completed"] or 0),
            avg_score=float(course["avg_score"]) if course["avg_score"] is not None else None,
            modules=[ModuleBreakdown(**module) for module in (course["modules"] or [])],
        )
        for course in (course_rows or [])
    ]
    module_type_counts: dict[str, dict[str, int | float]] = {}
    for item in by_training:
        for module in item.modules:
            counts = module_type_counts.setdefault(
                module.module_type,
                {"count": 0, "assigned": 0, "completed": 0, "score_count": 0, "score_sum": 0.0},
            )
            counts["count"] += module.count
            counts["assigned"] += module.assignment_count
            counts["completed"] += module.completed_count
            counts["score_count"] += module.score_count
            counts["score_sum"] += module.score_sum
    by_module_type = [
        ModuleBreakdown(
            module_type=module_type,
            count=counts["count"],
            assignment_count=counts["assigned"],
            completed_count=counts["completed"],
            pct_completed=round(
                100.0 * counts["completed"] / counts["assigned"],
                2,
            )
            if counts["assigned"]
            else 0.0,
            score_count=int(counts["score_count"]),
            score_sum=float(counts["score_sum"]),
            avg_score=round(counts["score_sum"] / counts["score_count"], 2) if counts["score_count"] else None,
        )
        for module_type, counts in sorted(module_type_counts.items())
    ]
    ladder_by_training = []
    for item in by_training:
        course_counts = training_ladder_counts.get(
            item.training_name, {level["key"]: 0 for level in config.ladder_levels()}
        )
        ladder_by_training.append(
            TrainingLadderSummary(
                training_id=item.training_id,
                training_name=item.training_name,
                by_ladder=course_counts,
                total=sum(course_counts.values()),
            )
        )
    # get_compliance_metrics keeps its own query: mandatory-only compliance is
    # a different grain (latest assignment keys from
    # assignment_department_attribution_v plus course_config/training_matrix
    # applicability joins), so it cannot share this reconciliation CTE without
    # changing its meaning.
    compliance = get_compliance_metrics()
    compliance_by_department = {item.department: item.pct_compliant for item in compliance.by_department}
    by_dept: list[DeptSummary] = [
        DeptSummary(
            dept_code=dept["department"],
            dept_name=dept["department"],
            headcount_assigned=int(dept["headcount_assigned"] or 0),
            enrolled_users=int(dept["headcount_assigned"] or 0),
            pct_adopted=float(dept["pct_adopted"] or 0.0),
            pct_completed=float(dept["pct_completed"] or 0.0),
            pct_compliant=compliance_by_department.get(dept["department"]),
        )
        for dept in (dept_rows or [])
    ]

    department_known = sum(item.headcount_assigned for item in by_dept if item.dept_code != "Unknown")
    department_unknown = max(0, headcount_assigned - department_known)
    department_coverage = DepartmentCoverage(
        known=department_known,
        unknown=department_unknown,
        total=headcount_assigned,
        pct_known=round(100.0 * department_known / headcount_assigned, 2) if headcount_assigned else 0.0,
    )

    REQ_COUNTER.labels(endpoint="summary", status="200").inc()
    # Build filter_options from unfiltered locations/departments/hubs lists.
    filter_opts = TrainingFilterOptions(
        departments=[d for d in (departments or []) if d],
        locations=[l for l in (locations or []) if l],
        hubs=[h for h in (hubs or []) if h],
    )
    result = OrgKPI(
        **normalize_dashboard_metrics(dashboard_metrics),
        last_synced_at=last_synced,
        headcount_assigned=headcount_assigned,
        enrolled_users=assigned_learners,
        learners_adopted=adopted,
        learners_completed=completed,
        learners_completed_all=completed,
        learners_doing=learners_doing,
        learners_not_started=not_started,
        pct_adopted=pct_adopted,
        pct_completed=pct_completed,
        avg_completion_pct=avg_completion,
        avg_score=org_avg_score,
        department_coverage=department_coverage,
        by_ladder=by_ladder,
        by_training=by_training,
        by_module_type=by_module_type,
        ladder_by_training=ladder_by_training,
        by_dept=by_dept,
        filter_options=filter_opts,
    )
    _cache_store(cache_key, result, TTL_ANALYTICS)
    return result


# =========================================================================== #
# 1.2  GET /trainings — Course explorer list                                   #
# =========================================================================== #


# pii-mask: not-applicable — aggregate course metadata and counts only
@router.get(
    "/trainings",
    summary="Course explorer list (lld §1.2)",
    response_model=TrainingListResponse,
)
def trainings(
    department: Optional[str] = Query(None),
    manager: Optional[str] = Query(None, description="reporting-manager email"),
    location: Optional[str] = Query(None),
    ctx: AccessContext = Depends(get_ctx),
) -> TrainingListResponse:
    cache_key = _response_cache_key("trainings", department=department, manager=manager, location=location)
    cached = _cache_lookup("trainings", cache_key, TrainingListResponse)
    if cached is not None:
        REQ_COUNTER.labels(endpoint="trainings", status="200").inc()
        return cached
    with REQ_LATENCY.labels(endpoint="trainings").time():
        # One scan (phase 2): the combined query returns course rows plus the
        # unfiltered filter-options payload; the options call below only
        # normalizes it and keeps the watermark-keyed cache warm.
        response, options_payload = get_training_list_with_options(
            department=department,
            manager=manager,
            location=location,
        )
        options = TrainingFilterOptions(**get_training_filter_options(options_payload))
    REQ_COUNTER.labels(endpoint="trainings", status="200").inc()
    result = response.model_copy(update={"filter_options": options})
    _cache_store(cache_key, result, TTL_ANALYTICS)
    return result


# =========================================================================== #
# 1.3  GET /trainings/{training_id} — Course detail                            #
# =========================================================================== #


# pii-mask: not-applicable — aggregate course metrics only, no customer data
@router.get(
    "/trainings/{training_id}",
    summary="Course detail + funnel/velocity/monthly buckets (lld §1.3)",
    response_model=TrainingDetailResponse,
)
def training_detail(
    training_id: str,
    department: Optional[str] = Query(None),
    manager: Optional[str] = Query(None, description="reporting-manager email"),
    location: Optional[str] = Query(None),
    ctx: AccessContext = Depends(get_ctx),
) -> TrainingDetailResponse:
    cache_key = _response_cache_key(
        "training_detail",
        training_id=training_id,
        department=department,
        manager=manager,
        location=location,
    )
    cached = _cache_lookup("training_detail", cache_key, TrainingDetailResponse)
    if cached is not None:
        REQ_COUNTER.labels(endpoint="training_detail", status="200").inc()
        return cached
    try:
        with REQ_LATENCY.labels(endpoint="training_detail").time():
            response, internals = get_training_detail_bundle(
                training_id,
                department=department,
                manager=manager,
                location=location,
            )
    except TrainingNotFoundError as exc:
        REQ_COUNTER.labels(endpoint="training_detail", status="400").inc()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    REQ_COUNTER.labels(endpoint="training_detail", status="200").inc()
    result = response.model_copy(
        update={
            "ladder_counts": internals.ladder_counts,
            "module_rows": [TrainingModuleRow(**row) for row in internals.module_rows],
            "department_breakdown": [TrainingDepartmentBreakdown(**row) for row in internals.department_breakdown],
        }
    )
    _cache_store(cache_key, result, TTL_ANALYTICS)
    return result


# =========================================================================== #
# 1.3b GET /trainings/{training_id}/learners — Per-learner course roster       #
# =========================================================================== #


# pii-mask: not-applicable — learner name/employee_code are workforce identity,
# visible to every authenticated TrainingAcademy user per the locked PRD ruling
@router.get(
    "/trainings/{training_id}/learners",
    summary="Per-learner roster for one course (latest assignment wave)",
    response_model=TrainingLearnersResponse,
)
def training_learners(
    training_id: str,
    department: Optional[str] = Query(None),
    manager: Optional[str] = Query(None, description="reporting-manager email"),
    location: Optional[str] = Query(None),
    ctx: AccessContext = Depends(get_ctx),
) -> TrainingLearnersResponse:
    cache_key = _response_cache_key(
        "training_learners",
        training_id=training_id,
        department=department,
        manager=manager,
        location=location,
    )
    cached = _cache_lookup("training_learners", cache_key, TrainingLearnersResponse)
    if cached is not None:
        REQ_COUNTER.labels(endpoint="training_learners", status="200").inc()
        return cached
    try:
        with REQ_LATENCY.labels(endpoint="training_learners").time():
            result = get_training_learners(
                training_id,
                department=department,
                manager=manager,
                location=location,
            )
    except TrainingNotFoundError as exc:
        REQ_COUNTER.labels(endpoint="training_learners", status="400").inc()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception:
        # sec-review: never surface str(exc) to the caller — logger.exception
        # captures the full trace server-side; client gets a generic message.
        logger.exception("training_learners failed")
        REQ_COUNTER.labels(endpoint="training_learners", status="500").inc()
        raise HTTPException(status_code=500, detail="training_learners computation failed")
    REQ_COUNTER.labels(endpoint="training_learners", status="200").inc()
    _cache_store(cache_key, result, TTL_ANALYTICS)
    return result


# =========================================================================== #
# 1.4  GET /departments/{dept_code}/agents — Dept drill-down                   #
# =========================================================================== #


# pii-mask: not-applicable — internal employee directory fields, no customer PII
@router.get(
    "/departments/{dept_code}/agents",
    summary="Dept agent drill-down (lld §1.4)",
    response_model=DeptDrillDownResponse,
)
def dept_agents(
    dept_code: str,
    ctx: AccessContext = Depends(get_ctx),
) -> DeptDrillDownResponse:
    cache_key = _response_cache_key("dept_agents", dept_code=dept_code)
    cached = _cache_lookup("dept_agents", cache_key, DeptDrillDownResponse)
    if cached is not None:
        REQ_COUNTER.labels(endpoint="dept_agents", status="200").inc()
        return cached
    with REQ_LATENCY.labels(endpoint="dept_agents").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    WITH identity_one AS (
                        SELECT DISTINCT ON (i.emp_id)
                               i.emp_id,
                               i.doj,
                               COALESCE(
                                   '/v1/TrainingAcademy/learner-photo/file/' || lp.storage_key,
                                   i.photo_url
                               ) AS photo_url
                          FROM specialist_360.identity i
                          LEFT JOIN TrainingAcademy.learner_photo lp
                                 ON lp.employee_code = i.emp_id
                         WHERE i.is_deleted = FALSE AND i.leaver_date IS NULL
                         ORDER BY i.emp_id, i.updated_at DESC NULLS LAST, i.specialist_id DESC
                    ), manager_names AS (
                        -- Phase 3: canonical single-pass manager-name lookup
                        -- (same CTE as manager_service / capability / followups)
                        -- replaces the per-agent-row LATERAL name probe.
                        SELECT LOWER(TRIM(email)) AS manager_email,
                               MIN(NULLIF(name, '')) AS manager_name
                          FROM training.user_registry
                         WHERE NULLIF(TRIM(email), '') IS NOT NULL
                         GROUP BY LOWER(TRIM(email))
                    ), dept_agents AS (
                        SELECT DISTINCT ON (ur.employee_code)
                               ur.employee_code, ur.name, ur.designation,
                               io.doj, io.photo_url,
                               COALESCE(NULLIF(ur.head_qtr, ''), NULLIF(ur.zone, ''), NULLIF(ur.region, '')) AS location,
                               COALESCE(mn.manager_name, NULLIF(ur.reporting_manager_id, '')) AS reporting_manager
                          FROM training.user_registry ur
                          -- spec 206: identity_one LEFT-JOINed for doj/photo enrichment
                          -- only; spine = ur.is_active (all active MPLE users, not just
                          -- FieldSpecialist). doj/photo NULL for non-FieldSpecialist is fine.
                          LEFT JOIN identity_one io ON io.emp_id = ur.employee_code
                          LEFT JOIN manager_names mn
                            ON mn.manager_email = LOWER(TRIM(ur.reporting_manager_id))
                         WHERE COALESCE(NULLIF(ur.department_canonical, ''), 'Unknown') = %(dept_code)s
                           AND ur.is_active = TRUE
                           AND COALESCE(ur.email,'') NOT LIKE '%%@mple.ai'
                           AND NOT EXISTS (
                               SELECT 1 FROM TrainingAcademy.learner_exclusion_list lex
                                WHERE lex.employee_code = ur.employee_code
                           )
                         ORDER BY ur.employee_code
                    ), waves AS (
                        SELECT mme.employee_code, mme.training_name, mme.assigned_at,
                               -- Display progress counts every curriculum item.
                               -- Ladder math below retains content/assessment separation.
                               COUNT(*) AS total_modules,
                               COUNT(*) FILTER (WHERE mme.completed) AS modules_completed,
                               COUNT(*) FILTER (
                                   WHERE mme.module_type NOT IN ('assessment','evaluation')
                               ) AS content_total,
                               COUNT(*) FILTER (
                                   WHERE mme.module_type NOT IN ('assessment','evaluation')
                                     AND mme.completed
                               ) AS content_completed,
                               COUNT(*) FILTER (WHERE mme.module_type IN ('assessment','evaluation')) AS total_assessments,
                               COUNT(*) FILTER (WHERE mme.module_type IN ('assessment','evaluation') AND mme.completed) AS assessments_completed,
                               ROUND(
                                   100.0 * COUNT(*) FILTER (
                                       WHERE mme.module_type NOT IN ('assessment','evaluation')
                                         AND mme.completed
                                   ) / NULLIF(COUNT(*) FILTER (
                                       WHERE mme.module_type NOT IN ('assessment','evaluation')
                                   ), 0),
                                   2
                               ) AS completion_pct,
                               SUM(COALESCE(mme.score, NULLIF(mme.raw_payload ->> 'score', '')::numeric))
                                   FILTER (WHERE mme.module_type IN ('assessment','evaluation')) AS score_sum,
                               COUNT(COALESCE(mme.score, NULLIF(mme.raw_payload ->> 'score', '')::numeric))
                                   FILTER (WHERE mme.module_type IN ('assessment','evaluation')) AS score_count,
                               -- certified_count / distinction_count removed:
                               -- retired 5-tier thresholds (migration 177 collapsed
                               -- them into the 4-tier ladder). Nothing read either
                               -- alias, but the SQL still referenced
                               -- the certified_min placeholder / the distinction_min placeholder while the
                               -- params dict passes neither — so the endpoint raised
                               -- "query parameter missing" and returned 500.
                               SUM(COALESCE(mme.attempts, NULLIF(mme.raw_payload ->> 'attempts', '')::numeric::int, 0)) AS attempts,
                               BOOL_OR(
                                   mme.completed
                                   OR mme.completed_at IS NOT NULL
                                   OR COALESCE(mme.attempts, NULLIF(mme.raw_payload ->> 'attempts', '')::numeric::int, 0) > 0
                                   OR COALESCE(mme.score, NULLIF(mme.raw_payload ->> 'score', '')::numeric) IS NOT NULL
                               ) AS has_activity,
                               -- LADDER_CASE_SQL reads `activity` and
                               -- `expert_certified_count`. Without them the CASE
                               -- raises UndefinedColumn and this endpoint 500s.
                               CASE WHEN BOOL_OR(
                                   mme.completed
                                   OR mme.completed_at IS NOT NULL
                                   OR COALESCE(mme.attempts, NULLIF(mme.raw_payload ->> 'attempts', '')::numeric::int, 0) > 0
                                   OR COALESCE(mme.score, NULLIF(mme.raw_payload ->> 'score', '')::numeric) IS NOT NULL
                               ) THEN 1 ELSE 0 END AS activity,
                               COUNT(DISTINCT mme.module_identity) FILTER (
                                   WHERE mme.module_type IN ('assessment', 'evaluation')
                                     AND COALESCE(
                                         mme.score,
                                         NULLIF(mme.raw_payload ->> 'score', '')::numeric
                                     ) / NULLIF(
                                         COALESCE(
                                             NULLIF(mme.raw_payload ->> 'max_score', '')::numeric,
                                             100
                                         ), 0
                                     ) >= 0.95
                               ) AS expert_certified_count
                          FROM training.mple_module_event mme
                          JOIN dept_agents da ON da.employee_code = mme.employee_code
                         GROUP BY mme.employee_code, mme.training_name, mme.assigned_at
                    ), wave_levels AS (
                        SELECT waves.*,
                               {LADDER_CASE_SQL} AS ladder_level
                          FROM waves
                    ), current_levels AS (
                        SELECT DISTINCT ON (employee_code, training_name) *
                          FROM wave_levels
                         ORDER BY employee_code, training_name, assigned_at DESC
                    ), ladder_counts_data AS (
                        SELECT employee_code, JSONB_OBJECT_AGG(ladder_level, cnt) AS ladder_counts
                          FROM (SELECT employee_code, ladder_level, COUNT(DISTINCT training_name) AS cnt
                                  FROM current_levels
                                 GROUP BY employee_code, ladder_level) t
                         GROUP BY employee_code
                    ), learner_rollup AS (
                        SELECT employee_code,
                               ROUND(AVG(completion_pct),2) AS completion_pct,
                               SUM(modules_completed) AS modules_done,
                               SUM(total_modules) AS modules_total,
                               COUNT(*) AS courses_assigned,
                               COUNT(*) FILTER (WHERE ladder_level IN (
                                   'completed', 'expert_certified'
                               )) AS courses_completed,
                               COUNT(*) FILTER (WHERE ladder_level = 'expert_certified') AS certifications_held,
                               ROUND(SUM(score_sum) / NULLIF(SUM(score_count), 0), 2) AS avg_score,
                               SUM(attempts) AS attempts,
                               BOOL_OR(has_activity) AS has_activity
                          FROM current_levels
                         GROUP BY employee_code
                    ), course_ladders AS (
                        SELECT employee_code,
                               JSONB_AGG(
                                   JSONB_BUILD_OBJECT(
                                       'training_id', training_name,
                                       'training_name', training_name,
                                       'assigned_at', assigned_at,
                                       'ladder_level', ladder_level
                                   )
                                   ORDER BY training_name, assigned_at
                               ) AS course_ladder
                          FROM current_levels
                         GROUP BY employee_code
                    )
                    SELECT da.employee_code, da.name, da.designation,
                           da.doj, da.photo_url,
                           COALESCE(lr.completion_pct,0), COALESCE(lr.courses_completed,0),
                           COALESCE(lr.courses_assigned,0), COALESCE(lr.modules_done,0),
                           COALESCE(lr.modules_total,0), COALESCE(lr.has_activity,FALSE),
                           COALESCE(lr.certifications_held,0), lr.avg_score, lr.attempts,
                           COALESCE(cl.course_ladder, '[]'::jsonb),
                           COALESCE(lc.ladder_counts, '{{}}'::jsonb),
                           da.location, da.reporting_manager
                      FROM dept_agents da
                      LEFT JOIN learner_rollup lr ON lr.employee_code = da.employee_code
                      LEFT JOIN course_ladders cl ON cl.employee_code = da.employee_code
                      LEFT JOIN ladder_counts_data lc ON lc.employee_code = da.employee_code
                     ORDER BY COALESCE(lr.completion_pct,0) DESC, da.name ASC
                    """,
                    {
                        "dept_code": dept_code,
                    },
                )
                rows = cur.fetchall()
                cur.execute(
                    """
                    WITH active_registry AS (
                        -- spec 206: spine = all active MPLE users, not just FieldSpecialist
                        SELECT DISTINCT ur.employee_code, ur.department_canonical AS department
                          FROM training.user_registry ur
                         WHERE ur.is_active = TRUE
                           AND COALESCE(ur.email, '') NOT ILIKE '%%@mple.ai'
                           AND NOT EXISTS (
                               SELECT 1 FROM TrainingAcademy.learner_exclusion_list lex
                                WHERE lex.employee_code = ur.employee_code
                           )
                    )
                    SELECT COUNT(*) FILTER (
                               WHERE department IS NOT NULL AND department <> ''
                           ) AS department_known,
                           COUNT(*) AS active_total
                      FROM active_registry
                    """
                )
                coverage_row = cur.fetchone() or (0, 0)
                last_synced = _last_synced_at(conn)
    agents = [
        AgentDrillDownRow(
            employee_code=r[0],
            name=r[1],
            designation=r[2] or "",
            doj=r[3],
            location=r[16],
            reporting_manager=r[17],
            completion_pct=float(r[5] or 0),
            courses_completed=int(r[6] or 0),
            courses_assigned=int(r[7] or 0),
            modules_done=int(r[8] or 0),
            modules_total=int(r[9] or 0),
            has_activity=bool(r[10]),
            certifications_held=int(r[11] or 0),
            course_ladder=r[14] or [],
            ladder_counts=dict(r[15]) if r[15] else {},
            avg_assessment_score=float(r[12]) if r[12] is not None else None,
            attempts_total=int(r[13]) if r[13] is not None else None,
            photo_url=r[4],
        )
        for r in rows
    ]
    REQ_COUNTER.labels(endpoint="dept_agents", status="200").inc()
    result = DeptDrillDownResponse(
        dept_code=dept_code,
        dept_name=dept_code,
        agents=agents,
        headcount_active=len(agents),
        pct_completed=(round(sum(a.completion_pct for a in agents) / len(agents), 2) if agents else 0.0),
        department_coverage_known=int(coverage_row[0] or 0),
        department_coverage_total=int(coverage_row[1] or 0),
        department_coverage_pct=(
            round(100.0 * int(coverage_row[0] or 0) / int(coverage_row[1] or 0), 2) if coverage_row[1] else 0.0
        ),
        last_synced_at=last_synced,
    )
    _cache_store(cache_key, result, TTL_ANALYTICS)
    return result


# =========================================================================== #
# 1.5  GET /learners?q= — Search                                               #
# =========================================================================== #


# pii-mask: not-applicable — internal employee directory fields, no customer PII
@router.get(
    "/learners",
    summary="Learner search: name / employee_code / dept (lld §1.5)",
    response_model=LearnerSearchResponse,
)
def learners(
    q: str = Query(min_length=1, max_length=128, description="name / employee_code / dept"),
    ctx: AccessContext = Depends(get_ctx),
) -> LearnerSearchResponse:
    like = f"%{q}%"
    cache_key = _response_cache_key("learners", q=q)
    cached = _cache_lookup("learners", cache_key, LearnerSearchResponse)
    if cached is not None:
        REQ_COUNTER.labels(endpoint="learners", status="200").inc()
        return cached
    with REQ_LATENCY.labels(endpoint="learners").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Phase 3: LIMIT inside the `matched` CTE first (same ordered
                # candidate set + limit semantics as before), then ONE
                # pre-aggregated per-learner progress pass over those ≤limit
                # employees — replaces the per-candidate-row correlated
                # LATERAL progress subquery.
                cur.execute(
                    """
                    WITH matched AS (
                        -- spec 206: spine = all active MPLE users, not just FieldSpecialist
                        SELECT ur.employee_code, ur.name, ur.department_canonical AS department, ur.designation
                          FROM training.user_registry ur
                         WHERE ur.is_active = TRUE
                           AND (ur.email IS NULL OR ur.email NOT ILIKE '%%@mple.ai')
                           AND NOT EXISTS (
                               SELECT 1 FROM TrainingAcademy.learner_exclusion_list lex
                                WHERE lex.employee_code = ur.employee_code
                           )
                           AND (ur.name ILIKE %s
                            OR ur.employee_code ILIKE %s
                            OR COALESCE(ur.department_canonical, '') ILIKE %s)
                         ORDER BY ur.name, ur.employee_code
                         LIMIT %s
                    ), wave_progress AS (
                        SELECT DISTINCT ON (mme.employee_code, mme.training_name)
                               mme.employee_code,
                               mme.training_name,
                               100.0 * COUNT(*) FILTER (
                                   WHERE mme.module_type NOT IN ('assessment','evaluation')
                                     AND mme.completed
                               ) / NULLIF(COUNT(*) FILTER (
                                   WHERE mme.module_type NOT IN ('assessment','evaluation')
                               ), 0) AS wave_pct
                          FROM training.mple_module_event mme
                          JOIN matched m ON m.employee_code = mme.employee_code
                         GROUP BY mme.employee_code, mme.training_name, mme.assigned_at
                         ORDER BY mme.employee_code, mme.training_name, mme.assigned_at DESC
                    ), progress AS (
                        SELECT employee_code,
                               ROUND(AVG(wave_pct),2) AS completion_pct,
                               COUNT(*) AS courses_assigned
                          FROM wave_progress
                         GROUP BY employee_code
                    )
                    SELECT m.employee_code, m.name, m.department, m.designation,
                           COALESCE(progress.completion_pct,0),
                           COALESCE(progress.courses_assigned,0),
                           em.hub_name,
                           m_city.location,
                           m_city.reporting_manager,
                           em.status,
                           cm.collection_type
                      FROM matched m
                      LEFT JOIN progress ON progress.employee_code = m.employee_code
                      -- City + reporting_manager from user_registry (canonical location + mgr id)
                      LEFT JOIN LATERAL (
                          SELECT ur.reporting_manager_id AS reporting_manager,
                                 CASE
                                     WHEN LOWER(TRIM(COALESCE(NULLIF(ur.head_qtr, ''), NULLIF(ur.zone, ''), NULLIF(ur.region, '')))) IN ('bangalore', 'bengaluru', 'banglore')
                                         THEN 'Bengaluru'
                                     WHEN LOWER(TRIM(COALESCE(NULLIF(ur.head_qtr, ''), NULLIF(ur.zone, ''), NULLIF(ur.region, '')))) IN ('noa', 'noida')
                                         THEN 'Noida'
                                     ELSE COALESCE(NULLIF(ur.head_qtr, ''), NULLIF(ur.zone, ''), NULLIF(ur.region, ''))
                                 END AS location
                            FROM training.user_registry ur
                           WHERE ur.employee_code = m.employee_code
                      ) m_city ON TRUE
                      -- LATERAL dedup: emp_id is non-unique in specialist.master
                      -- (297 dup emp_ids in prod, 2026-07-29) — a plain join
                      -- fans out and duplicates search results.
                      LEFT JOIN LATERAL (
                          SELECT m2.specialist_id, m2.hub_name, m2.status
                            FROM specialist.master m2
                           WHERE m2.emp_id = m.employee_code
                           ORDER BY (m2.status = 'active' AND m2.is_deleted = FALSE) DESC,
                                    m2.specialist_id DESC
                           LIMIT 1
                      ) em ON TRUE
                      LEFT JOIN specialist.collection_type_30d cm ON cm.specialist_id = em.specialist_id
                     ORDER BY m.name, m.employee_code
                    """,
                    (like, like, like, config.LEARNER_SEARCH_LIMIT),
                )
                rows = cur.fetchall()
            last_synced = _last_synced_at(conn)
    results = [
        LearnerSearchResult(
            employee_code=r[0],
            name=r[1],
            dept=r[2] or "",
            designation=r[3] or "",
            completion_pct=float(r[4] or 0),
            courses_assigned=int(r[5] or 0),
            hub_name=r[6],
            city=r[7],
            reporting_manager=r[8],
            specialist_status=r[9],
            collection_type=r[10],
        )
        for r in rows
    ]
    REQ_COUNTER.labels(endpoint="learners", status="200").inc()
    result = LearnerSearchResponse(query=q, results=results, last_synced_at=last_synced)
    _cache_store(cache_key, result, TTL_SEARCH)
    return result


# =========================================================================== #
# 1.6  GET /learner/{employee_code} — Profile hub                              #
# =========================================================================== #


# pii-mask: not-applicable — internal employee profile, no customer PII
@router.get(
    "/learner/{employee_code}",
    summary="Learner profile hub (lld §1.6; consumed by FieldSpecialist 360 — PW3)",
    response_model=LearnerProfileResponse,
)
def learner_profile(
    employee_code: str,
    ctx: AccessContext = Depends(get_ctx),
) -> LearnerProfileResponse:
    cache_key = _response_cache_key("learner_profile", employee_code=employee_code)
    cached = _cache_lookup("learner_profile", cache_key, LearnerProfileResponse)
    if cached is not None:
        REQ_COUNTER.labels(endpoint="learner_profile", status="200").inc()
        return cached
    try:
        with REQ_LATENCY.labels(endpoint="learner_profile").time():
            profile = get_learner_profile(employee_code)
    except LearnerNotFoundError as exc:
        REQ_COUNTER.labels(endpoint="learner_profile", status="404").inc()
        raise HTTPException(status_code=404, detail=f"learner {employee_code} not found") from exc
    except ValueError as exc:
        REQ_COUNTER.labels(endpoint="learner_profile", status="400").inc()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    REQ_COUNTER.labels(endpoint="learner_profile", status="200").inc()
    _cache_store(cache_key, profile, TTL_ANALYTICS)
    return profile


# =========================================================================== #
# 1.7  GET /me — Login user's own profile                                      #
# =========================================================================== #


def _queue_profile_link_notification(conn, email: str) -> bool:
    """Idempotently enqueue one unmatched login email for async L&D alerting."""

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO TrainingAcademy.profile_link_notification AS existing (email)
            VALUES (%s)
            ON CONFLICT (email_normalized) DO UPDATE SET
                request_count = existing.request_count + 1,
                last_seen_at = NOW(),
                updated_at = NOW()
            RETURNING status, next_attempt_at
            """,
            (email.strip(),),
        )
        queued = cur.fetchone()
        if queued is None:
            return False
        status, next_attempt_at = queued
        return status in {"pending", "delivering", "sent"} or (status == "failed" and next_attempt_at is not None)


# pii-mask: not-applicable — authenticated staff profile; PRD keeps contacts visible
@router.get(
    "/me",
    summary="Caller's own profile (lld §1.7; X-Auth-Email → registry email)",
    response_model=MeResponse,
)
def me(ctx: AccessContext = Depends(get_ctx)) -> MeResponse:
    if not ctx.email or ctx.email == "academy-api-internal":
        REQ_COUNTER.labels(endpoint="me", status="401").inc()
        raise HTTPException(status_code=401, detail="X-Auth-Email required for /me")
    link_notification_queued: Optional[bool] = None
    with REQ_LATENCY.labels(endpoint="me").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Exact, case-insensitive match (ruling: never guess).
                cur.execute(
                    """
                    SELECT ur.employee_code
                      FROM training.user_registry ur
                     WHERE LOWER(ur.email) = LOWER(%s)
                     LIMIT 1
                    """,
                    (ctx.email,),
                )
                row = cur.fetchone()
                last_synced = _last_synced_at(conn)
            if row is None:
                try:
                    link_notification_queued = _queue_profile_link_notification(
                        conn,
                        ctx.email,
                    )
                    if link_notification_queued:
                        conn.commit()
                    else:
                        conn.rollback()
                except Exception as exc:
                    # Keep /me available and make the queue failure explicit in
                    # the response. Never log the unmatched employee email.
                    conn.rollback()
                    link_notification_queued = False
                    logger.error(
                        "TrainingAcademy.profile_link_notification_enqueue_failed",
                        extra={"exc_class": type(exc).__name__},
                    )
    if row is None:
        # Slack delivery is asynchronous; repeated GETs only update request_count.
        REQ_COUNTER.labels(endpoint="me", status="200").inc()
        return MeResponse(
            profile_linked=False,
            profile=None,
            nudges=None,
            link_notification_queued=link_notification_queued,
            last_synced_at=last_synced,
        )
    try:
        own = learner_profile(row[0], ctx)  # reuse authenticated profile builder
    except HTTPException as exc:
        # learner_profile raised 404 (or other HTTP error) — propagate + count the error status
        REQ_COUNTER.labels(endpoint="me", status=str(exc.status_code)).inc()
        raise
    REQ_COUNTER.labels(endpoint="me", status="200").inc()
    return MeResponse(
        profile_linked=True,
        profile=own,
        nudges=None,
        link_notification_queued=None,
        last_synced_at=last_synced,
    )


# =========================================================================== #
# 1.8  GET /my-team — Manager cockpit                                          #
# =========================================================================== #


# pii-mask: not-applicable — internal employee team fields, no customer PII
@router.get(
    "/my-team",
    summary="Manager's direct-reports cockpit (lld §1.8; PW4 reporting_manager_id)",
    response_model=MyTeamResponse,
)
def my_team(
    ctx: AccessContext = Depends(get_ctx),
    manager: Optional[str] = Query(None, description="Manager email (admin-only; defaults to current user)"),
) -> MyTeamResponse:
    if not ctx.email or ctx.email == "academy-api-internal":
        REQ_COUNTER.labels(endpoint="my-team", status="401").inc()
        raise HTTPException(status_code=401, detail="X-Auth-Email required for /my-team")

    # RBAC enforcement: non-admin cannot request another manager's team.
    if manager is not None and ctx.tier != config.TIER_RBAC_ADMIN:
        REQ_COUNTER.labels(endpoint="my-team", status="403").inc()
        raise HTTPException(status_code=403, detail="Only admins can view other managers' teams")

    # Default to current user's email; admin can override via ?manager=
    target_manager_email = manager if manager is not None else ctx.email

    cache_key = _response_cache_key("my-team", email=target_manager_email)
    cached = _cache_lookup("my-team", cache_key, MyTeamResponse)
    if cached is not None:
        REQ_COUNTER.labels(endpoint="my-team", status="200").inc()
        return cached
    with REQ_LATENCY.labels(endpoint="my-team").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    WITH identity_one AS (
                        SELECT DISTINCT ON (i.emp_id)
                               i.emp_id,
                               i.specialist_id,
                               i.doj,
                               COALESCE(
                                   '/v1/TrainingAcademy/learner-photo/file/' || lp.storage_key,
                                   i.photo_url
                               ) AS photo_url
                          FROM specialist_360.identity i
                          LEFT JOIN TrainingAcademy.learner_photo lp
                                 ON lp.employee_code = i.emp_id
                         WHERE i.is_deleted = FALSE
                           AND i.leaver_date IS NULL
                         ORDER BY i.emp_id, i.doj DESC NULLS LAST
                    ), direct_reports AS (
                        -- Direct only: no recursive manager walk (F34 auth boundary).
                        SELECT DISTINCT ON (ur.employee_code)
                               ur.employee_code, ur.mple_user_id, ur.name,
                               COALESCE(ur.designation, '') AS designation,
                               COALESCE(ur.department_canonical, '') AS department,
                               io.photo_url, io.specialist_id, io.doj
                          FROM training.user_registry ur
                          -- spec 206: identity_one LEFT-JOINed for doj/photo enrichment;
                          -- spine = ur.is_active (all active MPLE users, not just FieldSpecialist).
                          LEFT JOIN identity_one io ON io.emp_id = ur.employee_code
                         WHERE LOWER(ur.reporting_manager_id) = LOWER(%(manager_email)s)
                           AND ur.is_active = TRUE
                           AND COALESCE(ur.email, '') NOT ILIKE '%%@mple.ai'
                           AND NOT EXISTS (
                               SELECT 1 FROM TrainingAcademy.learner_exclusion_list lex
                                WHERE lex.employee_code = ur.employee_code
                         )
                         ORDER BY ur.employee_code
                    ), assignment_waves AS MATERIALIZED (
                        SELECT DISTINCT source_event.employee_code,
                               source_event.mple_user_id,
                               source_event.training_name,
                               source_event.assigned_at,
                               dr.doj
                          FROM training.mple_module_event source_event
                          JOIN direct_reports dr
                            ON dr.employee_code = source_event.employee_code
                           AND dr.mple_user_id = source_event.mple_user_id
                         WHERE source_event.is_current_curriculum = TRUE
                    ), scoped_curriculum AS MATERIALIZED (
                        -- current_curriculum_module_v scoped to just the trainings in this
                        -- manager's assignment_waves, materialized so it is computed ONCE.
                        -- The view's inner version_rows scans all 37k events; joined raw it
                        -- was re-executed once per wave (loops=4778) → the dominant cost
                        -- after the attribution + module-event CTEs were scoped. Restricting
                        -- to the ~80 distinct trainings + MATERIALIZED collapses it to one pass.
                        SELECT ccm.*
                          FROM training.current_curriculum_module_v ccm
                         WHERE ccm.training_name IN (
                             SELECT DISTINCT training_name FROM assignment_waves
                         )
                    ), scoped_attribution AS MATERIALIZED (
                        -- Inlines training.assignment_department_attribution_v BUT sourced
                        -- from assignment_waves (already scoped to this manager's reports)
                        -- instead of the view's org-wide DISTINCT over all 37k module
                        -- events. The view cannot push the manager filter into its inner
                        -- scan, so joining to it computed attribution for the WHOLE org on
                        -- every /my-team call → 120s → 25s statement_timeout → 503 for any
                        -- populated team. Same LATERAL history logic, same columns; only the
                        -- input row-set is narrowed. Keep byte-for-byte in sync with the view.
                        SELECT waves.mple_user_id,
                               registry.employee_code,
                               waves.training_name,
                               waves.assigned_at,
                               CASE
                                   WHEN next_department.history_id IS NOT NULL
                                       THEN COALESCE(training.canonical_department(next_department.old_value), 'Unknown')
                                   ELSE COALESCE(NULLIF(btrim(registry.department_canonical), ''),
                                                 training.canonical_department(registry.department), 'Unknown')
                               END AS department_at_assignment,
                               next_department.history_id IS NOT NULL AS attribution_exact,
                               CASE
                                   WHEN next_designation.history_id IS NOT NULL
                                       THEN COALESCE(NULLIF(btrim(next_designation.old_value), ''), 'Unknown')
                                   ELSE COALESCE(NULLIF(btrim(registry.designation), ''), 'Unknown')
                               END AS designation_at_assignment,
                               next_designation.history_id IS NOT NULL AS designation_attribution_exact,
                               NULLIF(btrim(registry.reporting_manager_id), '') AS manager_at_assignment,
                               FALSE AS manager_attribution_exact,
                               COALESCE(NULLIF(btrim(registry.head_qtr), ''), NULLIF(btrim(registry.zone), ''), NULLIF(btrim(registry.region), '')) AS location_at_assignment,
                               FALSE AS location_attribution_exact
                          FROM assignment_waves waves
                          JOIN training.user_registry registry
                                ON registry.mple_user_id = waves.mple_user_id
                          LEFT JOIN LATERAL (
                              SELECT history.history_id, history.old_value
                                FROM training.user_registry_history history
                               WHERE history.employee_code = registry.employee_code
                                 AND history.field_changed = 'department'
                                 AND registry.created_at <= waves.assigned_at
                                 AND history.changed_at > waves.assigned_at
                                 AND NULLIF(btrim(history.old_value), '') IS NOT NULL
                                 AND NULLIF(btrim(history.new_value), '') IS NOT NULL
                                 AND btrim(history.old_value) <> btrim(history.new_value)
                               ORDER BY history.changed_at, history.history_id
                               LIMIT 1
                          ) next_department ON TRUE
                          LEFT JOIN LATERAL (
                              SELECT history.history_id, history.old_value
                                FROM training.user_registry_history history
                               WHERE history.employee_code = registry.employee_code
                                 AND history.field_changed = 'designation'
                                 AND registry.created_at <= waves.assigned_at
                                 AND history.changed_at > waves.assigned_at
                                 AND NULLIF(btrim(history.old_value), '') IS NOT NULL
                                 AND NULLIF(btrim(history.new_value), '') IS NOT NULL
                                 AND btrim(history.old_value) <> btrim(history.new_value)
                               ORDER BY history.changed_at, history.history_id
                               LIMIT 1
                          ) next_designation ON TRUE
                    ), scoped_module_events AS MATERIALIZED (
                        -- Inlines training.academy_module_event_v BUT scoped to this
                        -- manager's reports (via direct_reports) instead of the view's
                        -- org-wide scan of all 37k mple_module_event rows. The full query
                        -- put the view on the inner side of a nested loop and re-scanned
                        -- all 37k rows once per attributed_event (loops=3535 → 132M row
                        -- reads → 98s). Scoping the base scan to the manager's employees
                        -- makes it a single ~5k-row scan. Same canonical_module_identity
                        -- logic as the view; keep in sync if the view changes.
                        SELECT event.mple_user_id,
                               event.training_name,
                               event.assigned_at,
                               event.completed,
                               event.score,
                               event.raw_payload,
                               event.is_current_curriculum,
                               COALESCE(
                                   CASE WHEN event.module_position IS NULL
                                        THEN names.canonical_module_identity
                                        ELSE NULL::text END,
                                   event.module_identity
                               ) AS canonical_module_identity
                          FROM training.mple_module_event event
                          JOIN direct_reports dr
                            ON dr.employee_code = event.employee_code
                           AND dr.mple_user_id = event.mple_user_id
                          LEFT JOIN (
                              SELECT training_name, module_name,
                                     MIN(module_identity) AS canonical_module_identity
                                FROM scoped_curriculum
                               GROUP BY training_name, module_name
                              HAVING COUNT(*) = 1
                          ) names
                            ON names.training_name = event.training_name
                           AND names.module_name = event.module_name
                    ), attributed_events AS (
                        SELECT aw.employee_code, aw.mple_user_id,
                               aw.training_name, aw.assigned_at,
                               curriculum.module_identity,
                               curriculum.module_type,
                               COALESCE(mme.completed, FALSE) AS completed,
                               mme.score,
                               COALESCE(mme.raw_payload, '{{}}'::jsonb) AS raw_payload,
                               aa.department_at_assignment AS department,
                               aa.designation_at_assignment AS designation,
                               aa.location_at_assignment AS location,
                               aa.manager_at_assignment AS reporting_manager_id,
                               aa.attribution_exact AS department_attribution_exact,
                               aa.designation_attribution_exact,
                               aa.location_attribution_exact,
                               aa.manager_attribution_exact,
                               aw.doj
                          FROM assignment_waves aw
                          JOIN scoped_attribution aa
                            ON aa.mple_user_id = aw.mple_user_id
                           AND aa.training_name = aw.training_name
                           AND aa.assigned_at = aw.assigned_at
                          JOIN scoped_curriculum curriculum
                            ON curriculum.training_name = aw.training_name
                          LEFT JOIN scoped_module_events mme
                            ON mme.mple_user_id = aw.mple_user_id
                           AND mme.training_name = aw.training_name
                           AND mme.assigned_at = aw.assigned_at
                           AND mme.is_current_curriculum = TRUE
                           AND mme.canonical_module_identity = curriculum.module_identity
                    ), waves AS (
                        SELECT ae.employee_code, ae.training_name, ae.assigned_at,
                               ae.department, ae.designation, ae.location,
                               ae.reporting_manager_id,
                               ae.department_attribution_exact,
                               ae.designation_attribution_exact,
                               ae.location_attribution_exact,
                               ae.manager_attribution_exact,
                               ae.doj,
                               COUNT(DISTINCT ae.module_identity) AS total_modules,
                               COUNT(DISTINCT ae.module_identity) FILTER (WHERE ae.completed) AS modules_completed,
                               COUNT(DISTINCT ae.module_identity) FILTER (
                                   WHERE ae.module_type NOT IN ('assessment','evaluation')
                               ) AS content_total,
                               COUNT(DISTINCT ae.module_identity) FILTER (
                                   WHERE ae.module_type NOT IN ('assessment','evaluation')
                                     AND ae.completed
                               ) AS content_completed,
                               COUNT(DISTINCT ae.module_identity) FILTER (WHERE ae.module_type IN ('assessment','evaluation')) AS total_assessments,
                               COUNT(DISTINCT ae.module_identity) FILTER (
                                   WHERE ae.module_type IN ('assessment','evaluation') AND ae.completed
                               ) AS assessments_completed,
                               -- certified_count / distinction_count removed here:
                               -- these were the RETIRED 5-tier thresholds that
                               -- migration 177 collapsed into the 4-tier ladder.
                               -- Nothing read either alias at this level, but the
                               -- SQL still referenced the certified_min placeholder /
                               -- the distinction_min placeholder while the params dict below
                               -- passes only manager_email — so every call raised
                               -- "query parameter missing" and returned 500,
                               -- taking the whole My team screen down.
                               -- The live ladder derives expert_certified from
                               -- ladder_level in the rollup below, which carries
                               -- its own threshold. Same fix as /summary.
                               ROUND(
                                   100.0 * COUNT(DISTINCT ae.module_identity) FILTER (
                                       WHERE ae.module_type NOT IN ('assessment','evaluation')
                                         AND ae.completed
                                   )
                                   / NULLIF(COUNT(DISTINCT ae.module_identity) FILTER (
                                       WHERE ae.module_type NOT IN ('assessment','evaluation')
                                   ), 0),
                                   2
                               ) AS completion_pct,
                               SUM(COALESCE(
                                   ae.score,
                                   NULLIF(ae.raw_payload ->> 'score', '')::numeric
                               )) FILTER (
                                   WHERE ae.module_type IN ('assessment','evaluation')
                               ) AS score_sum,
                               COUNT(COALESCE(
                                   ae.score,
                                   NULLIF(ae.raw_payload ->> 'score', '')::numeric
                               )) FILTER (
                                   WHERE ae.module_type IN ('assessment','evaluation')
                               ) AS score_count,
                               MAX(cc.completion_window_days) AS completion_window_days,
                               MAX(cc.onboarding_window_days) AS onboarding_window_days,
                               -- LADDER_CASE_SQL reads `activity` and
                               -- `expert_certified_count`; without them the CASE
                               -- raises UndefinedColumn and this endpoint 500s.
                               -- The bug was masked for as long as the retired
                               -- certified_min placeholder failed first. Same
                               -- shape as the /summary rollup, which hit and
                               -- fixed this already.
                               CASE WHEN BOOL_OR(
                                   ae.completed
                                   OR COALESCE(ae.score, NULLIF(ae.raw_payload ->> 'score', '')::numeric) IS NOT NULL
                                   OR COALESCE(NULLIF(ae.raw_payload ->> 'attempts', '')::numeric::int, 0) > 0
                               ) THEN 1 ELSE 0 END AS activity,
                               COUNT(DISTINCT ae.module_identity) FILTER (
                                   WHERE ae.module_type IN ('assessment', 'evaluation')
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
                               BOOL_OR(
                                   {_MANDATORY_DIRECT_REPORT_SQL}
                               ) AS is_mandatory
                          FROM attributed_events ae
                          LEFT JOIN TrainingAcademy.course_config cc ON cc.course_name = ae.training_name
                          LEFT JOIN TrainingAcademy.training_matrix tm
                                 ON tm.course_name = ae.training_name
                                AND tm.designation_code = ae.designation
                         GROUP BY ae.employee_code, ae.training_name, ae.assigned_at,
                                  ae.department, ae.designation, ae.location,
                                  ae.reporting_manager_id,
                                  ae.department_attribution_exact,
                                  ae.designation_attribution_exact,
                                  ae.location_attribution_exact,
                                  ae.manager_attribution_exact,
                                  ae.doj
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
                               END AS due_at
                          FROM waves
                    ), current_levels AS (
                        SELECT DISTINCT ON (employee_code, training_name)
                               *
                          FROM wave_levels
                         ORDER BY employee_code, training_name, assigned_at DESC
                    ), learner_rollup AS (
                        SELECT employee_code,
                               ROUND(AVG(completion_pct), 2) AS completion_pct,
                               COUNT(*) AS courses_assigned,
                               COUNT(*) FILTER (
                                   WHERE ladder_level IN (
                                       'completed', 'expert_certified'
                                   )
                               ) AS courses_completed,
                               COUNT(*) FILTER (
                                   WHERE ladder_level NOT IN (
                                       'completed', 'expert_certified'
                                     )
                                     AND is_mandatory
                                     AND due_at IS NOT NULL
                                     AND due_at < (NOW() AT TIME ZONE 'Asia/Kolkata')::date
                               ) AS courses_overdue,
                               MAX(GREATEST(0, (NOW() AT TIME ZONE 'Asia/Kolkata')::date - due_at))
                               FILTER (WHERE ladder_level NOT IN ('completed','expert_certified') AND due_at IS NOT NULL)
                               AS max_days_overdue,
                               ROUND(SUM(score_sum) / NULLIF(SUM(score_count), 0), 2) AS avg_score,
                               COUNT(*) FILTER (WHERE ladder_level = 'expert_certified') AS certified_count,
                               COUNT(*) FILTER (WHERE ladder_level = 'completed') AS completed_count,
                               COUNT(*) FILTER (WHERE ladder_level = 'incomplete') AS incomplete_count,
                               COUNT(*) FILTER (WHERE ladder_level = 'not_started') AS not_started_count,
                               COUNT(*) AS attribution_total_count,
                               COUNT(*) FILTER (WHERE department_attribution_exact) AS department_exact_count,
                               COUNT(*) FILTER (WHERE designation_attribution_exact) AS designation_exact_count,
                               COUNT(*) FILTER (WHERE location_attribution_exact) AS location_exact_count,
                               COUNT(*) FILTER (WHERE manager_attribution_exact) AS manager_exact_count
                          FROM current_levels
                         GROUP BY employee_code
                    ), nudge_rollup AS (
                        SELECT dr.employee_code, MAX(nsl.sent_at) AS last_nudge_sent_at
                          FROM direct_reports dr
                          LEFT JOIN TrainingAcademy.nudge_send_log nsl
                            ON nsl.specialist_id = dr.specialist_id
                         GROUP BY dr.employee_code
                    )
                    SELECT dr.employee_code, dr.name, dr.designation, dr.photo_url,
                           COALESCE(lr.completion_pct, 0),
                           COALESCE(lr.courses_assigned, 0),
                           COALESCE(lr.courses_completed, 0),
                           COALESCE(lr.courses_overdue, 0),
                           lr.max_days_overdue,
                           lr.avg_score,
                           -- 4-tier order matches Level enum / models.py ladder_counts
                           ARRAY[
                               COALESCE(lr.certified_count, 0),
                               COALESCE(lr.completed_count, 0),
                               COALESCE(lr.incomplete_count, 0),
                               COALESCE(lr.not_started_count, 0)
                           ] AS ladder_counts,
                           nr.last_nudge_sent_at,
                           COALESCE(lr.attribution_total_count, 0),
                           COALESCE(lr.department_exact_count, 0),
                           COALESCE(lr.designation_exact_count, 0),
                           COALESCE(lr.location_exact_count, 0),
                           COALESCE(lr.manager_exact_count, 0)
                      FROM direct_reports dr
                      LEFT JOIN learner_rollup lr ON lr.employee_code = dr.employee_code
                      LEFT JOIN nudge_rollup nr ON nr.employee_code = dr.employee_code
                     ORDER BY COALESCE(lr.completion_pct, 0) ASC, dr.name ASC
                    """,
                    {
                        "manager_email": target_manager_email,
                    },
                )
                rows = cur.fetchall()
                cur.execute(
                    "SELECT name FROM training.user_registry WHERE LOWER(email) = LOWER(%s)", (target_manager_email,)
                )
                mgr_row = cur.fetchone()
                last_synced = _last_synced_at(conn)
    if not isinstance(rows, list):
        rows = list(rows) if hasattr(rows, "__iter__") else []
    reports = [
        DirectReportSummary(
            employee_code=row[0],
            name=row[1],
            designation=row[2] or "",
            photo_url=row[3],
            completion_pct=float(row[4] or 0),
            courses_assigned=int(row[5] or 0),
            courses_completed=int(row[6] or 0),
            courses_overdue=int(row[7] or 0),
            max_days_overdue=int(row[8]) if row[8] is not None else None,
            last_nudge_sent_at=row[11],
            avg_assessment_score=float(row[9]) if row[9] is not None else None,
            # Rungs travel KEYED, never positional. The SQL still emits the four
            # counts in a fixed order, but that order dies here rather than on
            # the wire — the client was reading this array against the retired
            # 5-tier order, so index 1 meant "completed" to the server and
            # "Distinction" to the UI.
            ladder_counts=_ladder_counts_record(row[10]),
        )
        for row in rows
    ]
    assignment_attribution = _assignment_attribution_coverage(
        assignment_waves=sum(int(row[12] or 0) for row in rows),
        department_exact=sum(int(row[13] or 0) for row in rows),
        designation_exact=sum(int(row[14] or 0) for row in rows),
        location_exact=sum(int(row[15] or 0) for row in rows),
        manager_exact=sum(int(row[16] or 0) for row in rows),
    )
    team_completion_pct = round(sum(report.completion_pct for report in reports) / len(reports), 2) if reports else 0.0
    # team_compliance_pct is a single secondary KPI computed by get_compliance_metrics,
    # whose _COMPLIANCE_SQL runs an org-wide active_learners × attribution-view pass
    # (scoped only AFTER the join, by design — see matrix_service latest_assignments).
    # For a large team that pass can exceed statement_timeout; when it does, degrade this
    # ONE KPI to None ("Not available" in the UI, which the model already supports) rather
    # than 503-ing the whole roster. The roster query itself is fast (scoped CTEs above).
    try:
        # 5s cap: this KPI is secondary. If the org-wide compliance pass can't finish
        # fast, fail fast and degrade rather than making the whole roster wait 25s.
        team_compliance_pct = get_compliance_metrics(managers=[target_manager_email], timeout_ms=5000).pct_compliant
    except Exception:  # noqa: BLE001 — timeout / query-cancel must not sink the roster
        logger.warning(
            "my-team team_compliance_pct unavailable (compliance query failed/timed out) manager=%s",
            target_manager_email,
        )
        team_compliance_pct = None
    REQ_COUNTER.labels(endpoint="my-team", status="200").inc()
    result = MyTeamResponse(
        manager_name=(mgr_row[0] if mgr_row else ctx.email),
        direct_reports_count=len(reports),
        team_completion_pct=team_completion_pct,
        team_compliance_pct=team_compliance_pct,
        assignment_attribution=assignment_attribution,
        reports=reports,
        last_synced_at=last_synced,
    )
    _cache_store(cache_key, result, TTL_ANALYTICS)
    return result


# =========================================================================== #
# 1.8b GET /all-teams — Team switcher list (RBAC-aware)                        #
# =========================================================================== #


# pii-mask: not-applicable — public manager names + cities only
@router.get(
    "/all-teams",
    summary="List all teams for team-switcher (admin sees all; regular mgr sees own)",
    response_model=AllTeamsListResponse,
)
def all_teams(ctx: AccessContext = Depends(get_ctx)) -> AllTeamsListResponse:
    """List all (manager, city) teams.

    RBAC enforcement: if ctx.tier == 'rbac_admin', return all managers with
    their city + direct_reports_count. Otherwise, return only the current
    user's team (as a single-item list).

    No caching — this endpoint is called on MyTeam mount and filters change
    infrequently (manager churn, not per-request dynamic).
    """
    if not ctx.email or ctx.email == "academy-api-internal":
        REQ_COUNTER.labels(endpoint="all-teams", status="401").inc()
        raise HTTPException(status_code=401, detail="X-Auth-Email required for /all-teams")

    is_admin = ctx.tier == config.TIER_RBAC_ADMIN
    REQ_COUNTER.labels(endpoint="all-teams", status="200").inc()

    with pg_conn() as conn:
        with conn.cursor() as cur:
            if is_admin:
                # Admin sees ALL (manager_email, manager_name, city, direct_reports_count)
                # — grouped and ordered by city, manager_name for consistent UI ordering.
                cur.execute(
                    f"""
                    WITH distinct_managers AS (
                        -- One row per manager, keyed by their email (== a report's reporting_manager_id).
                        SELECT DISTINCT LOWER(ur.reporting_manager_id) AS manager_email,
                               MAX(ur.reporting_manager_id) AS manager_email_orig
                          FROM training.user_registry ur
                         WHERE ur.reporting_manager_id IS NOT NULL
                           AND ur.reporting_manager_id != ''
                         GROUP BY LOWER(ur.reporting_manager_id)
                    ), manager_cities AS (
                        -- Resolve the manager's OWN name + city from the manager's own
                        -- registry row (email = reporting_manager_id). MAX(ur.name) over
                        -- the REPORTS' rows returned a report's name, not the manager's.
                        SELECT dm.manager_email,
                               dm.manager_email_orig,
                               MAX(ur.name) AS manager_name,
                               MAX({_LOCATION_SQL}) AS city
                          FROM distinct_managers dm
                          LEFT JOIN training.user_registry ur
                                 ON LOWER(ur.email) = dm.manager_email
                         GROUP BY dm.manager_email, dm.manager_email_orig
                    ), direct_report_counts AS (
                        SELECT LOWER(ur.reporting_manager_id) AS manager_email,
                               COUNT(DISTINCT ur.employee_code) AS direct_reports_count
                          FROM training.user_registry ur
                          LEFT JOIN TrainingAcademy.learner_exclusion_list lex
                                 ON lex.employee_code = ur.employee_code
                         WHERE ur.reporting_manager_id IS NOT NULL
                           AND ur.reporting_manager_id != ''
                           AND lex.employee_code IS NULL
                           -- spec 206: spine = all active MPLE users, not just FieldSpecialist
                           AND ur.is_active = TRUE
                         GROUP BY LOWER(ur.reporting_manager_id)
                    )
                    SELECT mc.manager_email_orig,
                           mc.manager_name,
                           mc.city,
                           COALESCE(drc.direct_reports_count, 0)
                      FROM manager_cities mc
                      LEFT JOIN direct_report_counts drc
                             ON drc.manager_email = mc.manager_email
                     ORDER BY mc.city, mc.manager_name
                    """
                )
            else:
                # Non-admin sees only their own team — single row with their city + count.
                cur.execute(
                    f"""
                    SELECT ur.email,
                           ur.name,
                           {_LOCATION_SQL} AS city,
                           COUNT(DISTINCT dr.employee_code)
                      FROM training.user_registry ur
                      LEFT JOIN training.user_registry dr
                             ON LOWER(dr.reporting_manager_id) = LOWER(ur.email)
                             AND dr.reporting_manager_id IS NOT NULL
                             AND dr.reporting_manager_id != ''
                             AND NOT EXISTS (
                                 SELECT 1 FROM TrainingAcademy.learner_exclusion_list lex
                                  WHERE lex.employee_code = dr.employee_code
                             )
                             -- spec 206: spine = all active MPLE users, not just FieldSpecialist
                             AND EXISTS (
                                 SELECT 1
                                   FROM training.user_registry ur206
                                  WHERE ur206.employee_code = dr.employee_code
                                    AND ur206.is_active = TRUE
                             )
                     WHERE LOWER(ur.email) = LOWER(%(manager_email)s)
                     GROUP BY ur.email, ur.name, {_LOCATION_SQL}
                    """,
                    {"manager_email": ctx.email},
                )

            rows = cur.fetchall()

    teams = []
    for row in rows if rows else []:
        if row and row[0]:  # manager_email not NULL
            teams.append(
                TeamListItem(
                    manager_email=row[0],
                    manager_name=row[1] or row[0],
                    city=row[2] or "Unknown",
                    direct_reports_count=int(row[3] or 0),
                )
            )

    return AllTeamsListResponse(
        teams=teams,
        current_manager_email=ctx.email,
    )


# =========================================================================== #
# 1.9  GET /capability — Shortlist                                             #
# =========================================================================== #


# pii-mask: not-applicable — empty aggregate shortlist shell contains no PII
@router.get(
    "/capability",
    summary="Capability shortlist (lld §1.9)",
    response_model=CapabilityShortlistResponse,
    dependencies=[Depends(get_ctx), Depends(require_tier(config.TIER_VOC_AGENT))],
)
def capability(
    course: str = Query(description="training_name (required)"),
    level: str = Query(description="ladder level"),
    dept: Optional[str] = Query(None),
    location: Optional[str] = Query(None),
    include_expired: bool = Query(False),
    ctx: AccessContext = Depends(get_ctx),
) -> CapabilityShortlistResponse:
    if level not in _LADDER_LEVEL_NAMES:
        REQ_COUNTER.labels(endpoint="capability", status="400").inc()
        raise HTTPException(status_code=400, detail=f"unknown level={level!r}")
    filters = {"dept": dept, "location": location, "include_expired": include_expired}
    cache_key = _response_cache_key(
        "capability",
        course=course,
        level=level,
        dept=dept,
        location=location,
        include_expired=include_expired,
    )
    cached = _cache_lookup("capability", cache_key, CapabilityShortlistResponse)
    if cached is not None:
        REQ_COUNTER.labels(endpoint="capability", status="200").inc()
        return cached
    with REQ_LATENCY.labels(endpoint="capability").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT EXISTS (SELECT 1 FROM TrainingAcademy.course_config WHERE course_name = %s)",
                    (course,),
                )
                configured = cur.fetchone()
                if not configured or not configured[0]:
                    REQ_COUNTER.labels(endpoint="capability", status="409").inc()
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "Capability validity is unavailable because this course has no "
                            "validity configuration. Ask L&D to configure the course."
                        ),
                    )
                cur.execute(_SNAPSHOT_READY_SQL)
                snapshot_ready = cur.fetchone()
                if not snapshot_ready or not snapshot_ready[0]:
                    REQ_COUNTER.labels(endpoint="capability", status="503").inc()
                    raise HTTPException(status_code=503, detail=_SNAPSHOT_NOT_BUILT_DETAIL)
                # mig 166: the wave × curriculum reconciliation is precomputed
                # per successful full module sync into
                # TrainingAcademy.learner_course_snapshot; the course filter is now a
                # plain indexed predicate on one row per (learner, course,
                # current wave). Only validity (config-retroactive) and the
                # manager display-name lookup stay live — both tiny joins.
                cur.execute(
                    """
                    WITH ranked AS (
                        SELECT s.employee_code, s.learner_name,
                               s.department, s.designation, s.location,
                               s.manager_email_at_assignment AS reporting_manager_id,
                               s.ladder_level, s.completed_at, s.avg_assessment_score,
                               s.department_attribution_exact,
                               s.designation_attribution_exact,
                               s.location_attribution_exact,
                               s.manager_attribution_exact,
                               CASE s.ladder_level
                                 WHEN 'expert_certified' THEN 3
                                 WHEN 'completed' THEN 2
                                 WHEN 'incomplete' THEN 1
                                 ELSE 0
                               END AS level_rank
                          FROM TrainingAcademy.learner_course_snapshot s
                         WHERE s.training_name = %(course)s
                           AND (%(dept)s::text IS NULL OR s.department = %(dept)s)
                           AND (%(location)s::text IS NULL OR s.location = %(location)s)
                    ), candidates AS (
                        SELECT r.*, cc.validity_months,
                               CASE
                                 WHEN r.level_rank >= 2
                                  AND r.completed_at IS NOT NULL
                                  AND cc.validity_months IS NOT NULL
                                 THEN (r.completed_at + make_interval(months => cc.validity_months))::date
                               END AS expires_at
                          FROM ranked r
                          LEFT JOIN TrainingAcademy.course_config cc ON cc.course_name = %(course)s
                         WHERE r.level_rank >= %(minimum_rank)s
                    ), eligible AS (
                        SELECT *
                          FROM candidates
                         WHERE %(include_expired)s
                            OR level_rank < 2
                            OR expires_at IS NULL
                            OR expires_at >= CURRENT_DATE
                    ), manager_names AS (
                        -- Single pass replaces the old per-row LATERAL email
                        -- lookup (same shape as manager_service.get_manager_pivot).
                        SELECT LOWER(TRIM(email)) AS manager_email,
                               MIN(NULLIF(name, '')) AS manager_name
                          FROM training.user_registry
                         WHERE NULLIF(TRIM(email), '') IS NOT NULL
                         GROUP BY LOWER(TRIM(email))
                    )
                    SELECT c.employee_code, c.learner_name,
                           COALESCE(c.department, ''), COALESCE(c.designation, ''),
                           c.ladder_level,
                           CASE WHEN c.level_rank < 2 THEN 'Not attained'
                                WHEN c.expires_at IS NULL THEN 'Valid'
                                WHEN c.expires_at < CURRENT_DATE THEN 'Expired'
                                WHEN c.expires_at <= CURRENT_DATE + %(expiring_days)s THEN 'Expiring Soon'
                                ELSE 'Valid' END AS validity_state,
                           CASE WHEN c.level_rank >= 2 THEN c.completed_at END,
                           c.expires_at,
                           c.location,
                           COALESCE(mn.manager_name, c.reporting_manager_id),
                           c.avg_assessment_score,
                           c.department_attribution_exact,
                           c.designation_attribution_exact,
                           c.location_attribution_exact,
                           c.manager_attribution_exact
                      FROM eligible c
                      LEFT JOIN manager_names mn
                        ON mn.manager_email = LOWER(TRIM(c.reporting_manager_id))
                     ORDER BY c.level_rank DESC, c.learner_name
                    """,
                    {
                        "course": course,
                        "minimum_rank": _LADDER_RANK[level],
                        "expiring_days": config.EXPIRING_WINDOW_DAYS,
                        "dept": dept,
                        "location": location,
                        "include_expired": include_expired,
                    },
                )
                rows = cur.fetchall()
            last_synced = _last_synced_at(conn)
    results = [
        CapabilityLearner(
            employee_code=r[0],
            name=r[1],
            dept=r[2],
            designation=r[3],
            ladder_level=r[4],
            validity_state=r[5],
            completed_at=r[6],
            validity_expires_at=r[7],
            location=r[8],
            reporting_manager=r[9],
            avg_assessment_score=float(r[10]) if r[10] is not None else None,
        )
        for r in rows
    ]
    assignment_attribution = _assignment_attribution_coverage(
        assignment_waves=len(rows),
        department_exact=sum(bool(row[11]) for row in rows),
        designation_exact=sum(bool(row[12]) for row in rows),
        location_exact=sum(bool(row[13]) for row in rows),
        manager_exact=sum(bool(row[14]) for row in rows),
    )
    REQ_COUNTER.labels(endpoint="capability", status="200").inc()
    result = CapabilityShortlistResponse(
        course=course,
        level=level,
        filters_applied=filters,
        results=results,
        count=len(results),
        assignment_attribution=assignment_attribution,
        last_synced_at=last_synced,
    )
    _cache_store(cache_key, result, TTL_ANALYTICS)
    return result


# =========================================================================== #
# 1.10  GET /followups — Overdue list + rollups                                #
# =========================================================================== #


# pii-mask: not-applicable — empty aggregate follow-up shell contains no PII
@router.get(
    "/followups",
    summary="Overdue follow-ups (lld §1.10; overdue = past window AND <Completed)",
    response_model=FollowupsResponse,
    dependencies=[Depends(get_ctx), Depends(require_tier(config.TIER_VOC_AGENT))],
)
def followups(
    course: Optional[str] = Query(None),
    group_by: Optional[str] = Query(None, description="location | manager"),
    ctx: AccessContext = Depends(get_ctx),
) -> FollowupsResponse:
    if group_by is not None and group_by not in _GROUP_BY_VALUES:
        REQ_COUNTER.labels(endpoint="followups", status="400").inc()
        raise HTTPException(status_code=400, detail=f"group_by must be one of {_GROUP_BY_VALUES}")
    cache_key = _response_cache_key("followups", course=course, group_by=group_by)
    cached = _cache_lookup("followups", cache_key, FollowupsResponse)
    if cached is not None:
        REQ_COUNTER.labels(endpoint="followups", status="200").inc()
        return cached
    with REQ_LATENCY.labels(endpoint="followups").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(_SNAPSHOT_READY_SQL)
                snapshot_ready = cur.fetchone()
                if not snapshot_ready or not snapshot_ready[0]:
                    REQ_COUNTER.labels(endpoint="followups", status="503").inc()
                    raise HTTPException(status_code=503, detail=_SNAPSHOT_NOT_BUILT_DETAIL)
                # mig 166: overdue rows come from the precomputed snapshot
                # (one row per learner × course current wave). The course
                # filter is a plain indexed predicate; due_date / is_mandatory
                # / ladder_level were frozen at the last successful full sync.
                cur.execute(
                    """
                    WITH manager_names AS (
                        -- Single pass replaces the old per-row LATERAL email
                        -- lookup (same shape as manager_service.get_manager_pivot).
                        SELECT LOWER(TRIM(email)) AS manager_email,
                               MIN(NULLIF(name, '')) AS manager_name
                          FROM training.user_registry
                         WHERE NULLIF(TRIM(email), '') IS NOT NULL
                         GROUP BY LOWER(TRIM(email))
                    )
                    SELECT s.employee_code, s.learner_name,
                           COALESCE(s.department, ''), COALESCE(s.designation, ''),
                           s.location,
                           COALESCE(mn.manager_name, s.manager_email_at_assignment),
                           s.training_name, s.assigned_at,
                           s.due_date AS due_at,
                           GREATEST(
                               0,
                               (NOW() AT TIME ZONE 'Asia/Kolkata')::date - s.due_date
                           ) AS days_overdue,
                           s.ladder_level,
                           s.department_attribution_exact,
                           s.designation_attribution_exact,
                           s.location_attribution_exact,
                           s.manager_attribution_exact
                      FROM TrainingAcademy.learner_course_snapshot s
                      LEFT JOIN manager_names mn
                        ON mn.manager_email = LOWER(TRIM(s.manager_email_at_assignment))
                     WHERE (%(course)s::text IS NULL OR s.training_name = %(course)s)
                       AND s.is_mandatory
                       AND s.ladder_level IN ('not_started', 'incomplete')
                       AND s.due_date < (NOW() AT TIME ZONE 'Asia/Kolkata')::date
                     ORDER BY days_overdue DESC, s.learner_name, s.training_name
                    """,
                    {"course": course},
                )
                rows = cur.fetchall()
                cur.execute(
                    """
                    WITH active_courses AS (
                        SELECT DISTINCT mme.training_name
                          FROM training.mple_module_event mme
                          JOIN training.user_registry ur
                            ON ur.employee_code = mme.employee_code
                          LEFT JOIN TrainingAcademy.learner_exclusion_list lex
                            ON lex.employee_code = ur.employee_code
                         -- spec 206: spine = all active MPLE users, not just FieldSpecialist
                         WHERE ur.is_active = TRUE
                           AND lex.employee_code IS NULL
                           AND (ur.email IS NULL OR ur.email NOT ILIKE '%%@mple.ai')
                           AND (%(course)s::text IS NULL OR mme.training_name = %(course)s)
                           AND mme.is_current_curriculum = TRUE
                    )
                    SELECT COUNT(*) AS assigned_course_count,
                           COUNT(cc.course_name) AS configured_course_count,
                           COALESCE(
                               ARRAY_AGG(ac.training_name ORDER BY ac.training_name)
                                   FILTER (WHERE cc.course_name IS NULL),
                               ARRAY[]::text[]
                           ) AS unconfigured_courses
                      FROM active_courses ac
                      LEFT JOIN TrainingAcademy.course_config cc
                        ON cc.course_name = ac.training_name
                    """,
                    {"course": course},
                )
                config_row = cur.fetchone() or (0, 0, [])
            last_synced = _last_synced_at(conn)
    individuals = [
        FollowupIndividual(
            employee_code=r[0],
            name=r[1],
            dept=r[2],
            designation=r[3],
            location=r[4],
            reporting_manager=r[5],
            training_name=r[6],
            assigned_at=r[7],
            due_at=r[8],
            days_overdue=int(r[9] or 0),
            ladder_level=r[10],
        )
        for r in rows
    ]
    assignment_attribution = _assignment_attribution_coverage(
        assignment_waves=len(rows),
        department_exact=sum(bool(row[11]) for row in rows),
        designation_exact=sum(bool(row[12]) for row in rows),
        location_exact=sum(bool(row[13]) for row in rows),
        manager_exact=sum(bool(row[14]) for row in rows),
    )
    location_counts: dict[str, int] = {}
    manager_counts: dict[str, int] = {}
    for item in individuals:
        location_key = item.location or "Unassigned"
        manager_key = item.reporting_manager or "Unassigned"
        location_counts[location_key] = location_counts.get(location_key, 0) + 1
        manager_counts[manager_key] = manager_counts.get(manager_key, 0) + 1
    REQ_COUNTER.labels(endpoint="followups", status="200").inc()
    assigned_course_count = int(config_row[0] or 0)
    configured_course_count = int(config_row[1] or 0)
    result = FollowupsResponse(
        course=course,
        group_by=group_by,
        configuration_complete=configured_course_count == assigned_course_count,
        configured_course_count=configured_course_count,
        assigned_course_count=assigned_course_count,
        unconfigured_courses=list(config_row[2] or []),
        individuals=individuals,
        location_rollups=(
            [
                FollowupLocationRollup(location=k, overdue_count=v)
                for k, v in sorted(location_counts.items(), key=lambda x: (-x[1], x[0]))
            ]
            if group_by in (None, "location")
            else None
        ),
        manager_rollups=(
            [
                FollowupManagerRollup(manager_name=k, overdue_count=v)
                for k, v in sorted(manager_counts.items(), key=lambda x: (-x[1], x[0]))
            ]
            if group_by in (None, "manager")
            else None
        ),
        assignment_attribution=assignment_attribution,
        last_synced_at=last_synced,
    )
    _cache_store(cache_key, result, TTL_ANALYTICS)
    return result


# =========================================================================== #
# 1.11  GET /audit-export — ISO competency CSV (rbac_admin only)               #
# =========================================================================== #


# pii-mask: not-applicable — empty audit shell contains no customer data
@router.get(
    "/audit-export",
    summary="Audit-ready competency evidence (lld §1.11)",
    response_model=AuditExportResponse,
    dependencies=[Depends(get_ctx), Depends(require_tier(config.TIER_RBAC_ADMIN))],
)
def audit_export(
    scope: str = Query("mandatory", description="all | mandatory | <dept_code>"),
    ctx: AccessContext = Depends(get_ctx),
) -> AuditExportResponse:
    normalized_scope = scope.strip()
    if not normalized_scope:
        raise HTTPException(status_code=400, detail="scope must be all, mandatory, or a department")
    with REQ_LATENCY.labels(endpoint="audit_export").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    WITH active_users AS (
                        -- spec 206: spine = all active MPLE users, not just FieldSpecialist
                        SELECT DISTINCT ON (ur.employee_code)
                               ur.employee_code, ur.mple_user_id, ur.name
                          FROM training.user_registry ur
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
                               source_event.assigned_at
                          FROM training.mple_module_event source_event
                          JOIN active_users au
                            ON au.employee_code = source_event.employee_code
                           AND au.mple_user_id = source_event.mple_user_id
                         WHERE source_event.is_current_curriculum = TRUE
                    ), attributed_events AS (
                        SELECT aw.employee_code, aw.training_name, aw.assigned_at,
                               curriculum.module_identity,
                               curriculum.module_type,
                               COALESCE(mme.completed, FALSE) AS completed,
                               mme.completed_at,
                               mme.score,
                               COALESCE(mme.raw_payload, '{{}}'::jsonb) AS raw_payload,
                               aa.department_at_assignment AS department,
                               aa.designation_at_assignment AS designation,
                               aa.attribution_exact AS department_attribution_exact,
                               aa.designation_attribution_exact,
                               aa.location_attribution_exact,
                               aa.manager_attribution_exact
                          FROM assignment_waves aw
                          JOIN training.assignment_department_attribution_v aa
                            ON aa.mple_user_id = aw.mple_user_id
                           AND aa.training_name = aw.training_name
                           AND aa.assigned_at = aw.assigned_at
                          JOIN training.current_curriculum_module_v curriculum
                            ON curriculum.training_name = aw.training_name
                          LEFT JOIN training.academy_module_event_v mme
                            ON mme.mple_user_id = aw.mple_user_id
                           AND mme.training_name = aw.training_name
                           AND mme.assigned_at = aw.assigned_at
                           AND mme.is_current_curriculum = TRUE
                           AND mme.canonical_module_identity = curriculum.module_identity
                    ), waves AS (
                        SELECT ae.employee_code, ae.training_name, ae.assigned_at,
                               ae.department, ae.designation,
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
                               -- certified_count / distinction_count removed:
                               -- retired 5-tier thresholds (migration 177). They
                               -- were selected into an intermediate CTE but never
                               -- reached the CSV output, while the SQL still
                               -- referenced the certified_min placeholder / the distinction_min placeholder
                               -- that the params dict does not pass — so
                               -- /audit-export returned 500 on every call.
                               MAX(ae.completed_at) FILTER (WHERE ae.completed) AS completed_at,
                               ROUND(AVG(COALESCE(
                                   ae.score,
                                   NULLIF(ae.raw_payload ->> 'score', '')::numeric
                               )) FILTER (
                                   WHERE ae.module_type IN ('assessment', 'evaluation')
                               ), 2) AS avg_score,
                               BOOL_OR({_MANDATORY_AUDIT_SQL}) AS is_mandatory,
                               -- Columns LADDER_CASE_SQL requires; see /summary.
                               CASE WHEN BOOL_OR(
                                   ae.completed
                                   OR COALESCE(ae.score, NULLIF(ae.raw_payload ->> 'score', '')::numeric) IS NOT NULL
                                   OR COALESCE(NULLIF(ae.raw_payload ->> 'attempts', '')::numeric::int, 0) > 0
                               ) THEN 1 ELSE 0 END AS activity,
                               COUNT(DISTINCT ae.module_identity) FILTER (
                                   WHERE ae.module_type IN ('assessment', 'evaluation')
                                     AND COALESCE(
                                         ae.score,
                                         NULLIF(ae.raw_payload ->> 'score', '')::numeric
                                     ) / NULLIF(
                                         COALESCE(
                                             NULLIF(ae.raw_payload ->> 'max_score', '')::numeric,
                                             100
                                         ), 0
                                     ) >= 0.95
                               ) AS expert_certified_count
                          FROM attributed_events ae
                          LEFT JOIN TrainingAcademy.course_config cc
                            ON cc.course_name = ae.training_name
                          LEFT JOIN TrainingAcademy.training_matrix tm
                            ON tm.course_name = ae.training_name
                           AND tm.designation_code = ae.designation
                         GROUP BY ae.employee_code, ae.training_name, ae.assigned_at,
                                  ae.department, ae.designation,
                                  ae.department_attribution_exact,
                                  ae.designation_attribution_exact,
                                  ae.location_attribution_exact,
                                  ae.manager_attribution_exact
                    ), levels AS (
                        SELECT w.*, {LADDER_CASE_SQL} AS ladder_level
                          FROM waves w
                    ), evidence AS (
                        SELECT au.employee_code, au.name, l.designation, l.department,
                               l.training_name, l.assigned_at, l.ladder_level,
                               l.total_assessments, l.assessments_completed,
                               l.completed_at, l.avg_score,
                               CASE l.ladder_level
                                 WHEN 'expert_certified' THEN 3
                                 WHEN 'completed' THEN 2
                                 WHEN 'incomplete' THEN 1
                                 ELSE 0
                               END AS level_rank,
                               l.is_mandatory,
                               l.department_attribution_exact,
                               l.designation_attribution_exact,
                               l.location_attribution_exact,
                               l.manager_attribution_exact,
                               CASE
                                 WHEN l.ladder_level IN (
                                     'completed', 'expert_certified'
                                 )
                                  AND l.completed_at IS NOT NULL
                                  AND cc.validity_months IS NOT NULL
                                 THEN (
                                     l.completed_at + make_interval(months => cc.validity_months)
                                 )::date
                               END AS validity_expires_at
                          FROM levels l
                          JOIN active_users au ON au.employee_code = l.employee_code
                          LEFT JOIN TrainingAcademy.course_config cc
                                 ON cc.course_name = l.training_name
                    )
                    SELECT employee_code, name, COALESCE(designation, ''), COALESCE(department, ''),
                           training_name, ladder_level, assigned_at::date,
                           CASE WHEN level_rank >= 2 THEN completed_at::date END,
                           validity_expires_at,
                           (
                               total_assessments > 0
                               AND assessments_completed = total_assessments
                           ) AS assessments_passed,
                           avg_score,
                           department_attribution_exact,
                           designation_attribution_exact,
                           location_attribution_exact,
                           manager_attribution_exact
                      FROM evidence
                     WHERE (%(scope)s = 'all')
                        OR (%(scope)s = 'mandatory' AND is_mandatory)
                        OR (
                            %(scope)s NOT IN ('all', 'mandatory')
                            AND department = %(scope)s
                            AND is_mandatory
                        )
                     ORDER BY department, name, training_name, assigned_at
                    """,
                    {
                        "scope": normalized_scope,
                    },
                )
                rows = cur.fetchall()
            last_synced_at = _last_synced_at(conn)
    evidence_rows = [
        AuditExportRow(
            employee_code=row[0],
            name=row[1],
            designation=row[2],
            dept=row[3],
            course=row[4],
            ladder_level=row[5],
            assigned_at=row[6],
            completed_at=row[7],
            validity_expires_at=row[8],
            assessments_passed=bool(row[9]),
            avg_score=float(row[10]) if row[10] is not None else None,
        )
        for row in rows
    ]
    assignment_attribution = _assignment_attribution_coverage(
        assignment_waves=len(rows),
        department_exact=sum(bool(row[11]) for row in rows),
        designation_exact=sum(bool(row[12]) for row in rows),
        location_exact=sum(bool(row[13]) for row in rows),
        manager_exact=sum(bool(row[14]) for row in rows),
    )
    REQ_COUNTER.labels(endpoint="audit_export", status="200").inc()
    return AuditExportResponse(
        scope=normalized_scope,
        rows=evidence_rows,
        generated_at=datetime.now(tz=timezone.utc),
        last_synced_at=last_synced_at,
        assignment_attribution=assignment_attribution,
        # This endpoint returns JSON.  The web client builds the CSV locally;
        # do not advertise the JSON URL as a downloadable CSV resource.
        csv_download_url=None,
    )


# =========================================================================== #
# 1.12  POST/GET /learner-photo — durable authenticated photo storage         #
# =========================================================================== #


# pii-mask: not-applicable — mutation returns generated URL and timestamp only
@router.post(
    "/learner-photo",
    summary="Upload learner photo (lld §1.12; self-serve + admin)",
    response_model=PhotoUploadResponse,
)
def learner_photo(
    payload: PhotoUploadRequest,
    ctx: AccessContext = Depends(get_ctx),
) -> PhotoUploadResponse:
    try:
        raw = decode_photo(payload.photo_data, payload.content_type)
    except PhotoTooLargeError as exc:
        REQ_COUNTER.labels(endpoint="learner_photo", status="413").inc()
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ValueError as exc:
        REQ_COUNTER.labels(endpoint="learner_photo", status="400").inc()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    storage_key = new_storage_key(payload.content_type)
    new_file_written = False
    previous_storage_key: Optional[str] = None
    uploaded_at = datetime.now(tz=timezone.utc)
    try:
        with pg_conn() as conn:
            try:
                with conn.cursor() as cur:
                    # Serialize concurrent uploads for one employee without
                    # requiring UPDATE on the read-only user_registry source.
                    cur.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                        (payload.employee_code,),
                    )
                    cur.fetchone()
                    cur.execute(
                        """
                        SELECT email
                          FROM training.user_registry
                         WHERE employee_code = %s
                        """,
                        (payload.employee_code,),
                    )
                    target = cur.fetchone()
                    if target is None:
                        raise HTTPException(status_code=404, detail="learner not found")
                    if ctx.tier != "rbac_admin" and (not target[0] or str(target[0]).lower() != ctx.email.lower()):
                        raise HTTPException(
                            status_code=403,
                            detail="voc_agent may only upload their own photo",
                        )

                    cur.execute(
                        "SELECT storage_key FROM TrainingAcademy.learner_photo WHERE employee_code = %s",
                        (payload.employee_code,),
                    )
                    previous = cur.fetchone()
                    previous_storage_key = previous[0] if previous else None

                    write_photo_atomic(raw, storage_key)
                    new_file_written = True
                    cur.execute(
                        """
                        INSERT INTO TrainingAcademy.learner_photo (
                            employee_code, storage_key, content_type, size_bytes,
                            uploaded_at, uploaded_by
                        )
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (employee_code) DO UPDATE SET
                            storage_key = EXCLUDED.storage_key,
                            content_type = EXCLUDED.content_type,
                            size_bytes = EXCLUDED.size_bytes,
                            uploaded_at = EXCLUDED.uploaded_at,
                            uploaded_by = EXCLUDED.uploaded_by
                        RETURNING uploaded_at
                        """,
                        (
                            payload.employee_code,
                            storage_key,
                            payload.content_type,
                            len(raw),
                            uploaded_at,
                            ctx.email,
                        ),
                    )
                    saved = cur.fetchone()
                    if saved and saved[0] is not None:
                        uploaded_at = saved[0]
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    except HTTPException as exc:
        if new_file_written:
            remove_photo(storage_key)
        REQ_COUNTER.labels(endpoint="learner_photo", status=str(exc.status_code)).inc()
        raise
    except OSError as exc:
        if new_file_written:
            try:
                remove_photo(storage_key)
            except OSError:
                logger.exception("TrainingAcademy.learner_photo rollback cleanup failed")
        logger.exception("TrainingAcademy.learner_photo disk write failed")
        REQ_COUNTER.labels(endpoint="learner_photo", status="500").inc()
        raise HTTPException(status_code=500, detail="photo store failed") from exc
    except Exception as exc:
        if new_file_written:
            try:
                remove_photo(storage_key)
            except OSError:
                logger.exception("TrainingAcademy.learner_photo rollback cleanup failed")
        logger.exception("TrainingAcademy.learner_photo metadata update failed")
        REQ_COUNTER.labels(endpoint="learner_photo", status="500").inc()
        raise HTTPException(status_code=500, detail="photo metadata update failed") from exc

    if previous_storage_key and previous_storage_key != storage_key:
        try:
            remove_photo(previous_storage_key)
        except (OSError, ValueError):
            # Metadata already points to the new immutable file. Old-file cleanup
            # is non-critical and can be retried operationally without data loss.
            logger.warning("TrainingAcademy.learner_photo previous-file cleanup failed")

    REQ_COUNTER.labels(endpoint="learner_photo", status="200").inc()
    return PhotoUploadResponse(
        photo_url=photo_url(storage_key),
        uploaded_at=uploaded_at,
    )


@router.get(
    "/learner-photo/file/{storage_key}",
    summary="Serve an authenticated learner photo",
    response_class=FileResponse,
)
def learner_photo_file(
    storage_key: str,
    ctx: AccessContext = Depends(get_ctx),
) -> FileResponse:
    del ctx  # dependency enforces human/session or internal-service authentication
    try:
        stored_path = photo_path(storage_key)
    except ValueError as exc:
        REQ_COUNTER.labels(endpoint="learner_photo_file", status="404").inc()
        raise HTTPException(status_code=404, detail="photo not found") from exc

    with pg_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT content_type
              FROM TrainingAcademy.learner_photo
             WHERE storage_key = %s
            """,
            (storage_key,),
        )
        row = cur.fetchone()
    if row is not None and photo_s3_enabled():
        try:
            raw = read_photo(storage_key)
        except OSError:
            logger.exception("TrainingAcademy.learner_photo object read failed")
            raw = None
        if raw is not None:
            REQ_COUNTER.labels(endpoint="learner_photo_file", status="200").inc()
            return Response(
                content=raw,
                media_type=row[0],
                headers={
                    "Cache-Control": "private, no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )
        logger.error("TrainingAcademy.learner_photo metadata points to missing object")
        REQ_COUNTER.labels(endpoint="learner_photo_file", status="404").inc()
        raise HTTPException(status_code=404, detail="photo not found")
    if row is None or not stored_path.is_file():
        if row is not None:
            logger.error("TrainingAcademy.learner_photo metadata points to missing file")
        REQ_COUNTER.labels(endpoint="learner_photo_file", status="404").inc()
        raise HTTPException(status_code=404, detail="photo not found")

    REQ_COUNTER.labels(endpoint="learner_photo_file", status="200").inc()
    return FileResponse(
        stored_path,
        media_type=row[0],
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# =========================================================================== #
# 1.13  GET /legend — Ladder legend + thresholds                               #
# =========================================================================== #


# pii-mask: not-applicable — configuration metadata contains no customer data
@router.get(
    "/legend",
    summary="Ladder legend + thresholds (lld §1.13; generated from config constants)",
    response_model=LegendResponse,
)
def legend(ctx: AccessContext = Depends(get_ctx)) -> LegendResponse:
    REQ_COUNTER.labels(endpoint="legend", status="200").inc()
    # config.ladder_levels() returns the 4-tier shape (key/label/explainer/color)
    # in ascending mastery order. The wire model predates the 4-tier change and
    # speaks level/description/sort_order, so map rather than churn every client.
    return LegendResponse(
        levels=[
            LadderLevelLegendItem(
                level=item["key"],
                color=item["color"],
                description=item["explainer"],
                sort_order=i,
            )
            for i, item in enumerate(config.legend_levels())
        ],
        # The 4-tier ladder has a single threshold: the 95% mastery bar.
        # CERTIFIED_MIN_SCORE / DISTINCTION_MIN_SCORE no longer exist.
        thresholds={"expert_certified_min_score": config.EXPERT_CERTIFIED_MIN_SCORE},
        validity_expiring_window_days=config.EXPIRING_WINDOW_DAYS,
    )


# pii-mask: not-applicable — sync_run table is internal; no learner PII exposed
@router.get(
    "/sync-status",
    summary="Training sync freshness (F1; all screens refresh header)",
    response_model=SyncStatus,
)
def get_sync_status(
    ctx: AccessContext = Depends(get_ctx),
) -> SyncStatus:
    """F1: Return latest successful module-detail sync watermark + outcome metrics.

    5-gate filter via _last_synced_at (line 190):
      - mode='module_detail' AND run_scope='full' AND ended_at IS NOT NULL
      - exit_code=0 AND errors=0 AND users_not_found=0 AND users_expected>0
      - users_pulled=users_expected AND users_succeeded=users_expected

    Fail-closed: if no complete run exists, raise 503 (never return null watermark).
    Cache: watermark-keyed TTL 600s (TTL_ANALYTICS).
    Auth: same gate as /summary (requires X-Auth-Email in any tier).
    """
    if not ctx.email:
        REQ_COUNTER.labels(endpoint="sync-status", status="401").inc()
        raise HTTPException(status_code=401, detail="X-Auth-Email required")

    cache_key = _response_cache_key("sync-status")  # watermark-keyed, auto-fails if no sync

    with REQ_LATENCY.labels(endpoint="sync-status").time():
        cached = _cache_lookup("sync-status", cache_key, SyncStatus)
        if cached is not None:
            REQ_COUNTER.labels(endpoint="sync-status", status="200").inc()
            return cached

        with pg_conn() as conn:
            synced_at = _last_synced_at(conn)  # raises 503 if no complete run

            with conn.cursor() as cur:
                # Fetch the sync_run row (mig 160 columns) matching synced_at.
                cur.execute(
                    """
                    SELECT users_expected, users_succeeded, users_not_found
                      FROM training.sync_run
                     WHERE mode = 'module_detail'
                       AND run_scope = 'full'
                       AND ended_at = %s
                     LIMIT 1
                    """,
                    (synced_at,),
                )
                row = cur.fetchone()
                if row is None:
                    # Should not occur (5-gate query matches the same WHERE).
                    # Fail-closed: 503 (transient race or corruption).
                    REQ_COUNTER.labels(endpoint="sync-status", status="503").inc()
                    raise HTTPException(
                        status_code=503,
                        detail="sync_run row missing (data corruption or transient race)",
                    )

                users_expected, users_succeeded, users_not_found = row
                partial = users_succeeded < users_expected

                result = SyncStatus(
                    last_synced_at=synced_at.isoformat(),
                    users_expected=users_expected,
                    users_succeeded=users_succeeded,
                    users_not_found=users_not_found,
                    partial=partial,
                )

                _cache_store(cache_key, result, TTL_ANALYTICS)
                REQ_COUNTER.labels(endpoint="sync-status", status="200").inc()
                return result


# =========================================================================== #
# F33  POST /digest/release — admin-only manual weekly digest release          #
# =========================================================================== #


@router.post(
    "/digest/release",
    status_code=202,
    response_model=DigestReleaseResponse,
    summary="Queue an immediate TrainingAcademy Slack digest release (rbac_admin only)",
    dependencies=[Depends(get_ctx), Depends(require_tier(config.TIER_RBAC_ADMIN))],
)
def release_digest(
    background_tasks: BackgroundTasks,
    ctx: AccessContext = Depends(get_ctx),
) -> DigestReleaseResponse:
    """Return 202 before the background worker performs any external send."""
    from src.workers.academy_digest_worker import validate_digest_configuration

    config_error = validate_digest_configuration(log=logger)
    if config_error is not None:
        logger.error(
            "TrainingAcademy.digest_release.config_invalid",
            extra={"reason": config_error},
        )
        REQ_COUNTER.labels(endpoint="digest_release", status="503").inc()
        raise HTTPException(
            status_code=503,
            detail="TrainingAcademy digest delivery is not configured",
        )
    if not _DIGEST_RELEASE_LOCK.acquire(blocking=False):
        REQ_COUNTER.labels(endpoint="digest_release", status="409").inc()
        raise HTTPException(status_code=409, detail="a TrainingAcademy digest release is already running")
    request_id = uuid.uuid4().hex
    try:
        background_tasks.add_task(_run_digest_release, request_id)
    except Exception:
        _DIGEST_RELEASE_LOCK.release()
        raise
    REQ_COUNTER.labels(endpoint="digest_release", status="202").inc()
    return DigestReleaseResponse(request_id=request_id)


# =========================================================================== #
# F20  GET /manager-pivot — Manager compliance pivot (worst-first ranking)      #
# =========================================================================== #


# pii-mask: not-applicable — internal manager directory fields, no customer PII
@router.get(
    "/manager-pivot",
    summary="Manager × team compliance ranking (F20, LLD §2)",
    response_model=ManagerPivotResponse,
)
def manager_pivot(
    location: Optional[str] = Query(None, description="Filter by location"),
    dept: Optional[str] = Query(None, description="Filter by department"),
    limit: int = Query(100, ge=1, le=1000, description="Result limit (default 100)"),
    ctx: AccessContext = Depends(get_ctx),
) -> ManagerPivotResponse:
    """Rank managers worst-first by team mandatory-completion %.

    Returns array of managers ranked by ascending complete_pct (worst performers first),
    with team size, laggard count, and last nudge timestamp. Null-manager learners
    excluded from denominators (never guessed).

    LLD §2.3: computed at read time over live training_matrix + ladder_service.
    """
    cache_key = _response_cache_key("manager_pivot", location=location, dept=dept, limit=limit)
    cached = _cache_lookup("manager_pivot", cache_key, ManagerPivotResponse)
    if cached is not None:
        REQ_COUNTER.labels(endpoint="manager_pivot", status="200").inc()
        return cached
    with REQ_LATENCY.labels(endpoint="manager_pivot").time():
        try:
            from src.services.academy_api.service.manager_service import get_manager_pivot

            managers, last_synced_at, total_learners = get_manager_pivot(
                location=location,
                dept=dept,
                limit=limit,
            )

            # Convert dataclass rows to Pydantic models
            rows = [
                {
                    "manager_email": m.manager_email,
                    "manager_name": m.manager_name,
                    "team_size": m.team_size,
                    "complete_pct": m.complete_pct,
                    "overdue_count": m.overdue_count,
                    "last_nudge_sent_at": m.last_nudge_sent_at,
                }
                for m in managers
            ]

            REQ_COUNTER.labels(endpoint="manager_pivot", status="200").inc()
            result = ManagerPivotResponse(
                managers=rows,
                as_of=last_synced_at,
                total_learners=total_learners,
            )
            _cache_store(cache_key, result, TTL_ANALYTICS)
            return result
        except Exception:
            # sec-review: never surface str(exc) to the caller — logger.exception
            # captures the full trace server-side; client gets a generic message.
            logger.exception("manager_pivot failed")
            REQ_COUNTER.labels(endpoint="manager_pivot", status="500").inc()
            raise HTTPException(
                status_code=500,
                detail="manager_pivot computation failed",
            )


# =========================================================================== #
# C5f  GET /compliance-report — Manager-accountability compliance report      #
# =========================================================================== #


# pii-mask: not-applicable — aggregates to manager teams; no learner is named
@router.get(
    "/compliance-report",
    summary="Weekly/monthly manager-accountability compliance report (C5f Amendment A)",
    response_model=ComplianceReportResponse,
)
def compliance_report(
    report_type: str = Query("weekly", pattern="^(weekly|monthly)$"),
    courses: Optional[list[str]] = Query(
        None,
        description="Restrict to named courses. Omit for every course a learner carries.",
    ),
    ctx: AccessContext = Depends(get_ctx),
) -> ComplianceReportResponse:
    """Report card naming manager teams above and below the 95% benchmark.

    Aggregation is server side by contract (Amendment A S6): grouping
    dept → city → manager over a paginated payload would make every total wrong
    per page. Learners with no reporting manager are excluded from all
    percentages and both rankings, and their count is returned so the card can
    state it — silent exclusion is the failure mode here.
    """
    cache_key = _response_cache_key(
        "compliance_report",
        report_type=report_type,
        courses=",".join(sorted(courses)) if courses else None,
    )
    cached = _cache_lookup("compliance_report", cache_key, ComplianceReportResponse)
    if cached is not None:
        REQ_COUNTER.labels(endpoint="compliance_report", status="200").inc()
        return cached
    with REQ_LATENCY.labels(endpoint="compliance_report").time():
        try:
            from src.services.academy_api.service.compliance_service import (
                get_compliance_report,
            )

            report = get_compliance_report(report_type=report_type, courses=courses)

            def _row(team) -> dict:
                return {
                    "department": team.department,
                    "city": team.city,
                    "manager_email": team.manager_email,
                    "manager_name": team.manager_name,
                    "assigned": team.assigned,
                    "completed": team.completed,
                    "pending": team.pending,
                    "completion_pct": team.completion_pct,
                    "not_started_pct": team.not_started_pct,
                    "overdue_pct": team.overdue_pct,
                    "courses": [
                        {
                            "course_name": cell.course_name,
                            "assigned": cell.assigned,
                            "completed": cell.completed,
                            "pending": cell.pending,
                            "completion_pct": cell.completion_pct,
                            "not_started_pct": cell.not_started_pct,
                            "overdue_pct": cell.overdue_pct,
                        }
                        for cell in team.courses
                    ],
                }

            REQ_COUNTER.labels(endpoint="compliance_report", status="200").inc()
            result = ComplianceReportResponse(
                report_type=report.report_type,
                period_start=report.period_start,
                period_end=report.period_end,
                courses_in_scope=report.courses_in_scope,
                assigned=report.assigned,
                completed=report.completed,
                pending=report.pending,
                overall_completion_pct=report.overall_completion_pct,
                benchmark=report.benchmark,
                benchmark_met=report.benchmark_met,
                released_at=report.released_at,
                due_on=report.due_on,
                needs_intervention=[_row(t) for t in report.needs_intervention],
                meeting_the_bar=[_row(t) for t in report.meeting_the_bar],
                teams=[_row(t) for t in report.teams],
                excluded_learner_count=report.excluded_learner_count,
                courses_missing_window=report.courses_missing_window,
                as_of=report.last_synced_at,
            )
            _cache_store(cache_key, result, TTL_ANALYTICS)
            return result
        except Exception:
            # sec-review: never surface str(exc) to the caller.
            logger.exception("compliance_report failed")
            REQ_COUNTER.labels(endpoint="compliance_report", status="500").inc()
            raise HTTPException(
                status_code=500,
                detail="compliance_report computation failed",
            )


# =========================================================================== #
# F25  POST /v1/TrainingAcademy/trainer-feedback — Trainer feedback + UPSERT        #
# =========================================================================== #


# pii-mask: not-applicable — mutation returns opaque ID, timestamp, and status only
@router.post(
    "/trainer-feedback",
    summary="Submit trainer feedback + rating (F25; v1.2 WRITE)",
    response_model=TrainerFeedbackResponse,
    status_code=201,
)
def submit_trainer_feedback(
    payload: TrainerFeedbackRequest,
    ctx: AccessContext = Depends(get_ctx),
) -> TrainerFeedbackResponse:
    """F25 trainer feedback endpoint — UPSERT latest-wins per (specialist_id, trainer_id, course_name, assigned_at).

    Validation:
      - rating ∈ [1,5] → 422 if not
      - trainer_id must exist in trainer_registry → 404 if not
      - course_name must exist in course_config → 400 if not

    UPSERT semantics:
      - If (specialist_id, trainer_id, course_name, assigned_at) already exists, UPDATE the rating + feedback_text.
      - Otherwise, INSERT a new row.
      - Response status_code is always 201 (created or updated) — mirrors PUT/POST RFC semantics.

    Anonymous to trainer: the API stores specialist_id (learner) but trainer-facing reads
    (F24 profile, trainer-feedback list) MUST NEVER expose which learner gave which rating.
    Ratings are attributed to "L&D admin" in UI.
    """
    if not ctx.email or ctx.email == "academy-api-internal":
        REQ_COUNTER.labels(endpoint="trainer_feedback", status="401").inc()
        raise HTTPException(status_code=401, detail="X-Auth-Email required for trainer-feedback")

    # Validate rating range (Pydantic already does this; explicit for clarity)
    if not (1 <= payload.rating <= 5):
        REQ_COUNTER.labels(endpoint="trainer_feedback", status="422").inc()
        raise HTTPException(
            status_code=422,
            detail=f"rating must be 1–5, got {payload.rating}",
        )

    with REQ_LATENCY.labels(endpoint="trainer_feedback").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # SEC (IDOR fix 2026-07-18, hardened): NEVER trust payload.specialist_id
                # as the rater identity — it is spoofable. DERIVE the rater's specialist_id
                # server-side from the authenticated ctx.email. rbac_admin may enter on
                # anyone's behalf (payload.specialist_id honored); everyone else can only
                # rate AS THEMSELVES (resolved id, body value ignored). This is the only
                # value used in the DELETE/INSERT below.
                if ctx.tier == "rbac_admin":
                    rater_specialist_id = payload.specialist_id
                else:
                    cur.execute(
                        """
                        SELECT ei.specialist_id
                          FROM training.user_registry ur
                          -- spec 206: specialist identity is pure enrichment, never a gate.
                          -- The caller must be a known learner (registry row); their
                          -- specialist_id is resolved when they are an FieldSpecialist, else NULL.
                          LEFT JOIN specialist_360.identity ei ON ei.emp_id = ur.employee_code
                         WHERE LOWER(ur.email) = LOWER(%s)
                         LIMIT 1
                        """,
                        (ctx.email,),
                    )
                    own = cur.fetchone()
                    if own is None:
                        REQ_COUNTER.labels(endpoint="trainer_feedback", status="403").inc()
                        raise HTTPException(
                            status_code=403,
                            detail="caller email not linked to a learner profile",
                        )
                    rater_specialist_id = own[0]  # body specialist_id ignored for non-admins; NULL for non-FieldSpecialist raters

                # Assertion 1: trainer_id must exist in trainer_registry (404 else)
                cur.execute(
                    "SELECT 1 FROM TrainingAcademy.trainer_registry WHERE specialist_id = %s LIMIT 1",
                    (payload.trainer_id,),
                )
                if cur.fetchone() is None:
                    REQ_COUNTER.labels(endpoint="trainer_feedback", status="404").inc()
                    raise HTTPException(
                        status_code=404,
                        detail=f"trainer_id {payload.trainer_id} not found in trainer_registry",
                    )

                # Assertion 2: course_name must exist in course_config (400 else)
                cur.execute(
                    "SELECT 1 FROM TrainingAcademy.course_config WHERE course_name = %s LIMIT 1",
                    (payload.course_name,),
                )
                if cur.fetchone() is None:
                    REQ_COUNTER.labels(endpoint="trainer_feedback", status="400").inc()
                    raise HTTPException(
                        status_code=400,
                        detail=f"course_name {payload.course_name!r} not found in course_config",
                    )

                # Assertion 2b (eligibility — sec-review 2026-07-18 IDOR): the rater may
                # only rate a trainer for a course-ASSIGNMENT they actually took. Without
                # this, any authenticated learner could poison a trainer's aggregate by
                # rating courses they never attended. rbac_admin bypasses (admin-entered).
                if ctx.tier != "rbac_admin":
                    cur.execute(
                        """
                        SELECT 1 FROM training.mple_module_event
                         WHERE specialist_id = %s AND training_name = %s AND assigned_at = %s
                         LIMIT 1
                        """,
                        (rater_specialist_id, payload.course_name, payload.assigned_at),
                    )
                    if cur.fetchone() is None:
                        REQ_COUNTER.labels(endpoint="trainer_feedback", status="403").inc()
                        raise HTTPException(
                            status_code=403,
                            detail="no matching course assignment for this learner — cannot rate",
                        )

                # Assertion 3: UPSERT latest-wins per (specialist_id, trainer_id, course_name, assigned_at)
                # If the key already exists, UPDATE; otherwise, INSERT.
                # Postgres UPSERT (ON CONFLICT) uses the unique constraint on PK.
                # Since there is no composite unique constraint on those 4 columns, we must use
                # a manual MERGE pattern: try INSERT; if it violates a computed uniqueness rule,
                # DELETE the old row and INSERT the new one. OR we can use a simple approach:
                # DELETE old rows matching the key, then INSERT. Let's use DELETE + INSERT for clarity.
                cur.execute(
                    """
                    DELETE FROM TrainingAcademy.trainer_feedback
                     WHERE specialist_id = %s
                       AND trainer_id = %s
                       AND course_name = %s
                       AND assigned_at = %s
                    """,
                    (
                        rater_specialist_id,
                        payload.trainer_id,
                        payload.course_name,
                        payload.assigned_at,
                    ),
                )
                deleted_count = cur.rowcount

                # Assertion 4: INSERT the new feedback row
                cur.execute(
                    """
                    INSERT INTO TrainingAcademy.trainer_feedback
                        (specialist_id, trainer_id, course_name, assigned_at, rating, feedback_text, submitted_at)
                    VALUES (%s, %s, %s, %s, %s, %s, NOW())
                    RETURNING feedback_id, submitted_at
                    """,
                    (
                        rater_specialist_id,  # server-derived, never the spoofable body value
                        payload.trainer_id,
                        payload.course_name,
                        payload.assigned_at,
                        payload.rating,
                        payload.feedback_text,
                    ),
                )
                row = cur.fetchone()
                if row is None:
                    logger.error("trainer_feedback INSERT returned no row (BUG)")
                    REQ_COUNTER.labels(endpoint="trainer_feedback", status="500").inc()
                    raise HTTPException(
                        status_code=500,
                        detail="trainer_feedback storage failed",
                    )

                feedback_id, submitted_at = row
                conn.commit()

    # Assertion 5: response never exposes learner identity or metadata
    # Anonymity contract (lld.md §4): trainer-facing reads MUST NEVER expose which learner
    # gave which rating. Response is minimal: feedback_id, submitted_at, status only.
    # Trainer sees "L&D admin" in UI; ratings are aggregated, not attributed per learner.
    REQ_COUNTER.labels(endpoint="trainer_feedback", status="201").inc()
    return TrainerFeedbackResponse(
        feedback_id=int(feedback_id),
        submitted_at=submitted_at,
        status="updated" if deleted_count > 0 else "created",
    )


# =============================================================================
# F24 — GET /v1/TrainingAcademy/trainers/{specialist_id} — Trainer profile (v1.2 READ)   #
# =============================================================================


# pii-mask: not-applicable — internal trainer directory fields, no customer PII
@router.get(
    "/trainers/{specialist_id}",
    response_model=TrainerProfileResponse,
    status_code=200,
    dependencies=[Depends(get_ctx), Depends(require_tier(config.TIER_VOC_AGENT))],
)
def get_trainer_profile(
    specialist_id: int,
    ctx: AccessContext = Depends(get_ctx),
):
    """
    F24: fetch trainer profile by specialist_id.

    Returns: trainer registry + DERIVED rating_aggregate (AVG of ratings from
    trainer_feedback) + candidates_trained (COUNT DISTINCT learners rated this trainer).

    Rating aggregate + candidate count are computed at response time from
    trainer_feedback table (never uploaded, always fresh).

    Returns 404 if trainer_id not found in trainer_registry.
    """
    with REQ_LATENCY.labels(endpoint="trainer_profile").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Fetch trainer from trainer_registry
                cur.execute(
                    """
                    SELECT specialist_id, name_full, specialisation, courses_facilitated
                      FROM TrainingAcademy.trainer_registry
                     WHERE specialist_id = %s
                    """,
                    (specialist_id,),
                )
                trainer_row = cur.fetchone()
                if trainer_row is None:
                    REQ_COUNTER.labels(endpoint="trainer_profile", status="404").inc()
                    raise HTTPException(
                        status_code=404,
                        detail=f"trainer_id {specialist_id} not found in trainer_registry",
                    )

                trainer_specialist, name_full, specialisation, courses_array = trainer_row

                # Compute rating_aggregate: AVG(rating) from trainer_feedback
                cur.execute(
                    """
                    SELECT AVG(rating)::FLOAT, COUNT(DISTINCT specialist_id)
                      FROM TrainingAcademy.trainer_feedback
                     WHERE trainer_id = %s
                    """,
                    (specialist_id,),
                )
                agg_row = cur.fetchone()
                rating_aggregate = agg_row[0] if agg_row and agg_row[0] is not None else None
                candidates_trained = agg_row[1] if agg_row else 0
                candidates_trained = candidates_trained if candidates_trained and candidates_trained > 0 else None

    REQ_COUNTER.labels(endpoint="trainer_profile", status="200").inc()
    return TrainerProfileResponse(
        specialist_id=int(trainer_specialist),
        name_full=name_full,
        specialisation=specialisation,
        courses_facilitated=list(courses_array or []),
        rating_aggregate=rating_aggregate,
        candidates_trained=candidates_trained,
    )


# =========================================================================== #
# F32 — GET /certs/{learner_id}/{course_name} — Certificate PDF/HTML (sustain)#
# =========================================================================== #


def render_certificate_html(
    name: str,
    emp_code: str,
    course: str,
    level: str,
    attained_date,
    valid_until,
    issued_date,
) -> str:
    """Render HTML-for-print certificate (native CSS, no new deps)."""
    return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Certificate – {html.escape(course)}</title>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        @page {{ size: 8.5in 11in; margin: 0; }}
        @media print {{
            body {{ margin: 0; background: white; }}
            .cert {{ page-break-after: avoid; }}
        }}
        body {{
            font-family: Georgia, serif;
            background: #f5f5f5;
            padding: 20px;
        }}
        .cert {{
            width: 8.5in;
            height: 11in;
            margin: 0 auto;
            background: white;
            border: 3px solid #003366;
            padding: 1in;
            box-shadow: 0 2px 8px rgba(0,0,0,0.1);
            position: relative;
            text-align: center;
            display: flex;
            flex-direction: column;
            justify-content: center;
        }}
        .cert-header {{
            font-size: 2em;
            font-weight: bold;
            color: #003366;
            margin-bottom: 0.5in;
            letter-spacing: 2px;
        }}
        .cert-body {{
            flex-grow: 1;
            display: flex;
            flex-direction: column;
            justify-content: center;
        }}
        .cert-name {{
            font-size: 1.5em;
            margin: 0.5in 0;
            font-weight: bold;
        }}
        .cert-course {{
            font-size: 1.25em;
            color: #333;
            margin: 0.3in 0;
        }}
        .cert-level {{
            font-size: 1.1em;
            color: #003366;
            margin: 0.3in 0;
            font-weight: bold;
        }}
        .cert-dates {{
            font-size: 0.95em;
            margin: 0.5in 0;
            color: #555;
        }}
        .cert-date-line {{
            margin: 0.2in 0;
        }}
        .cert-footer {{
            margin-top: 0.5in;
            border-top: 1px solid #003366;
            padding-top: 0.3in;
            font-size: 0.85em;
        }}
        .cert-org {{
            font-weight: bold;
            color: #003366;
        }}
    </style>
</head>
<body>
    <div class="cert">
        <div class="cert-header">CERTIFICATE OF COMPLETION</div>
        <div class="cert-body">
            <p>This certifies that</p>
            <div class="cert-name">{html.escape(name)}</div>
            <p>Employee Code: {html.escape(emp_code)}</p>
            <p>has successfully completed the course</p>
            <div class="cert-course">{html.escape(course)}</div>
            <div class="cert-level">Level: {html.escape(level)}</div>
            <div class="cert-dates">
                <div class="cert-date-line">Attained: {attained_date.strftime("%B %d, %Y") if hasattr(attained_date, "strftime") else attained_date}</div>
                <div class="cert-date-line">Valid Until: {valid_until if isinstance(valid_until, str) else valid_until.strftime("%B %d, %Y")}</div>
            </div>
        </div>
        <div class="cert-footer">
            <div class="cert-org">Northstar Operations</div>
            <p>Issued: {issued_date.strftime("%B %d, %Y") if hasattr(issued_date, "strftime") else issued_date}</p>
            <p style="font-size: 0.8em; margin-top: 0.2in; color: #999;">This certificate is valid only for the learner named above.</p>
        </div>
    </div>
</body>
    </html>"""


# pii-mask: not-applicable — owner-or-privileged HTML response, not JSON payload
@router.get(
    "/certs/{learner_id}/{course_name}",
    summary="Printable certificate (F32; HTML-for-print)",
    response_class=HTMLResponse,
)
def get_certificate(
    learner_id: str,
    course_name: str,
    ctx: AccessContext = Depends(get_ctx),
) -> str:
    """F32: render printable certificate (HTML-for-print, no new deps).
    Requires: ladder level >= Completed.
    Returns: HTML blob with @media print CSS for printing."""

    if not ctx.email or ctx.email == "academy-api-internal":
        REQ_COUNTER.labels(endpoint="certs", status="401").inc()
        raise HTTPException(status_code=401, detail="X-Auth-Email required for certificate")

    with REQ_LATENCY.labels(endpoint="certs").time():
        with pg_conn() as conn:
            # SEC (IDOR fix 2026-07-18): a certificate exposes name + emp_code (PII).
            # Only the learner themselves (email→employee_code match) or a privileged
            # tier (voc_agent / rbac_admin) may render it. Otherwise 403.
            if ctx.tier not in ("voc_agent", "rbac_admin"):
                with conn.cursor() as _oc:
                    _oc.execute(
                        "SELECT 1 FROM training.user_registry "
                        "WHERE employee_code = %s AND LOWER(email) = LOWER(%s) LIMIT 1",
                        (learner_id, ctx.email),
                    )
                    if _oc.fetchone() is None:
                        REQ_COUNTER.labels(endpoint="certs", status="403").inc()
                        raise HTTPException(status_code=403, detail="may only view your own certificate")

            with conn.cursor() as cur:
                # 1. Resolve the learner on this connection (phase 3: the
                #    full profile payload and its buckets are not needed for
                #    a single certificate). learner_id is the employee_code
                #    path param, with the same active / non-vendor /
                #    non-excluded boundary as the profile hub.
                cur.execute(
                    """
                    SELECT ur.name, ur.mple_user_id
                      FROM training.user_registry ur
                     WHERE ur.employee_code = %(learner_id)s
                       AND COALESCE(ur.email, '') NOT LIKE '%%@mple.ai'
                       AND NOT EXISTS (
                           SELECT 1 FROM TrainingAcademy.learner_exclusion_list lex
                            WHERE lex.employee_code = ur.employee_code
                       )
                       -- spec 206: spine = all active MPLE users, not just FieldSpecialist.
                       -- A non-FieldSpecialist who completed a course earns their certificate.
                       AND ur.is_active = TRUE
                    """,
                    {"learner_id": learner_id},
                )
                id_row = cur.fetchone()
                if id_row is None:
                    REQ_COUNTER.labels(endpoint="certs", status="404").inc()
                    raise HTTPException(status_code=404, detail="Learner not found")
                learner_name, mple_user_id = id_row[0], id_row[1]

                # 2. Latest wave + ladder + validity in ONE set-based scan
                #    (phase 3): same reconciliation + LADDER_CASE_SQL +
                #    validity CASE semantics as the ladder/validity services,
                #    without opening per-call connections.
                cur.execute(
                    f"""
                    WITH wave AS (
                        SELECT MAX(mme.assigned_at) AS assigned_at
                          FROM training.mple_module_event mme
                         WHERE (
                                mme.mple_user_id = %(mple_user_id)s
                                OR mme.employee_code = %(employee_code)s
                              )
                           AND mme.training_name = %(course_name)s
                    ), course_modules AS (
                        SELECT cm.module_identity, cm.module_type
                          FROM training.current_curriculum_module_v cm
                         WHERE cm.training_name = %(course_name)s
                    ), learner_events AS (
                        SELECT le.canonical_module_identity,
                               le.completed,
                               le.completed_at,
                               COALESCE(le.score, NULLIF(le.raw_payload ->> 'score', '')::numeric) AS score
                          FROM training.academy_module_event_v le
                          JOIN wave w ON le.assigned_at = w.assigned_at
                         WHERE le.training_name = %(course_name)s
                           AND le.is_current_curriculum = TRUE
                           AND (
                                le.mple_user_id = %(mple_user_id)s
                                OR le.employee_code = %(employee_code)s
                              )
                    ), module_status AS (
                        SELECT cm.module_identity,
                               cm.module_type,
                               MAX(CASE WHEN le.completed THEN 1 ELSE 0 END) AS module_completed,
                               MAX(CASE WHEN cm.module_type = ANY(%(assessment_types)s)
                                             AND le.completed THEN 1 ELSE 0 END) AS assessment_completed,
                               MAX(CASE WHEN cm.module_type = ANY(%(assessment_types)s)
                                             THEN le.score ELSE NULL END) AS latest_score,
                               MAX(le.completed_at) AS completed_at
                          FROM course_modules cm
                          LEFT JOIN learner_events le
                            ON le.canonical_module_identity = cm.module_identity
                         GROUP BY cm.module_identity, cm.module_type
                    ), rollup AS (
                        SELECT COUNT(*) FILTER (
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
                               -- certified_count / distinction_count removed:
                               -- retired 5-tier thresholds (migration 177 collapsed
                               -- them into the 4-tier ladder). Nothing read either
                               -- alias, but the SQL still named the retired
                               -- certified_min and distinction_min params that no
                               -- params dict passes, so the endpoint 500'd.
                               -- These two are what LADDER_CASE_SQL actually reads:
                               CASE WHEN BOOL_OR(
                                   module_completed > 0 OR assessment_completed > 0
                               ) THEN 1 ELSE 0 END AS activity,
                               COUNT(*) FILTER (
                                   WHERE module_type = ANY(%(assessment_types)s)
                                     AND latest_score IS NOT NULL
                                     AND latest_score >= 95
                               ) AS expert_certified_count
                          FROM module_status
                    )
                    SELECT w.assigned_at,
                           r.completed_at,
                           {LADDER_CASE_SQL} AS ladder_level,
                           (cc.course_name IS NOT NULL) AS config_present,
                           CASE
                               WHEN cc.validity_months IS NULL THEN 'Valid'
                               WHEN r.completed_at IS NULL THEN NULL
                               WHEN r.completed_at + make_interval(months => cc.validity_months)
                                    < CURRENT_DATE
                                    THEN 'Expired'
                               WHEN r.completed_at + make_interval(months => cc.validity_months)
                                    <= CURRENT_DATE + make_interval(days => CAST(%(expiring_window_days)s AS INTEGER))
                                    THEN 'Expiring Soon'
                               ELSE 'Valid'
                           END AS validity_state,
                           CASE
                               WHEN cc.validity_months IS NULL
                                    OR r.completed_at IS NULL THEN NULL
                               ELSE (
                                   r.completed_at + make_interval(months => cc.validity_months)
                               )::date
                           END AS validity_expires_at
                      FROM wave w
                      CROSS JOIN rollup r
                      LEFT JOIN TrainingAcademy.course_config cc ON cc.course_name = %(course_name)s
                    """,
                    {
                        "mple_user_id": mple_user_id,
                        "employee_code": learner_id,
                        "course_name": course_name,
                        "assessment_types": ["assessment", "evaluation"],
                        "expiring_window_days": config.EXPIRING_WINDOW_DAYS,
                    },
                )
                cert_row = cur.fetchone()
                assigned_at = cert_row[0] if cert_row else None
                if not assigned_at:
                    REQ_COUNTER.labels(endpoint="certs", status="404").inc()
                    raise HTTPException(status_code=404, detail="No assignment found")

            completed_at = cert_row[1]
            level = Level(str(cert_row[2]))

            # 3. Check if earned (Completed+)
            # A certificate is earned once every module is done. On the 4-tier
            # ladder that is Completed and Expert Certified; Incomplete and
            # Not Started have outstanding modules.
            EARNED_LEVELS = {Level.EXPERT_CERTIFIED, Level.COMPLETED}
            if level not in EARNED_LEVELS:
                REQ_COUNTER.labels(endpoint="certs", status="404").inc()
                raise HTTPException(
                    status_code=404,
                    detail=f"Certificate not earned; level={level.value}",
                )

            # 4. Validity: a missing course_config row is an error (never
            #    fabricate permanent validity); NULL state = not-yet-earned
            #    timestamps, which a Completed+ vacuous wave can still hit.
            if not cert_row[3]:
                raise CourseConfigNotFoundError(f"course validity configuration not found: {course_name!r}")
            valid_until = cert_row[5] or "Permanent"

            # 5. Render HTML
            html_cert = render_certificate_html(
                name=learner_name or "Unknown",
                emp_code=learner_id,
                course=course_name,
                level=level.value,
                attained_date=completed_at.date() if completed_at else datetime.now().date(),
                valid_until=valid_until,
                issued_date=datetime.now(tz=timezone.utc).date(),
            )

    REQ_COUNTER.labels(endpoint="certs", status="200").inc()
    return html_cert


# ===========================================================================
# C6 — COURSE CONFIG (admin write surface) — Tab 1 (policy) + Tab 2 (blocks)
# ===========================================================================
# HTTP 403: non-admin attempts read/write
# HTTP 404: course_name not found on PUT
# HTTP 200: list or updated row (dict with all columns)

# Admin allowlist (server-side enforcement, not client-only hide)
_ADMIN_ALLOWLIST = {
    "staff14@ops.example.org",
    "staff15@ops.example.org",
    "staff16@ops.example.org",
    "operator@ops.example.org",
    "staff17@ops.example.org",
}


def _check_admin(auth_email: str) -> None:
    """Raise HTTPException 403 if email not in allowlist."""
    if auth_email not in _ADMIN_ALLOWLIST:
        raise HTTPException(status_code=403, detail="Admin access required")


# pii-mask: not-applicable — course policy metadata, no learner or customer data
@router.get(
    "/course-config/",
    summary="List all course policies (admin only)",
    response_model=ListCourseConfigResponse,
)
async def list_course_config(
    ctx: AccessContext = Depends(get_ctx),
) -> ListCourseConfigResponse:
    """Tab 1: List all 16 course policies.

    Admin check: only admins can read config. This ensures the entire
    panel is hidden from non-admins (no leaking of config in responses).

    Returns:
      {
        "courses": [...16 rows...],
        "role_options": ["specialist", "RUNNER", "CONNECTOR"],
        "tier_options": ["Mandatory", "Specialised", "Mastery"],
        "dept_options": [...canonical departments from the live roster...]
      }

    dept_options is the axis policy is actually set along — a course is made
    mandatory for a department. It reads user_registry.department_canonical so
    the list tracks the roster instead of drifting as a hardcoded enum.
    """
    _check_admin(ctx.email)

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                  course_name,
                  completion_window_days,
                  validity_months,
                  tier,
                  dept_mandatory,
                  role_mandatory,
                  last_edited_by,
                  last_edited_at
                FROM TrainingAcademy.course_config
                ORDER BY course_name
            """)
            rows = cur.fetchall()
            col_names = [d[0] for d in cur.description]

            # Departments come from the live roster, not a hardcoded enum. A
            # course is made mandatory for a DEPARTMENT — that is the axis
            # Learning and Development actually assigns along — so an empty
            # dept_options left the admin screen unable to express the main
            # policy it exists to set.
            #
            # department_canonical rather than department: the raw column holds
            # the unnormalised Mple spellings, and offering two spellings of one
            # department as separate choices makes the policy silently miss half
            # its audience.
            cur.execute("""
                SELECT DISTINCT department_canonical
                  FROM training.user_registry
                 WHERE department_canonical IS NOT NULL
                   AND department_canonical <> ''
                   -- Active roster only: a department with no active learner
                   -- is not an audience a policy can address (2026-08-28).
                   AND is_active = TRUE
                 ORDER BY department_canonical
            """)
            dept_options = [r[0] for r in cur.fetchall()]

    courses = [CoursePolicyRow(**dict(zip(col_names, row, strict=False))) for row in rows]

    return ListCourseConfigResponse(
        courses=courses,
        role_options=["specialist", "RUNNER", "CONNECTOR"],
        tier_options=["Mandatory", "Specialised", "Mastery"],
        dept_options=dept_options,
    )


@router.put(
    "/course-config/{course_name}",
    summary="Update course policy (admin only)",
    response_model=UpdateCoursePolicyResponse,
)
async def update_course_config(
    course_name: str,
    payload: UpdateCoursePolicyRequest,
    ctx: AccessContext = Depends(get_ctx),
) -> UpdateCoursePolicyResponse:
    """Tab 1: Update course policy row (admin only).

    Args:
      course_name: PK (e.g. "Diagnostic Test")
      payload: UpdateCoursePolicyRequest with:
        - completion_window_days: int
        - validity_months: int | null
        - tier: "Mandatory" | "Specialised" | "Mastery"
        - dept_mandatory: ["CCS", "ServiceHub"] | []
        - role_mandatory: ["specialist", "RUNNER"] | []

    Returns:
      Updated row as UpdateCoursePolicyResponse (all columns).

    Raises:
      HTTPException 403: if not admin
      HTTPException 404: if course_name not found
    """
    _check_admin(ctx.email)

    from src.workers.academy_snapshot_refresh import lock_snapshot_refresh, refresh_course_policy_snapshot

    with pg_conn() as conn:
        lock_snapshot_refresh(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE TrainingAcademy.course_config
                SET
                  completion_window_days = %s,
                  validity_months = %s,
                  tier = %s,
                  dept_mandatory = %s,
                  role_mandatory = %s,
                  last_edited_by = %s,
                  last_edited_at = NOW()
                WHERE course_name = %s
                RETURNING
                  course_name,
                  completion_window_days,
                  validity_months,
                  tier,
                  dept_mandatory,
                  role_mandatory,
                  last_edited_by,
                  last_edited_at
            """,
                (
                    payload.completion_window_days,
                    payload.validity_months,
                    payload.tier,
                    payload.dept_mandatory,
                    payload.role_mandatory,
                    ctx.email,
                    course_name,
                ),
            )
            row = cur.fetchone()

            if not row:
                raise HTTPException(status_code=404, detail="Course not found")

            # cur.description must be read INSIDE the cursor block: psycopg
            # sets it to None on close, so reading it after the `with` exits
            # raised "TypeError: 'NoneType' object is not iterable" and turned
            # every successful edit into a 500. The admin panel's save button
            # had never worked.
            col_names = [d[0] for d in cur.description]
            result_dict = dict(zip(col_names, row, strict=True))

        refresh_course_policy_snapshot(conn, course_name)
        conn.commit()

    return UpdateCoursePolicyResponse(**result_dict)


# =========================================================================== #
# C6  GET /course-config/unconfigured — live courses with no policy row        #
# =========================================================================== #


# pii-mask: not-applicable — course catalogue metadata, no learner or customer data
@router.get(
    "/course-config/unconfigured",
    summary="Courses learners are assigned to that have no config row (admin only)",
    response_model=UnconfiguredCoursesResponse,
)
async def list_unconfigured_courses(
    ctx: AccessContext = Depends(get_ctx),
) -> UnconfiguredCoursesResponse:
    """Courses Mple has assigned to live learners but which carry no policy row.

    These are invisible in the policy list (it reads course_config) yet they
    drive real learner state. Without a row they have no completion window, so
    the compliance report reports 0% overdue for every learner on them however
    long they stay pending — an unlabelled 0% on a card that names managers.

    Surfacing them here is what makes the gap self-healing: a new course Mple
    pushes shows up as configurable instead of silently going unmeasured.
    """
    _check_admin(ctx.email)

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT mme.training_name,
                       COUNT(DISTINCT mme.mple_user_id) AS learner_count,
                       MIN(mme.assigned_at)::date AS first_assigned_on
                  FROM training.mple_module_event mme
                  LEFT JOIN TrainingAcademy.course_config cc
                    ON cc.course_name = mme.training_name
                 WHERE mme.is_current_curriculum = TRUE
                   AND cc.course_name IS NULL
                 GROUP BY mme.training_name
                 ORDER BY COUNT(DISTINCT mme.mple_user_id) DESC
            """)
            rows = cur.fetchall()

    return UnconfiguredCoursesResponse(
        courses=[
            {
                "course_name": r[0],
                "learner_count": int(r[1] or 0),
                "first_assigned_on": r[2],
            }
            for r in rows
        ]
    )


# =========================================================================== #
# C6  POST /course-config/ — create a policy row for an unconfigured course    #
# =========================================================================== #


# pii-mask: not-applicable — course policy metadata, no learner or customer data
@router.post(
    "/course-config/",
    summary="Attach a policy to an unconfigured Mple course (admin only)",
    response_model=UpdateCoursePolicyResponse,
    status_code=201,
)
async def create_course_config(
    payload: CreateCoursePolicyRequest,
    ctx: AccessContext = Depends(get_ctx),
) -> UpdateCoursePolicyResponse:
    """Attach a policy row to a course Mple has already assigned to learners.

    This does NOT create a course. Courses are authored in Mple and arrive
    through mple_module_event; this endpoint only supplies the policy the
    course arrived without. The client always sends a course_name taken from
    /course-config/unconfigured, never one a human typed.

    The update path is UPDATE-only and 404s on a course with no row, so before
    this a course absent from course_config could not be configured through the
    admin panel at all — it had to be seeded by migration.

    Guarded two ways:
      - the course must exist in Mple's current curriculum, so a typo cannot
        attach a policy to a course nobody is assigned to
      - 409 on an existing row, so this can never silently overwrite a policy
    """
    _check_admin(ctx.email)

    from src.workers.academy_snapshot_refresh import lock_snapshot_refresh, refresh_course_policy_snapshot

    with pg_conn() as conn:
        lock_snapshot_refresh(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM training.mple_module_event
                     WHERE training_name = %s
                       AND is_current_curriculum = TRUE
                )
                """,
                (payload.course_name,),
            )
            exists_row = cur.fetchone()
            if not (exists_row and exists_row[0]):
                raise HTTPException(
                    status_code=422,
                    detail="No live learner is assigned to that course name",
                )

            cur.execute(
                """
                INSERT INTO TrainingAcademy.course_config (
                    course_name, completion_window_days, validity_months,
                    tier, dept_mandatory, role_mandatory,
                    last_edited_by, last_edited_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (course_name) DO NOTHING
                RETURNING
                    course_name, completion_window_days, validity_months,
                    tier, dept_mandatory, role_mandatory,
                    last_edited_by, last_edited_at
                """,
                (
                    payload.course_name,
                    payload.completion_window_days,
                    payload.validity_months,
                    payload.tier,
                    payload.dept_mandatory,
                    payload.role_mandatory,
                    ctx.email,
                ),
            )
            row = cur.fetchone()

            if not row:
                raise HTTPException(
                    status_code=409,
                    detail="Course already configured; use PUT to edit it",
                )

            col_names = [d[0] for d in cur.description]
            result_dict = dict(zip(col_names, row, strict=True))
        refresh_course_policy_snapshot(conn, payload.course_name)
        conn.commit()

    return UpdateCoursePolicyResponse(**result_dict)


# =========================================================================== #
# C6 Tab 2 — COURSE BLOCKS (mig 180 TrainingAcademy.course_blocks + block_members)    #
# =========================================================================== #
# Blocks group courses for reporting and never override course policy. Same
# admin gate as the policy tab (_check_admin — reads included, so the whole
# panel stays hidden from non-admins). Writes stamp created_by/last_edited_by
# from the authenticated ctx.email, mirroring course-config's audit columns.
# No hard DELETE endpoint: blocks are retired via PATCH active=false so the
# audit trail survives.

from src.services.academy_api.models import (  # noqa: E402  (section-local)
    CourseBlockRow,
    CreateCourseBlockRequest,
    ListCourseBlocksResponse,
    ReplaceBlockMembersRequest,
    UpdateCourseBlockRequest,
)

# CHECK sets from mig 180 — validated server-side so a bad value is a 422 with
# the allowed set, never a raw CheckViolation 500.
_BLOCK_AUDIENCES = ("At-home", "ServiceHub", "Both")
_BLOCK_TIERS = ("Mandatory", "Specialised", "Mastery")

_BLOCK_ROW_SQL = """
    SELECT cb.block_id::text, cb.block_name, cb.description, cb.audience,
           cb.tier, cb.active, cb.created_by, cb.created_at,
           cb.last_edited_by, cb.last_edited_at,
           COALESCE(
             jsonb_agg(
               jsonb_build_object('course_name', bm.course_name, 'position', bm.position)
               ORDER BY bm.position
             ) FILTER (WHERE bm.course_name IS NOT NULL),
             '[]'::jsonb
           ) AS members
      FROM TrainingAcademy.course_blocks cb
      LEFT JOIN TrainingAcademy.block_members bm ON bm.block_id = cb.block_id
"""

_BLOCK_ROW_GROUP = """
     GROUP BY cb.block_id, cb.block_name, cb.description, cb.audience,
              cb.tier, cb.active, cb.created_by, cb.created_at,
              cb.last_edited_by, cb.last_edited_at
"""


def _block_row_from(row: tuple) -> CourseBlockRow:
    return CourseBlockRow(
        block_id=row[0],
        block_name=row[1],
        description=row[2],
        audience=row[3],
        tier=row[4],
        active=row[5],
        created_by=row[6],
        created_at=row[7],
        last_edited_by=row[8],
        last_edited_at=row[9],
        members=row[10],
    )


def _fetch_block_row(cur, block_id: uuid.UUID) -> Optional[CourseBlockRow]:
    """One block with ordered members, or None when the id is unknown."""
    cur.execute(
        _BLOCK_ROW_SQL + " WHERE cb.block_id = %s " + _BLOCK_ROW_GROUP,
        (str(block_id),),
    )
    row = cur.fetchone()
    return _block_row_from(row) if row else None


def _check_block_enums(audience: Optional[str], tier: Optional[str]) -> None:
    """422 on a value outside mig 180's CHECK sets (allowlist, not denylist)."""
    if audience is not None and audience not in _BLOCK_AUDIENCES:
        raise HTTPException(
            status_code=422,
            detail=f"audience must be one of {list(_BLOCK_AUDIENCES)}",
        )
    if tier is not None and tier not in _BLOCK_TIERS:
        raise HTTPException(
            status_code=422,
            detail=f"tier must be one of {list(_BLOCK_TIERS)}",
        )


# pii-mask: not-applicable — course-block metadata, no learner or customer data
@router.get(
    "/course-blocks",
    summary="List course blocks with ordered members (admin only)",
    response_model=ListCourseBlocksResponse,
)
async def list_course_blocks(
    ctx: AccessContext = Depends(get_ctx),
) -> ListCourseBlocksResponse:
    """Tab 2: all blocks (including inactive — the active flag travels so the
    UI can render retirement instead of silently hiding history).

    Members arrive position-ordered per block. Same admin gate as the policy
    read: the whole config panel is admin-only.
    """
    _check_admin(ctx.email)

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_BLOCK_ROW_SQL + _BLOCK_ROW_GROUP + " ORDER BY cb.block_name")
            rows = cur.fetchall()

    return ListCourseBlocksResponse(
        blocks=[_block_row_from(r) for r in rows],
        audience_options=list(_BLOCK_AUDIENCES),
        tier_options=list(_BLOCK_TIERS),
    )


# pii-mask: not-applicable — course-block metadata, no learner or customer data
@router.post(
    "/course-blocks",
    summary="Create a course block (admin only)",
    response_model=CourseBlockRow,
    status_code=201,
)
async def create_course_block(
    payload: CreateCourseBlockRequest,
    ctx: AccessContext = Depends(get_ctx),
) -> CourseBlockRow:
    """Create an empty block; members are attached via PUT .../members.

    409 on a duplicate name (ON CONFLICT DO NOTHING + no returned row — the
    same never-silently-overwrite shape as POST /course-config/).
    """
    _check_admin(ctx.email)
    _check_block_enums(payload.audience, payload.tier)

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO TrainingAcademy.course_blocks (
                    block_name, description, audience, tier,
                    created_by, last_edited_by
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (block_name) DO NOTHING
                RETURNING block_id
                """,
                (
                    payload.block_name.strip(),
                    payload.description,
                    payload.audience,
                    payload.tier,
                    ctx.email,
                    ctx.email,
                ),
            )
            inserted = cur.fetchone()

            if not inserted:
                raise HTTPException(
                    status_code=409,
                    detail="A block with that name already exists",
                )

            block = _fetch_block_row(cur, inserted[0])
            conn.commit()

    if block is None:  # unreachable: inserted in this transaction
        raise HTTPException(status_code=500, detail="Block row not readable after insert")
    return block


# pii-mask: not-applicable — course-block metadata, no learner or customer data
@router.patch(
    "/course-blocks/{block_id}",
    summary="Update a course block (admin only)",
    response_model=CourseBlockRow,
)
async def update_course_block(
    block_id: uuid.UUID,
    payload: UpdateCourseBlockRequest,
    ctx: AccessContext = Depends(get_ctx),
) -> CourseBlockRow:
    """Edit name/description/audience/tier/active. Only fields the client
    sends change (PATCH semantics). active=false is the retirement path —
    there is no hard DELETE, so the audit trail survives.

    Raises 404 on an unknown id, 409 on a rename that collides, 422 on a
    value outside the mig 180 CHECK sets.
    """
    _check_admin(ctx.email)

    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=422, detail="No fields to update")
    _check_block_enums(changes.get("audience"), changes.get("tier"))
    if "block_name" in changes:
        changes["block_name"] = changes["block_name"].strip()
        if not changes["block_name"]:
            raise HTTPException(status_code=422, detail="block_name cannot be blank")

    # Fixed column map — SET clause is built from these literals only, never
    # from client input.
    column_sql = {
        "block_name": "block_name = %(block_name)s",
        "description": "description = %(description)s",
        "audience": "audience = %(audience)s",
        "tier": "tier = %(tier)s",
        "active": "active = %(active)s",
    }
    set_clauses = [column_sql[field] for field in changes]

    with pg_conn() as conn:
        with conn.cursor() as cur:
            if "block_name" in changes:
                cur.execute(
                    """
                    SELECT 1 FROM TrainingAcademy.course_blocks
                     WHERE block_name = %s AND block_id <> %s
                    """,
                    (changes["block_name"], str(block_id)),
                )
                if cur.fetchone():
                    raise HTTPException(
                        status_code=409,
                        detail="A block with that name already exists",
                    )

            params: dict[str, Any] = {**changes, "block_id": str(block_id), "editor": ctx.email}
            cur.execute(
                f"""
                UPDATE TrainingAcademy.course_blocks
                   SET {", ".join(set_clauses)},
                       last_edited_by = %(editor)s,
                       last_edited_at = NOW()
                 WHERE block_id = %(block_id)s
                RETURNING block_id
                """,
                params,
            )
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Block not found")

            block = _fetch_block_row(cur, block_id)
            conn.commit()

    if block is None:  # unreachable: updated in this transaction
        raise HTTPException(status_code=500, detail="Block row not readable after update")
    return block


# pii-mask: not-applicable — course-block metadata, no learner or customer data
@router.put(
    "/course-blocks/{block_id}/members",
    summary="Replace a block's full membership, ordered (admin only)",
    response_model=CourseBlockRow,
)
async def replace_block_members(
    block_id: uuid.UUID,
    payload: ReplaceBlockMembersRequest,
    ctx: AccessContext = Depends(get_ctx),
) -> CourseBlockRow:
    """Full replacement: positions = list order (1-based), transactional
    delete + insert so a failed save never leaves a half-replaced block.

    Every name is validated against TrainingAcademy.course_config first — the FK
    would enforce it anyway, but the client gets a 400 naming the offending
    courses instead of a raw FK error. Duplicates in the list are a 400 too
    (they would violate the (block_id, course_name) PK).
    """
    _check_admin(ctx.email)

    names = payload.course_names
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise HTTPException(
            status_code=400,
            detail=f"Duplicate course names in list: {dupes}",
        )

    with pg_conn() as conn:
        with conn.cursor() as cur:
            if names:
                cur.execute(
                    "SELECT course_name FROM TrainingAcademy.course_config WHERE course_name = ANY(%s)",
                    (names,),
                )
                known = {r[0] for r in cur.fetchall()}
                missing = sorted(set(names) - known)
                if missing:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Unknown course names (no course_config row): {missing}",
                    )

            # The membership bump IS the block's audit event, and the RETURNING
            # doubles as the 404 probe.
            cur.execute(
                """
                UPDATE TrainingAcademy.course_blocks
                   SET last_edited_by = %s, last_edited_at = NOW()
                 WHERE block_id = %s
                RETURNING block_id
                """,
                (ctx.email, str(block_id)),
            )
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Block not found")

            cur.execute(
                "DELETE FROM TrainingAcademy.block_members WHERE block_id = %s",
                (str(block_id),),
            )
            for position, course_name in enumerate(names, start=1):
                cur.execute(
                    """
                    INSERT INTO TrainingAcademy.block_members (block_id, course_name, position)
                    VALUES (%s, %s, %s)
                    """,
                    (str(block_id), course_name, position),
                )

            block = _fetch_block_row(cur, block_id)
            conn.commit()

    if block is None:  # unreachable: existence proven by the RETURNING above
        raise HTTPException(status_code=500, detail="Block row not readable after replace")
    return block


# ── spec 207: People Movements — people.* feeds + MPLE downloads ─────────────
# Data contract: specs/207-people-substrate/design/people-movements-data.md.
# Reads people.* via the existing pg_conn (voc_academy_reader — column grants
# incl. mobile/personal_email per migration 188). Downloads reuse the worker's
# canonical builders (single source for the MPLE mapping — no second copy).

from src.services.academy_api.models import (  # noqa: E402  (section-local)
    AckResponse,
    GhostRow,
    MovementRow,
    MovementsResponse,
    ReviewCounts,
    ReviewItem,
)

# Registry-active users with no active HR person at all — 'in TrainingAcademy but not
# in the org' (spec-206 semantics: internal transfers keep their MPLE account;
# TTBS vendor accounts excluded). GHOSTS_WHERE is the SINGLE shared definition
# (worker's offboard-delete uses the same fragment) so the review screen and
# the delete file can never disagree.
from src.workers.darwinbox_sync import GHOSTS_WHERE as _GHOSTS_WHERE

_GHOSTS_SQL = f"""
    SELECT r.employee_code, r.name, r.email, r.designation, r.department
    FROM training.user_registry r
    WHERE {_GHOSTS_WHERE}
    ORDER BY r.department NULLS LAST, r.name
"""

_MOVEMENT_SQL = """
    SELECT v.event_id, v.person_id,
           TRIM(v.first_name || ' ' || v.last_name) AS name,
           split_part(v.departments_hierarchy, '|', 1) AS dept,
           regexp_replace(COALESCE(v.designation,''), '\\s*\\([A-Z]+_\\d+\\)$', '') AS designation,
           v.manager_name,
           h.effective_manager_email AS manager_email,
           v.office_city AS city,
           v.emp_id, v.detected_at, v.last_seen_at, v.absent_syncs,
           -- spec 208: internal transfers flow through these views as
           -- scope_change rows — the admin must see they did NOT exit/join
           -- the company, only the FieldSpecialist universe
           v.event_type,
           v.payload->>'direction' AS scope_direction
    FROM {view} v
    LEFT JOIN people.hierarchy_v h ON h.person_id = v.person_id
    ORDER BY v.detected_at DESC
    LIMIT 500
"""


def _movement_rows(conn, view: str) -> list[MovementRow]:
    cur = conn.execute(_MOVEMENT_SQL.format(view=view))
    cols = [d.name for d in cur.description]
    return [MovementRow(**dict(zip(cols, r, strict=True))) for r in cur.fetchall()]


# MPLE users the registry sync skips for a missing employee code (mig 243). They
# never reach training.user_registry, so this is the only place TrainingAcademy names them.
_NO_CODE_SQL = """
SELECT COALESCE(name, mple_user_id),
       email,
       concat_ws(' · ', 'no employee code in MPLE', designation, zone, phone_number,
                 'since ' || to_char(first_seen_at AT TIME ZONE 'Asia/Kolkata', 'DD Mon')),
       mple_user_id
  FROM training.mple_user_no_code
 WHERE COALESCE(email, '') NOT ILIKE '%@mple.ai'  -- vendor accounts, same rule as learner search
 ORDER BY first_seen_at, name
"""


# pii-mask: not-applicable — admin-only People Movements uses _require_people_admin; employee export fields are intentional.
@router.get(
    "/people/movements",
    summary="People Movements — joiner + offboard queues (spec 207 FR-6)",
    response_model=MovementsResponse,
)
def people_movements(ctx: AccessContext = Depends(get_ctx)) -> MovementsResponse:
    _require_people_admin(ctx)
    with pg_conn() as conn:
        gcur = conn.execute(_GHOSTS_SQL)
        gcols = [d.name for d in gcur.description]
        ghosts = [GhostRow(**dict(zip(gcols, row, strict=True))) for row in gcur.fetchall()]
        rcur = conn.execute(
            """SELECT
                 (SELECT count(*) FROM people.employee WHERE resolution = 'unresolved'),
                 (SELECT count(*) FROM people.resolution_conflict WHERE resolved_at IS NULL)"""
        )
        unresolved, open_conflicts = rcur.fetchone()
        items: list[ReviewItem] = []
        icur = conn.execute(
            """SELECT TRIM(first_name || ' ' || last_name), company_email,
                      split_part(departments_hierarchy, '|', 1) || COALESCE(' · ' || office_city, '')
               FROM people.employee WHERE resolution = 'unresolved'
               ORDER BY departments_hierarchy LIMIT 200"""
        )
        items += [ReviewItem(kind="unresolved_identity", who=w, email=e, detail=d) for w, e, d in icur.fetchall()]
        icur = conn.execute(
            """SELECT conflict_type,
                      COALESCE(darwinbox_key, 'dbx:' || darwinbox_employee_id),
                      jsonb_array_length(candidates)::text || ' candidate(s)'
               FROM people.resolution_conflict WHERE resolved_at IS NULL
               ORDER BY conflict_type, darwinbox_employee_id LIMIT 200"""
        )
        items += [ReviewItem(kind="conflict:" + t, who=k, email=k, detail=d) for t, k, d in icur.fetchall()]
        no_code = conn.execute(_NO_CODE_SQL).fetchall()
        items += [ReviewItem(kind="mple_no_employee_code", who=n, email=e, detail=d) for n, e, d, _ in no_code]
        return MovementsResponse(
            joiners=_movement_rows(conn, "people.joiners_v"),
            leavers=_movement_rows(conn, "people.leavers_v"),
            ghosts=ghosts,
            review=ReviewCounts(
                unresolved=unresolved, open_conflicts=open_conflicts, mple_no_code=len(no_code), items=items
            ),
            generated_at=datetime.now(timezone.utc),
        )


def _require_people_admin(ctx: AccessContext) -> None:
    """Entire People Movements surface is ADMIN-ONLY (Mohan, 2026-07-31):
    rbac_admin tier, or the course-config email allowlist, or the internal
    service identity (worker-to-worker)."""
    if ctx.email == "academy-api-internal":
        return
    if ctx.tier == config.TIER_RBAC_ADMIN:
        return
    _check_admin(ctx.email)


def _xlsx_response(kind: str) -> FileResponse:
    """Build the MPLE file via the worker's canonical builder into a temp file."""
    import os as _os
    import tempfile

    from openpyxl import Workbook
    from starlette.background import BackgroundTask

    from src.workers.darwinbox_sync import (
        MPLE_DELETE_HEADERS,
        MPLE_UPLOAD_HEADERS,
        build_mple_rows,
    )

    with pg_conn() as conn:
        rows = build_mple_rows(conn, kind)
    wb = Workbook()
    ws = wb.active
    ws.append(MPLE_DELETE_HEADERS if kind == "offboard-delete" else MPLE_UPLOAD_HEADERS)
    for r in rows:
        ws.append(r)
    tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    wb.save(tmp.name)
    return FileResponse(
        tmp.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=f"mple_{kind}.xlsx",
        background=BackgroundTask(_os.unlink, tmp.name),
    )


# pii-mask: not-applicable — admin-only People Movements uses _require_people_admin; employee export fields are intentional.
@router.get("/people/download/joiners.xlsx", summary="MPLE new-user upload file (spec 207 FR-7)")
def people_download_joiners(ctx: AccessContext = Depends(get_ctx)) -> FileResponse:
    _require_people_admin(ctx)
    return _xlsx_response("joiners")


# pii-mask: not-applicable — admin-only People Movements uses _require_people_admin; employee export fields are intentional.
@router.get("/people/download/offboard-edit.xlsx", summary="MPLE Status=Inactive edit file (spec 207 FR-7)")
def people_download_offboard_edit(ctx: AccessContext = Depends(get_ctx)) -> FileResponse:
    _require_people_admin(ctx)
    return _xlsx_response("offboard-edit")


# pii-mask: not-applicable — admin-only People Movements uses _require_people_admin; employee export fields are intentional.
@router.get("/people/download/offboard-delete.xlsx", summary="MPLE bulk-delete file (spec 207 FR-7)")
def people_download_offboard_delete(ctx: AccessContext = Depends(get_ctx)) -> FileResponse:
    _require_people_admin(ctx)
    return _xlsx_response("offboard-delete")


# pii-mask: not-applicable — admin-only People Movements uses _require_people_admin; employee export fields are intentional.
@router.get("/people/download/enriched.csv", summary="Enriched roster CSV (spec 207 FR-12)")
def people_download_enriched(ctx: AccessContext = Depends(get_ctx)):
    _require_people_admin(ctx)
    import io

    from fastapi.responses import StreamingResponse

    from src.workers.darwinbox_sync import ENRICHED_SQL

    buf = io.StringIO()
    with pg_conn() as conn:
        cur = conn.execute(ENRICHED_SQL)
        w = csv.writer(buf)
        w.writerow([d.name for d in cur.description])
        w.writerows(cur.fetchall())
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=specialist_enriched.csv"},
    )


# pii-mask: not-applicable — admin-only People Movements uses _require_people_admin; employee export fields are intentional.
@router.get("/people/download/ghosts.csv", summary="'In TrainingAcademy, not in the org' list as CSV (2026-08-05)")
def people_download_ghosts(ctx: AccessContext = Depends(get_ctx)):
    """CSV twin of the ghosts panel. These exits predate the people-spine
    bootstrap (2026-08-03), so they never appear in the event-driven offboard
    queue — this list and the Delete .xlsx are their only surfaces."""
    _require_people_admin(ctx)
    import io

    from fastapi.responses import StreamingResponse

    buf = io.StringIO()
    w = csv.writer(buf)
    with pg_conn() as conn:
        cur = conn.execute(_GHOSTS_SQL)
        w.writerow([d.name for d in cur.description])
        w.writerows(cur.fetchall())
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=academy_ghosts.csv"},
    )


# pii-mask: not-applicable — admin-only People Movements uses _require_people_admin; employee export fields are intentional.
@router.get("/people/download/review.csv", summary="Identity review queue — unresolved + open conflicts (spec 207 v2)")
def people_download_review(ctx: AccessContext = Depends(get_ctx)):
    _require_people_admin(ctx)
    import io

    from fastapi.responses import StreamingResponse

    buf = io.StringIO()
    w = csv.writer(buf)
    with pg_conn() as conn:
        w.writerow(["kind", "who", "email", "detail", "candidates_or_confidence"])
        cur = conn.execute(
            """SELECT TRIM(first_name || ' ' || last_name), company_email,
                      departments_hierarchy, resolution
               FROM people.employee WHERE resolution = 'unresolved'
               ORDER BY departments_hierarchy"""
        )
        for name, email, dept, res in cur.fetchall():
            w.writerow(["unresolved_identity", name, email, dept, res])
        cur = conn.execute(
            """SELECT COALESCE(c.darwinbox_key, 'dbx:' || c.darwinbox_employee_id),
                      c.conflict_type, c.candidates, c.detected_at
               FROM people.resolution_conflict c WHERE c.resolved_at IS NULL
               ORDER BY c.conflict_type, c.darwinbox_employee_id"""
        )
        for key, ctype, cands, det in cur.fetchall():
            w.writerow(["conflict:" + ctype, key, "", str(det), json.dumps(cands)])
        for name, email, detail, mple_id in conn.execute(_NO_CODE_SQL).fetchall():
            w.writerow(["mple_no_employee_code", name, email, detail, mple_id])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=identity_review.csv"},
    )


# pii-mask: not-applicable — admin-only People Movements uses _require_people_admin; employee export fields are intentional.
@router.post(
    "/people/movements/{event_id}/ack",
    summary="Ack a movement event (TrainingAcademy consumer; spec 207 FR-6)",
    response_model=AckResponse,
)
def people_ack(event_id: int, ctx: AccessContext = Depends(get_ctx)) -> AckResponse:
    _require_people_admin(ctx)
    with pg_conn() as conn:
        cur = conn.execute(
            "UPDATE people.movement_event SET academy_acked_at = NOW() "
            "WHERE event_id = %s AND academy_acked_at IS NULL "
            "AND event_type IN ('joiner', 'leaver')",
            (event_id,),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="event not found or already acked")
        conn.commit()
    return AckResponse(ok=True)
