"""academy_api Pydantic response models — LLD §1 VERBATIM.

Single home for every v1 SEE wire shape. Frontend TypeScript interfaces
(lld.md §8 / C15) mirror these names; do not rename fields.

Ladder level + validity string literals are LOCKED (prd.md §5 / F23).
Enums are (str, Enum) so Level("expert_certified") and .value both work.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

# --------------------------------------------------------------------------- #
# Locked enums (prd.md §5 ladder; F14/F23 validity)                             #
# --------------------------------------------------------------------------- #


class Level(str, Enum):
    """Certification ladder levels — LOCKED prd.md §5 ruling 2026-07-22 (4-tier per lld.md L3)."""

    EXPERT_CERTIFIED = "expert_certified"
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    NOT_STARTED = "not_started"


class ValidityState(str, Enum):
    """Validity chip states — LOCKED prd.md F14/F23."""

    VALID = "Valid"
    EXPIRING_SOON = "Expiring Soon"
    EXPIRED = "Expired"


# --------------------------------------------------------------------------- #
# lld.md §1.1 — GET /v1/TrainingAcademy/summary                                         #
# --------------------------------------------------------------------------- #


class ModuleBreakdown(BaseModel):
    """Module-type aggregate with exact assignments behind the percentage."""

    module_type: str
    count: int
    assignment_count: int = 0
    completed_count: int = 0
    pct_completed: float
    avg_score: Optional[float] = None
    score_sum: float = 0.0
    score_count: int = 0


class TrainingSummary(BaseModel):
    """Per-course aggregate stats (lld.md §1.1)."""

    training_id: str
    training_name: str
    headcount_assigned: int
    pct_completed: float
    avg_score: Optional[float] = None
    modules: list[ModuleBreakdown] = Field(default_factory=list)


class TrainingLadderSummary(BaseModel):
    """Exact ladder distribution for one course's assignment waves."""

    training_id: str
    training_name: str
    by_ladder: dict[str, int]
    total: int


class DeptSummary(BaseModel):
    """Per-dept aggregate (lld.md §1.1)."""

    dept_code: str
    dept_name: str
    headcount_assigned: int
    enrolled_users: int
    pct_adopted: float
    pct_completed: float
    pct_compliant: Optional[float] = None  # mandatory only; null if none


class DepartmentCoverage(BaseModel):
    """Department mapping coverage for the strict active cohort."""

    known: int
    unknown: int
    total: int
    pct_known: float


class TrainingManagerOption(BaseModel):
    """One live manager filter option for S2."""

    email: str
    name: str


class TrainingFilterOptions(BaseModel):
    """Live S2 cohort filters. Values are source-backed, never hard-coded."""

    departments: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    hubs: list[str] = Field(default_factory=list)
    managers: list[TrainingManagerOption] = Field(default_factory=list)


class CoursesCoveredBucket(BaseModel):
    course_count: int
    learners: int


class DeliveryPeriod(BaseModel):
    period_start: date
    unique_people_trained: int
    courses_delivered: int


class OrgKPI(BaseModel):
    """Org-wide summary snapshot (lld.md §1.1)."""

    course_takeups: Optional[int] = None
    courses_covered: Optional[list[CoursesCoveredBucket]] = None
    delivery_monthly: Optional[list[DeliveryPeriod]] = None
    delivery_weekly: Optional[list[DeliveryPeriod]] = None
    last_synced_at: datetime
    headcount_assigned: int
    enrolled_users: int
    learners_adopted: int
    learners_completed: int
    learners_completed_all: int
    learners_doing: int
    learners_not_started: int
    pct_adopted: float
    pct_completed: float
    avg_completion_pct: float
    avg_score: Optional[float] = None
    median_time_spent_seconds_org: Optional[int] = None
    department_coverage: DepartmentCoverage
    by_ladder: dict[str, int]
    by_training: list[TrainingSummary] = Field(default_factory=list)
    by_module_type: list[ModuleBreakdown] = Field(default_factory=list)
    ladder_by_training: list[TrainingLadderSummary] = Field(default_factory=list)
    by_dept: list[DeptSummary] = Field(default_factory=list)
    filter_options: TrainingFilterOptions = Field(default_factory=TrainingFilterOptions)


# --------------------------------------------------------------------------- #
# lld.md §1.2 — GET /v1/TrainingAcademy/trainings                                       #
# --------------------------------------------------------------------------- #


class TrainingModuleRow(BaseModel):
    """One real curriculum module within a selected course."""

    module_name: str
    module_type: str
    assignment_count: int
    completed_count: int
    pct_completed: float
    avg_score: Optional[float] = None


class TrainingDepartmentBreakdown(BaseModel):
    """One department's assigned-cohort funnel for a selected course."""

    department: str
    headcount_assigned: int
    headcount_adopted: int
    headcount_completed: int
    pct_adopted: float
    pct_completed: float
    attribution_exact_count: int
    attribution_total_count: int
    attribution_coverage_pct: float


class TrainingListItem(BaseModel):
    """One course in the explorer list (lld.md §1.2)."""

    training_id: str
    training_name: str
    # NEEDS_LIVE_WIRE: no versioned course-config fields exist for these yet.
    category: Optional[str] = None
    audience: list[str] = Field(default_factory=list)
    module_count: int
    headcount_assigned: int
    headcount_adopted: int
    headcount_completed: int
    headcount_certified: int
    pct_adopted: float
    pct_completed: float
    pct_certified: float
    avg_score: Optional[float] = None
    ladder_counts: dict[str, int]
    median_days: Optional[float] = None
    modules: list[ModuleBreakdown] = Field(default_factory=list)


class TrainingListResponse(BaseModel):
    """List of all courses (lld.md §1.2)."""

    last_synced_at: datetime
    trainings: list[TrainingListItem] = Field(default_factory=list)
    filter_options: TrainingFilterOptions = Field(default_factory=TrainingFilterOptions)


# --------------------------------------------------------------------------- #
# lld.md §1.3 — GET /v1/TrainingAcademy/trainings/{training_id}                         #
# --------------------------------------------------------------------------- #


class LadderTrend(BaseModel):
    """Per-ladder-level time-series snapshot (lld.md §1.3)."""

    period_date: date
    ladder_level: str
    headcount: int
    pct_of_assigned: float


class DaysToLevelDistribution(BaseModel):
    """Histogram of days from assignment → ladder level (lld.md §1.3)."""

    ladder_level: str
    from_level: str
    to_level: str
    sample_size: int
    median_days: Optional[float] = None
    p90_days: Optional[float] = None
    p95_days: Optional[float] = None


class TrickleDownDistribution(BaseModel):
    """Assignment → Completed-or-better velocity for current course waves."""

    sample_size: int = 0
    median_days: Optional[float] = None
    p90_days: Optional[float] = None


class MonthlybucketRow(BaseModel):
    """Monthly bucket: % per ladder level (lld.md §1.3). Name mirrors LLD."""

    month_date: date
    ladder_level: str
    pct_of_month: float
    mom_delta_pct_points: Optional[float] = None


class TrainingDetailResponse(BaseModel):
    """Full course detail (lld.md §1.3)."""

    training_id: str
    training_name: str
    module_count: int
    headcount_assigned: int
    headcount_adopted: int
    headcount_completed: int
    headcount_certified: int
    pct_adopted: float
    pct_completed: float
    avg_score: Optional[float] = None
    modules: list[ModuleBreakdown] = Field(default_factory=list)
    module_rows: list[TrainingModuleRow] = Field(default_factory=list)
    department_breakdown: list[TrainingDepartmentBreakdown] = Field(default_factory=list)
    ladder_counts: dict[str, int] = Field(default_factory=dict)
    ladder_trends: list[LadderTrend] = Field(default_factory=list)
    days_to_level: list[DaysToLevelDistribution] = Field(default_factory=list)
    trickle_down: TrickleDownDistribution = Field(default_factory=TrickleDownDistribution)
    monthly_buckets: list[MonthlybucketRow] = Field(default_factory=list)
    module_funnel: list[dict[str, Any]] = Field(default_factory=list)
    score_bands: dict[str, Any] = Field(default_factory=dict)
    certification_split: dict[str, int] = Field(default_factory=dict)
    last_synced_at: datetime


class TrainingLearnerRow(BaseModel):
    """One learner's latest assignment wave on a selected course."""

    employee_code: str
    learner_name: str
    department: str
    hub_name: Optional[str] = None
    ladder_level: Level
    assigned_at: datetime
    completed_at: Optional[datetime] = None  # NULL until all content modules complete
    completion_pct: float
    avg_score: Optional[float] = None  # avg latest-assessment score ratio ×100
    attempts: Optional[int] = None  # max attempts across assessments


class TrainingLearnersResponse(BaseModel):
    """Per-learner roster for one course (Course.tsx learner table)."""

    last_synced_at: datetime
    rows: list[TrainingLearnerRow] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# lld.md §1.4 — GET /v1/TrainingAcademy/departments/{dept_code}/agents                  #
# --------------------------------------------------------------------------- #


class AgentCourseLadder(BaseModel):
    """One assignment-wave ladder outcome shown in the department drill-down."""

    training_id: str
    training_name: str
    assigned_at: datetime
    ladder_level: Level


class AgentDrillDownRow(BaseModel):
    """One agent in a department (lld.md §1.4)."""

    employee_code: str
    name: str
    designation: str
    doj: Optional[date] = None
    location: Optional[str] = None
    reporting_manager: Optional[str] = None
    completion_pct: float
    courses_completed: int
    courses_assigned: int
    modules_done: int
    modules_total: int
    has_activity: bool
    certifications_held: int
    course_ladder: list[AgentCourseLadder] = Field(default_factory=list)
    ladder_counts: dict[str, int] = Field(default_factory=dict)
    avg_assessment_score: Optional[float] = None
    attempts_total: Optional[int] = None
    photo_url: Optional[str] = None


class DeptDrillDownResponse(BaseModel):
    """All agents in a dept (lld.md §1.4)."""

    dept_code: str
    dept_name: str
    agents: list[AgentDrillDownRow] = Field(default_factory=list)
    headcount_active: int
    pct_completed: float
    department_coverage_known: int
    department_coverage_total: int
    department_coverage_pct: float
    last_synced_at: datetime


# --------------------------------------------------------------------------- #
# lld.md §1.5 — GET /v1/TrainingAcademy/learners?q=                                     #
# --------------------------------------------------------------------------- #


class LearnerSearchResult(BaseModel):
    """One search result (lld.md §1.5)."""

    employee_code: str
    name: str
    dept: str
    designation: str
    completion_pct: float
    courses_assigned: int = 0
    hub_name: Optional[str] = None
    city: Optional[str] = None  # canonical city (Bengaluru | Noida | ...)
    reporting_manager: Optional[str] = None  # FieldSpecialist name from specialist.master
    specialist_status: Optional[str] = None  # 'active' | 'leaver' | ...
    collection_type: Optional[str] = None  # 'At-Home' | 'In-Clinic' | 'Camps' | 'ServiceHub'


class LearnerSearchResponse(BaseModel):
    """Search results top 20 (lld.md §1.5)."""

    query: str
    results: list[LearnerSearchResult] = Field(default_factory=list)
    last_synced_at: datetime


# --------------------------------------------------------------------------- #
# lld.md §1.6 — GET /v1/TrainingAcademy/learner/{employee_code}                         #
# --------------------------------------------------------------------------- #


class ScoreDetail(BaseModel):
    """Per-module score detail (lld.md §1.6)."""

    module_name: str
    module_type: str
    score: Optional[float] = None
    max_score: Optional[float] = None
    attempts: Optional[int] = None
    time_spent_seconds: Optional[int] = None
    max_attempts: Optional[int] = None
    completed_at: Optional[datetime] = None
    completed: bool = False


class CourseEnrollment(BaseModel):
    """One learner's progression in one course (lld.md §1.6)."""

    training_id: str
    training_name: str
    module_count: int
    ladder_level: str
    validity_state: str
    validity_expires_at: Optional[date] = None
    assigned_at: datetime
    due_date: Optional[date] = None
    completed_at: Optional[datetime] = None
    completion_pct: float
    avg_score: Optional[float] = None
    attempts: Optional[int] = None
    median_time_spent_seconds: Optional[int] = None
    days_overdue: Optional[int] = None
    scores: list[ScoreDetail] = Field(default_factory=list)


class LearnerProfileResponse(BaseModel):
    """Full learner profile hub payload (lld.md §1.6)."""

    employee_code: str
    specialist_id: Optional[int] = None
    name: str
    designation: str
    dept: str
    doj: Optional[date] = None
    phone: Optional[str] = None  # Internal staff contact; visible to authenticated TrainingAcademy users
    email: Optional[str] = None  # Internal staff contact; visible to authenticated TrainingAcademy users
    location: Optional[str] = None
    reporting_manager: Optional[str] = None
    hub_name: Optional[str] = None
    city_code: Optional[str] = None
    # FieldSpecialist operational identity (specialist.master joins, 2026-07-29):
    specialist_phone: Optional[str] = None  # Internal staff contact (em.mobile_number)
    shift_name: Optional[str] = None  # 'Morning' | 'Evening' | 'Night' | 'Split'
    specialist_status: Optional[str] = None  # 'active' | 'leaver' | ...
    leaver_date: Optional[date] = None
    hmo_name: Optional[str] = None  # Hub Manager, live hubs.hmo_specialist_id pointer
    hmo_emp_id: Optional[str] = None
    # Behavioral collection mode (specialist.collection_type_30d, mig 185):
    collection_type: Optional[str] = None  # 'At-Home' | 'In-Clinic' | 'Camps' | 'ServiceHub'
    draws_at_home: Optional[int] = None
    draws_in_clinic: Optional[int] = None
    draws_camps: Optional[int] = None
    draws_occ: Optional[int] = None
    photo_url: Optional[str] = None
    completion_pct: float
    enrollments_completed: list[CourseEnrollment] = Field(default_factory=list)
    enrollments_in_progress: list[CourseEnrollment] = Field(default_factory=list)
    enrollments_not_started: list[CourseEnrollment] = Field(default_factory=list)
    enrollment_history: list[CourseEnrollment] = Field(default_factory=list)
    last_synced_at: datetime


# --------------------------------------------------------------------------- #
# lld.md §1.7 — GET /v1/TrainingAcademy/me                                              #
# --------------------------------------------------------------------------- #


class PendingNudge(BaseModel):
    """v1.1 placeholder only — always null/empty in v1 SEE (lld.md §1.7)."""

    nudge_id: str
    course_name: str
    due_date: date
    status: str


class MeResponse(BaseModel):
    """Caller's own profile (lld.md §1.7).

    define-errors-out-of-existence: email not in user_registry →
    profile_linked=False + profile=None (HTTP 200), never 404.
    """

    profile_linked: bool
    profile: Optional[LearnerProfileResponse] = None
    nudges: Optional[list[PendingNudge]] = None  # always null in v1
    # null when linked; true when queued/sent; false when enqueue or retries failed.
    link_notification_queued: Optional[bool] = None
    last_synced_at: datetime


# --------------------------------------------------------------------------- #
# lld.md §1.8 — GET /v1/TrainingAcademy/my-team                                         #
# --------------------------------------------------------------------------- #


class DirectReportSummary(BaseModel):
    """One direct report (lld.md §1.8)."""

    employee_code: str
    name: str
    designation: str
    photo_url: Optional[str] = None
    completion_pct: float
    courses_assigned: int
    courses_completed: int
    courses_overdue: int
    max_days_overdue: Optional[int] = None
    last_nudge_sent_at: Optional[datetime] = None
    avg_assessment_score: Optional[float] = None
    # Course counts per rung, KEYED by rung id — never a positional array.
    # Always carries all four rungs, zero-filled, and sums to courses_assigned.
    # Feeds the S7 My Team ladder-mix stack bar.
    #
    # This was list[int] "in fixed order" until 2026-07-27. The client read it
    # against the retired 5-tier order, so index 1 meant 'completed' on the
    # server and 'Distinction' in the UI — a silent re-grade that no test could
    # see, because both ends type-checked as an array of numbers.
    ladder_counts: dict[str, int]


class AssignmentAttributionCoverage(BaseModel):
    """Honest assignment-time organisation-history coverage for returned waves."""

    assignment_waves: int = 0
    department_exact: int = 0
    department_pct_exact: Optional[float] = None
    designation_exact: int = 0
    designation_pct_exact: Optional[float] = None
    location_exact: int = 0
    location_pct_exact: Optional[float] = None
    manager_exact: int = 0
    manager_pct_exact: Optional[float] = None


class MyTeamResponse(BaseModel):
    """Manager's team cockpit (lld.md §1.8).

    define-errors-out-of-existence: zero reports → count=0 + empty list
    (HTTP 200), never 404.
    """

    manager_name: str
    direct_reports_count: int
    team_completion_pct: float
    team_compliance_pct: Optional[float] = None
    assignment_attribution: AssignmentAttributionCoverage = Field(default_factory=AssignmentAttributionCoverage)
    reports: list[DirectReportSummary] = Field(default_factory=list)
    last_synced_at: datetime


class TeamListItem(BaseModel):
    """One (manager, city) team available to the current user (for team-switcher tmPick)."""

    manager_email: str
    manager_name: str
    city: str
    direct_reports_count: int


class AllTeamsListResponse(BaseModel):
    """List of all teams the current user can view.

    Admin users see all (manager, city) teams; regular managers see only their own.
    Ordered by city, then manager name for consistent UI ordering.
    """

    teams: list[TeamListItem] = Field(default_factory=list)
    current_manager_email: Optional[str] = None


# --------------------------------------------------------------------------- #
# lld.md §1.9 — GET /v1/TrainingAcademy/capability                                      #
# --------------------------------------------------------------------------- #


class CapabilityLearner(BaseModel):
    """One learner on the shortlist (lld.md §1.9)."""

    employee_code: str
    name: str
    dept: str
    designation: str
    location: Optional[str] = None
    reporting_manager: Optional[str] = None
    avg_assessment_score: Optional[float] = None
    ladder_level: str
    validity_state: str
    completed_at: Optional[datetime] = None
    validity_expires_at: Optional[date] = None


class CapabilityShortlistResponse(BaseModel):
    """Shortlist results (lld.md §1.9)."""

    course: str
    level: str
    filters_applied: dict[str, Any] = Field(default_factory=dict)
    results: list[CapabilityLearner] = Field(default_factory=list)
    count: int
    assignment_attribution: AssignmentAttributionCoverage = Field(default_factory=AssignmentAttributionCoverage)
    last_synced_at: datetime


# --------------------------------------------------------------------------- #
# lld.md §1.10 — GET /v1/TrainingAcademy/followups                                      #
# --------------------------------------------------------------------------- #


class FollowupIndividual(BaseModel):
    """One overdue learner (lld.md §1.10)."""

    employee_code: str
    name: str
    dept: str
    designation: str
    location: Optional[str] = None
    reporting_manager: Optional[str] = None
    training_name: str
    assigned_at: datetime
    due_at: date
    days_overdue: int
    ladder_level: str


class FollowupLocationRollup(BaseModel):
    """Rollup by location (lld.md §1.10)."""

    location: str
    overdue_count: int


class FollowupManagerRollup(BaseModel):
    """Rollup by manager (lld.md §1.10)."""

    manager_name: str
    overdue_count: int


class FollowupsResponse(BaseModel):
    """Follow-up list with due-window configuration coverage (lld.md §1.10)."""

    course: Optional[str] = None
    group_by: Optional[str] = None
    configuration_complete: bool
    configured_course_count: int
    assigned_course_count: int
    unconfigured_courses: list[str] = Field(default_factory=list)
    individuals: list[FollowupIndividual] = Field(default_factory=list)
    location_rollups: Optional[list[FollowupLocationRollup]] = None
    manager_rollups: Optional[list[FollowupManagerRollup]] = None
    assignment_attribution: AssignmentAttributionCoverage = Field(default_factory=AssignmentAttributionCoverage)
    last_synced_at: datetime


# --------------------------------------------------------------------------- #
# lld.md §1.11 — GET /v1/TrainingAcademy/audit-export                                   #
# --------------------------------------------------------------------------- #


class AuditExportRow(BaseModel):
    """One row of audit evidence (lld.md §1.11)."""

    employee_code: str
    name: str
    designation: str
    dept: str
    course: str
    ladder_level: str
    assigned_at: date
    completed_at: Optional[date] = None
    validity_expires_at: Optional[date] = None
    assessments_passed: bool
    avg_score: Optional[float] = None


class AuditExportResponse(BaseModel):
    """CSV-ready audit export (lld.md §1.11)."""

    scope: str
    rows: list[AuditExportRow] = Field(default_factory=list)
    generated_at: datetime
    last_synced_at: datetime
    assignment_attribution: AssignmentAttributionCoverage = Field(default_factory=AssignmentAttributionCoverage)
    csv_download_url: Optional[str] = None


# --------------------------------------------------------------------------- #
# lld.md §1.12 — POST /v1/TrainingAcademy/learner-photo                                 #
# --------------------------------------------------------------------------- #


class PhotoUploadRequest(BaseModel):
    """Upload a learner's photo (lld.md §1.12)."""

    employee_code: str
    photo_data: str  # base64
    content_type: str  # image/jpeg | image/png


class PhotoUploadResponse(BaseModel):
    """Upload result (lld.md §1.12)."""

    photo_url: str
    uploaded_at: datetime


# --------------------------------------------------------------------------- #
# lld.md §1.13 — GET /v1/TrainingAcademy/legend                                         #
# --------------------------------------------------------------------------- #


class LadderLevelLegendItem(BaseModel):
    """One ladder level definition (lld.md §1.13)."""

    level: str
    color: str
    description: str
    sort_order: int


class LegendResponse(BaseModel):
    """Legend config generated from C5 constants (lld.md §1.13)."""

    levels: list[LadderLevelLegendItem]
    thresholds: dict[str, int]
    validity_expiring_window_days: int


class SyncStatus(BaseModel):
    """GET /v1/TrainingAcademy/sync-status — freshness state for UI watermark label (LLD §F1).

    last_synced_at: ISO UTC timestamp of the 5-gate-filtered successful full-scope
                    module-detail sync. Fail-closed: always set (never null).
    users_expected: total users targeted in latest completed sync_run row.
    users_succeeded: count of users where sync succeeded (from latest sync_run).
    users_not_found: count of users unable to resolve (from latest sync_run).
    partial: boolean; True when users_succeeded < users_expected.
    """

    last_synced_at: str  # ISO UTC format, e.g. "2026-07-22T05:04:11Z"
    users_expected: int
    users_succeeded: int
    users_not_found: int
    partial: bool


class DigestReleaseResponse(BaseModel):
    """Accepted admin-triggered digest release (work runs after HTTP 202)."""

    request_id: str
    status: str = "queued"


# --------------------------------------------------------------------------- #
# F20 — GET /v1/TrainingAcademy/manager-pivot (LLD §2)                               #
# --------------------------------------------------------------------------- #


class ManagerPivotRowModel(BaseModel):
    """One manager's team compliance summary (LLD §2.3)."""

    manager_email: str
    manager_name: str
    team_size: int  # active learners in this manager's direct reports
    complete_pct: float  # [0.0, 100.0], mandatory courses only
    overdue_count: int  # count of learners with ≥1 overdue mandatory course
    last_nudge_sent_at: Optional[datetime] = None  # most recent nudge timestamp for this team


class ManagerPivotResponse(BaseModel):
    """Manager compliance pivot (worst-first ranking) (LLD §2.3)."""

    managers: list[ManagerPivotRowModel] = Field(default_factory=list)
    as_of: datetime  # last_synced_at from training.mple_module_event
    total_learners: int = Field(description="Total active learners across all managers")


class ComplianceCellModel(BaseModel):
    """One (manager, course) cell of the compliance report (C5f Amendment A2).

    Carries all three rates. Completion alone cannot separate "started but
    unfinished" from "never opened it", and carries no deadline pressure.
    """

    course_name: str
    assigned: int
    completed: int
    pending: int
    completion_pct: float  # [0.0, 100.0]
    not_started_pct: float  # learners with zero activity on this course
    overdue_pct: float  # not complete and past assigned_at + completion_window_days


class ComplianceTeamRowModel(BaseModel):
    """One manager team at dept → city → manager grain (C5f Amendment A1)."""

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
    courses: list[ComplianceCellModel] = Field(default_factory=list)


class ComplianceReportResponse(BaseModel):
    """Weekly/monthly manager-accountability compliance report (C5f Amendment A).

    ``needs_intervention`` and ``meeting_the_bar`` are gated at ``benchmark``:
    below it ranks by pending headcount, at-or-above by team size. The gate is
    exclusive, so no manager appears in both.
    """

    report_type: str  # 'weekly' | 'monthly'
    period_start: date
    period_end: date
    courses_in_scope: list[str] = Field(default_factory=list)
    assigned: int
    completed: int
    pending: int
    overall_completion_pct: float
    benchmark: float  # 95.0
    benchmark_met: bool
    released_at: Optional[datetime] = None  # earliest training_published_at in scope
    due_on: Optional[date] = None  # latest assigned_at + completion_window_days
    needs_intervention: list[ComplianceTeamRowModel] = Field(default_factory=list)
    meeting_the_bar: list[ComplianceTeamRowModel] = Field(default_factory=list)
    teams: list[ComplianceTeamRowModel] = Field(default_factory=list)
    excluded_learner_count: int = Field(
        description="Learners on roll with no reporting manager. Excluded from every "
        "percentage and ranking, and stated on the card — never silently dropped."
    )
    courses_missing_window: list[str] = Field(
        default_factory=list,
        description="Courses with no completion_window_days configured. Their overdue % "
        "reads 0.0 and is NOT measurable — the card must say so rather than imply "
        "nothing is late. Empty is the healthy state.",
    )
    as_of: Optional[datetime] = None


# --------------------------------------------------------------------------- #
# F25  POST /v1/TrainingAcademy/trainer-feedback — Trainer feedback (v1.2 WRITE)      #
# --------------------------------------------------------------------------- #


class TrainerFeedbackRequest(BaseModel):
    """POST /v1/TrainingAcademy/trainer-feedback request body (F25)."""

    specialist_id: int = Field(description="Learner (rater) specialist_id")
    trainer_id: int = Field(description="Trainer (rated) specialist_id")
    course_name: str = Field(description="Course name (must exist in course_config)")
    assigned_at: datetime = Field(description="Assignment wave key (when training was assigned)")
    rating: int = Field(ge=1, le=5, description="Rating 1–5")
    feedback_text: Optional[str] = Field(default=None, max_length=2000, description="Optional feedback narrative")


class TrainerFeedbackResponse(BaseModel):
    """POST /v1/TrainingAcademy/trainer-feedback response (F25, anonymous to trainer).

    INTENTIONALLY MINIMAL to preserve anonymity: trainer-facing reads (F24 profile,
    trainer-feedback list) MUST NEVER expose which learner gave which rating.
    Ratings are attributed to "L&D admin" in UI.

    Response omits: specialist_id (learner), trainer_id, course_name, assigned_at,
    rating (all part of the upsert key but never returned).
    """

    feedback_id: int = Field(description="Stored feedback_id (primary key)")
    submitted_at: datetime = Field(description="Submission timestamp (server time)")
    status: str = Field(description="'created' for new, 'updated' for re-submission of same key")


# --------------------------------------------------------------------------- #
# F24 GET /v1/TrainingAcademy/trainers/{id} — Trainer profile (v1.2 READ)             #
# --------------------------------------------------------------------------- #


class TrainerProfileResponse(BaseModel):
    """GET /v1/TrainingAcademy/trainers/{specialist_id} profile response (F24).

    DERIVED fields (rating_aggregate, candidates_trained) computed from
    trainer_feedback at response time, never uploaded.
    """

    specialist_id: int = Field(description="Trainer's specialist_id (primary key)")
    name_full: str = Field(description="Trainer's full name")
    specialisation: Optional[str] = Field(default=None, description="Trainer's specialisation")
    courses_facilitated: list[str] = Field(default_factory=list, description="List of course names trained")
    rating_aggregate: Optional[float] = Field(
        default=None, description="Average rating from trainer_feedback (DERIVED)"
    )
    candidates_trained: Optional[int] = Field(
        default=None, description="Distinct learner count from trainer_feedback (DERIVED)"
    )


# --------------------------------------------------------------------------- #
# C6 GET /v1/TrainingAcademy/course-config/ — List course policies (admin read)      #
# --------------------------------------------------------------------------- #


class CoursePolicyRow(BaseModel):
    """Single course policy row from TrainingAcademy.course_config (Tab 1)."""

    course_name: str = Field(description="Course name (Mple canonical)")
    completion_window_days: int = Field(description="Days from assignment to due date")
    validity_months: Optional[int] = Field(default=None, description="Recertification window; null = permanent")
    tier: str = Field(description="'Mandatory' | 'Specialised' | 'Mastery'")
    dept_mandatory: list[str] = Field(default_factory=list, description="Departments for which mandatory; [] = none")
    role_mandatory: list[str] = Field(
        default_factory=list, description="Roles for which mandatory (specialist, RUNNER, CONNECTOR)"
    )
    last_edited_by: str = Field(description="Email of last editor (audit trail)")
    last_edited_at: datetime = Field(description="Timestamp of last edit (audit trail)")


class ListCourseConfigResponse(BaseModel):
    """GET /v1/TrainingAcademy/course-config/ response (list + dropdown options)."""

    courses: list[CoursePolicyRow] = Field(description="All 16 courses with current policies")
    role_options: list[str] = Field(
        default_factory=lambda: ["specialist", "RUNNER", "CONNECTOR"], description="Named roles for checkboxes"
    )
    tier_options: list[str] = Field(
        default_factory=lambda: ["Mandatory", "Specialised", "Mastery"], description="Tier options for dropdown"
    )
    dept_options: list[str] = Field(
        default_factory=list, description="Department options (NEEDS_LIVE_WIRE from Mple enum)"
    )


# --------------------------------------------------------------------------- #
# C6 PUT /v1/TrainingAcademy/course-config/{course_name} — Update policy (admin)     #
# --------------------------------------------------------------------------- #


class UpdateCoursePolicyRequest(BaseModel):
    """PUT /v1/TrainingAcademy/course-config/{course_name} request body."""

    completion_window_days: int = Field(ge=1, le=365, description="Days from assignment to due date")
    validity_months: Optional[int] = Field(default=None, ge=1, description="Recertification window; null = permanent")
    tier: Literal["Mandatory", "Specialised", "Mastery"] = Field(description="Course tier")
    dept_mandatory: list[str] = Field(default_factory=list, description="Departments for which mandatory; [] = none")
    role_mandatory: list[Literal["specialist", "RUNNER", "CONNECTOR"]] = Field(
        default_factory=list, description="Roles for which mandatory (specialist, RUNNER, CONNECTOR)"
    )


class CreateCoursePolicyRequest(BaseModel):
    """POST /v1/TrainingAcademy/course-config/ request body.

    Same policy fields as the update path plus the course name, which the update
    path takes from the URL. Used to configure a course that Mple has assigned to
    live learners but which has no policy row — before this existed, such a course
    could only be seeded by migration.
    """

    course_name: str = Field(description="Course name (PK); must exist in Mple's current curriculum")
    completion_window_days: int = Field(
        ge=1,
        le=365,
        description="Days from assignment to due date. Drives the compliance "
        "report's overdue metric, so it is a decision, never a default.",
    )
    validity_months: Optional[int] = Field(default=None, ge=1, description="Recertification window; null = permanent")
    tier: Literal["Mandatory", "Specialised", "Mastery"] = "Specialised"
    dept_mandatory: list[str] = Field(default_factory=list, description="Departments for which mandatory; [] = none")
    role_mandatory: list[Literal["specialist", "RUNNER", "CONNECTOR"]] = Field(
        default_factory=list, description="Roles for which mandatory; [] = none"
    )


class UnconfiguredCourseRow(BaseModel):
    """One course Mple assigns to live learners with no course_config row."""

    course_name: str
    learner_count: int = Field(description="Distinct live learners currently assigned")
    first_assigned_on: Optional[date] = Field(
        default=None, description="Earliest assignment; how long it has gone unmeasured"
    )


class UnconfiguredCoursesResponse(BaseModel):
    """GET /v1/TrainingAcademy/course-config/unconfigured response.

    Empty list is the healthy state: every course a learner carries has a policy.
    """

    courses: list[UnconfiguredCourseRow] = Field(default_factory=list)


class UpdateCoursePolicyResponse(BaseModel):
    """PUT /v1/TrainingAcademy/course-config/{course_name} response (updated row, all columns)."""

    course_name: str = Field(description="Course name (PK, immutable)")
    completion_window_days: int = Field(description="Days from assignment to due date")
    validity_months: Optional[int] = Field(default=None, description="Recertification window; null = permanent")
    tier: str = Field(description="'Mandatory' | 'Specialised' | 'Mastery'")
    dept_mandatory: list[str] = Field(default_factory=list, description="Departments for which mandatory; [] = none")
    role_mandatory: list[str] = Field(
        default_factory=list, description="Roles for which mandatory (specialist, RUNNER, CONNECTOR)"
    )
    last_edited_by: str = Field(description="Email of editor (mig 178 audit trail)")
    last_edited_at: datetime = Field(description="Timestamp of edit (mig 178 audit trail)")


# --------------------------------------------------------------------------- #
# C6 Tab 2 — /v1/TrainingAcademy/course-blocks (mig 180 course_blocks/block_members) #
# --------------------------------------------------------------------------- #


class BlockMemberRow(BaseModel):
    """One course inside a block, in block order (TrainingAcademy.block_members)."""

    course_name: str = Field(description="Course name (FK to TrainingAcademy.course_config)")
    position: int = Field(description="1-based order within the block (UNIQUE per block)")


class CourseBlockRow(BaseModel):
    """Single block from TrainingAcademy.course_blocks with its ordered members."""

    block_id: str = Field(description="Block UUID (PK, server-generated)")
    block_name: str = Field(description="Block name (UNIQUE, admin-authored)")
    description: Optional[str] = Field(default=None, description="Free-text description")
    audience: str = Field(description="'At-home' | 'ServiceHub' | 'Both'")
    tier: str = Field(description="'Mandatory' | 'Specialised' | 'Mastery'")
    active: bool = Field(description="Soft-delete flag; inactive blocks stay auditable")
    created_by: str = Field(description="Email of creator (audit trail)")
    created_at: datetime = Field(description="Creation timestamp (audit trail)")
    last_edited_by: str = Field(description="Email of last editor (audit trail)")
    last_edited_at: datetime = Field(description="Timestamp of last edit (audit trail)")
    members: list[BlockMemberRow] = Field(default_factory=list, description="Member courses ordered by position")


class ListCourseBlocksResponse(BaseModel):
    """GET /v1/TrainingAcademy/course-blocks response (blocks + dropdown options)."""

    blocks: list[CourseBlockRow] = Field(default_factory=list, description="All blocks incl. inactive")
    audience_options: list[str] = Field(
        default_factory=lambda: ["At-home", "ServiceHub", "Both"], description="Audience options for dropdown"
    )
    tier_options: list[str] = Field(
        default_factory=lambda: ["Mandatory", "Specialised", "Mastery"], description="Tier options for dropdown"
    )


class CreateCourseBlockRequest(BaseModel):
    """POST /v1/TrainingAcademy/course-blocks request body."""

    block_name: str = Field(min_length=1, max_length=200, description="Block name (UNIQUE)")
    description: Optional[str] = Field(default=None, description="Free-text description")
    audience: str = Field(description="'At-home' | 'ServiceHub' | 'Both'")
    tier: str = Field(description="'Mandatory' | 'Specialised' | 'Mastery'")


class UpdateCourseBlockRequest(BaseModel):
    """PATCH /v1/TrainingAcademy/course-blocks/{block_id} request body.

    All fields optional — only fields the client sends are updated
    (exclude_unset semantics). Deactivation is active=false; there is no hard
    DELETE endpoint, by design (blocks are actively managed by admins and
    the audit trail must survive retirement).
    """

    block_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = Field(default=None)
    audience: Optional[str] = Field(default=None, description="'At-home' | 'ServiceHub' | 'Both'")
    tier: Optional[str] = Field(default=None, description="'Mandatory' | 'Specialised' | 'Mastery'")
    active: Optional[bool] = Field(default=None, description="false = soft-delete")


class ReplaceBlockMembersRequest(BaseModel):
    """PUT /v1/TrainingAcademy/course-blocks/{block_id}/members request body.

    Full replacement: positions are the list order (1-based). Every name must
    exist in TrainingAcademy.course_config — validated server-side so the client gets
    the offending names back, not a raw FK error.
    """

    course_names: list[str] = Field(default_factory=list, description="Ordered member course names")


__all__ = [
    "Level",
    "ValidityState",
    "TrainingSummary",
    "TrainingLadderSummary",
    "DeptSummary",
    "DepartmentCoverage",
    "OrgKPI",
    "ModuleBreakdown",
    "TrainingManagerOption",
    "TrainingFilterOptions",
    "TrainingModuleRow",
    "TrainingDepartmentBreakdown",
    "TrainingListItem",
    "TrainingListResponse",
    "LadderTrend",
    "DaysToLevelDistribution",
    "TrickleDownDistribution",
    "MonthlybucketRow",
    "TrainingDetailResponse",
    "TrainingLearnerRow",
    "TrainingLearnersResponse",
    "AgentCourseLadder",
    "AgentDrillDownRow",
    "DeptDrillDownResponse",
    "LearnerSearchResult",
    "LearnerSearchResponse",
    "ScoreDetail",
    "CourseEnrollment",
    "LearnerProfileResponse",
    "PendingNudge",
    "MeResponse",
    "DirectReportSummary",
    "AssignmentAttributionCoverage",
    "MyTeamResponse",
    "CapabilityLearner",
    "CapabilityShortlistResponse",
    "FollowupIndividual",
    "FollowupLocationRollup",
    "FollowupManagerRollup",
    "FollowupsResponse",
    "AuditExportRow",
    "AuditExportResponse",
    "PhotoUploadRequest",
    "PhotoUploadResponse",
    "LadderLevelLegendItem",
    "LegendResponse",
    "DigestReleaseResponse",
    "ManagerPivotRowModel",
    "ManagerPivotResponse",
    "ComplianceCellModel",
    "ComplianceTeamRowModel",
    "ComplianceReportResponse",
    "CreateCoursePolicyRequest",
    "UnconfiguredCourseRow",
    "UnconfiguredCoursesResponse",
    "TrainerFeedbackRequest",
    "TrainerFeedbackResponse",
    "TrainerProfileResponse",
    "CoursePolicyRow",
    "ListCourseConfigResponse",
    "UpdateCoursePolicyRequest",
    "UpdateCoursePolicyResponse",
    "BlockMemberRow",
    "CourseBlockRow",
    "ListCourseBlocksResponse",
    "CreateCourseBlockRequest",
    "UpdateCourseBlockRequest",
    "ReplaceBlockMembersRequest",
]


# ── spec 207: People Movements (design/people-movements-data.md verbatim) ──


class MovementRow(BaseModel):
    event_id: int
    person_id: int
    name: str
    dept: str
    designation: Optional[str] = None
    manager_name: Optional[str] = None
    manager_email: Optional[str] = None
    city: Optional[str] = None
    emp_id: Optional[str] = None
    detected_at: datetime
    last_seen_at: Optional[datetime] = None
    absent_syncs: Optional[int] = None
    # spec 208: 'joiner'/'leaver' vs 'scope_change' (internal transfer —
    # person did NOT join/leave the company, only the FieldSpecialist universe)
    event_type: str = "joiner"
    scope_direction: Optional[str] = None


class GhostRow(BaseModel):
    """Registry-active MPLE user with no active HR (Darwinbox) counterpart —
    'in TrainingAcademy but not in the org' (spec 207 v2, Mohan 2026-07-31)."""

    employee_code: str
    name: Optional[str] = None
    email: Optional[str] = None
    designation: Optional[str] = None
    department: Optional[str] = None


class ReviewItem(BaseModel):
    kind: str  # 'unresolved_identity' | 'conflict:dup_mobile' | 'conflict:status_disagreement' | ...
    who: str
    email: Optional[str] = None
    detail: Optional[str] = None


class ReviewCounts(BaseModel):
    unresolved: int
    open_conflicts: int
    # MPLE users with no employee code — invisible in TrainingAcademy until fixed in MPLE (mig 243)
    mple_no_code: int = 0
    items: list[ReviewItem] = []


class MovementsResponse(BaseModel):
    joiners: list[MovementRow]
    leavers: list[MovementRow]
    ghosts: list[GhostRow]
    review: ReviewCounts
    generated_at: datetime


class AckResponse(BaseModel):
    ok: bool


__all__ += ["MovementRow", "MovementsResponse", "AckResponse", "GhostRow", "ReviewCounts", "ReviewItem"]
