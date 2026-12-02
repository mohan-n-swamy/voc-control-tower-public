/**
 * TrainingAcademy API client — typed wrappers over /v1/TrainingAcademy/* (lld.md §1).
 *
 * Architecture: frontend/src/lib/academy-api.ts
 * Auth / redirect / DEV_KEY: delegated to frontend/src/api/client.ts
 *   (apiFetch · apiPost · AuthExpiredError · ApiPostError).
 *
 * Wire shape = snake_case (FastAPI Pydantic default; matches LLD §1 + C7 +
 * frontend/src/api/types.ts). LLD §8 camelCase sketch is NOT the wire.
 *
 * Null-safety (prd.md F15): every optional identity field may be null;
 * use the formatters (fmtDoj / displayOrDash / fmtPct) before painting.
 * Never fabricate DOJ. Never console.log PII (phone/email on profiles).
 *
 * Caching: GET /legend is memoized for the session (static config). The
 * read-mostly analytics GETs (summary / trainings / departments / learner /
 * my-team) carry a 60s memo + in-flight dedup via academyGetMemoTtl below —
 * two mounted screens requesting the same URL share one fetch. All other
 * endpoints are uncached — screens own useApi / local state.
 *
 * v1 "SEE" only. No DRIVE/SUSTAIN API surface.
 */
import {
  apiFetch,
  apiPost,
  invalidateApiGetMemo,
  registerApiGetMemo,
} from '../api/client'
import { assignmentAttributionCoverageNote } from './assignment-attribution'
import { downloadCsvFile } from './export-utils'
import {
  CERTIFIED_MIN_SCORE,
  DISTINCTION_MIN_SCORE,
  EXPIRING_WINDOW_DAYS,
  LADDER_COLOR,
  LADDER_LEVELS,
  type LadderLevel,
  type LadderLevelDefinition,
  type ValidityState,
  thresholdsMap,
} from './ladder-levels'

// Re-export ladder constants so screens can `import { … } from '../lib/academy-api'`.
export {
  CERTIFIED_MIN_SCORE,
  DISTINCTION_MIN_SCORE,
  EXPIRING_WINDOW_DAYS,
  LADDER_COLOR,
  LADDER_LEVELS,
  thresholdsMap,
}
export type { LadderLevel, LadderLevelDefinition, ValidityState }

// --------------------------------------------------------------------------- #
// Base path (locked: spec.md End-State #3 · lld.md §1 · architecture smoke)
// --------------------------------------------------------------------------- #

/** Same-origin base. Prod nginx routes /v1/TrainingAcademy/* → academy_api. */
export const ACADEMY_BASE = '/v1/TrainingAcademy'

// --------------------------------------------------------------------------- #
// Wire types — LLD §1 snake_case, verbatim field names
// --------------------------------------------------------------------------- #

/** lld.md §1.1 TrainingSummary */
export interface TrainingSummary {
  training_id: string
  training_name: string
  headcount_assigned: number
  pct_completed: number
  avg_score: number | null
  modules: ModuleBreakdown[]
}

export interface TrainingLadderSummary {
  training_id: string
  training_name: string
  by_ladder: Record<LadderLevel, number>
  total: number
}

/** lld.md §1.1 DeptSummary */
export interface DeptSummary {
  dept_code: string
  dept_name: string
  headcount_assigned: number
  enrolled_users: number
  pct_adopted: number
  pct_completed: number
  pct_compliant: number | null
}

export interface DepartmentCoverage {
  known: number
  unknown: number
  total: number
  pct_known: number
}

/** lld.md §1.1 OrgKPI — S1 Dashboard */
export interface OrgKPI {
  last_synced_at: string
  /**
   * Active registry cohort in scope, including learners with no assignment.
   * Kept as the existing wire name; enrolled_users is the assigned subset.
   */
  headcount_assigned: number
  enrolled_users: number
  learners_adopted: number
  learners_completed: number
  learners_completed_all: number
  learners_doing: number
  learners_not_started: number
  pct_adopted: number
  pct_completed: number
  avg_completion_pct: number
  avg_score: number | null
  /** Added by production QA repair. Optional for rolling API/frontend deploys. */
  course_takeups?: number
  courses_covered?: { course_count: number; learners: number }[]
  delivery_monthly?: DeliveryPeriod[]
  delivery_weekly?: DeliveryPeriod[]
  median_time_spent_seconds_org?: number | null
  department_coverage: DepartmentCoverage
  by_ladder: Record<string, number>
  by_training: TrainingSummary[]
  by_module_type: ModuleBreakdown[]
  ladder_by_training: TrainingLadderSummary[]
  by_dept: DeptSummary[]
  /** Unfiltered city/department option lists for the Dashboard scope filters.
   *  Computed over the whole cohort so the dropdowns stay stable regardless of
   *  the active filter (mirrors TrainingListResponse.filter_options). */
  filter_options?: TrainingFilterOptions
}

export interface DeliveryPeriod {
  period_start: string
  unique_people_trained: number
  courses_delivered: number
}

/** lld.md §1.2 ModuleBreakdown */
export interface ModuleBreakdown {
  module_type: string
  count: number
  assignment_count: number
  completed_count: number
  pct_completed: number
  avg_score: number | null
  score_sum: number
  score_count: number
}

export interface TrainingManagerOption {
  email: string
  name: string
}

export interface TrainingFilterOptions {
  departments: string[]
  locations: string[]
  hubs: string[]
  managers: TrainingManagerOption[]
}

export interface TrainingFilters {
  department?: string
  manager?: string
  location?: string
}

export interface TrainingModuleRow {
  module_name: string
  module_type: string
  assignment_count: number
  completed_count: number
  pct_completed: number
  avg_score: number | null
}

export interface TrainingDepartmentBreakdown {
  department: string
  headcount_assigned: number
  headcount_adopted: number
  headcount_completed: number
  pct_adopted: number
  pct_completed: number
  attribution_exact_count: number
  attribution_total_count: number
  attribution_coverage_pct: number
}

/** lld.md §1.2 TrainingListItem */
export interface TrainingListItem {
  training_id: string
  training_name: string
  /** NEEDS_LIVE_WIRE: explicit null until versioned course config supplies it. */
  category: string | null
  /** NEEDS_LIVE_WIRE: explicit empty list until versioned course config supplies it. */
  audience: string[]
  module_count: number
  headcount_assigned: number
  headcount_adopted: number
  headcount_completed: number
  headcount_certified: number
  pct_adopted: number
  pct_completed: number
  pct_certified: number
  avg_score: number | null
  ladder_counts: Record<Exclude<LadderLevel, 'In-Progress'>, number>
  median_days: number | null
  modules: ModuleBreakdown[]
}

/** lld.md §1.2 TrainingListResponse */
export interface TrainingListResponse {
  last_synced_at: string
  trainings: TrainingListItem[]
  filter_options?: TrainingFilterOptions
}

/** lld.md §1.3 LadderTrend */
export interface LadderTrend {
  period_date: string
  ladder_level: string
  headcount: number
  pct_of_assigned: number
}

/** lld.md §1.3 DaysToLevelDistribution */
export interface DaysToLevelDistribution {
  ladder_level: string
  from_level: string
  to_level: string
  sample_size: number
  median_days: number | null
  p90_days: number | null
  p95_days: number | null
}

export interface TrickleDownDistribution {
  sample_size: number
  median_days: number | null
  p90_days: number | null
}

/** lld.md §1.3 MonthlybucketRow */
export interface MonthlyBucketRow {
  month_date: string
  ladder_level: string
  pct_of_month: number
  mom_delta_pct_points: number | null
}

/** lld.md §1.3 TrainingDetailResponse */
export interface TrainingDetailResponse {
  training_id: string
  training_name: string
  module_count: number
  headcount_assigned: number
  headcount_adopted: number
  headcount_completed: number
  headcount_certified: number
  pct_adopted: number
  pct_completed: number
  avg_score: number | null
  modules: ModuleBreakdown[]
  module_rows?: TrainingModuleRow[]
  department_breakdown?: TrainingDepartmentBreakdown[]
  ladder_counts?: Record<LadderLevel, number>
  module_funnel: Array<{ module_position: number; module_name: string; people_finished: number; drop_from_previous: number | null }>
  score_bands: Record<string, number | null>
  certification_split: Record<LadderLevel, number>
  ladder_trends: LadderTrend[]
  days_to_level: DaysToLevelDistribution[]
  trickle_down: TrickleDownDistribution
  monthly_buckets: MonthlyBucketRow[]
  last_synced_at: string
}

/** GET /trainings/{id}/learners — one learner's latest assignment wave. */
export interface TrainingLearnerRow {
  employee_code: string
  learner_name: string
  department: string
  hub_name: string | null
  ladder_level: LadderLevel
  assigned_at: string
  completed_at: string | null
  completion_pct: number
  avg_score: number | null
  attempts: number | null
}

/** Per-learner roster for one course (Course.tsx learner table). */
export interface TrainingLearnersResponse {
  last_synced_at: string
  rows: TrainingLearnerRow[]
}

/** Assignment-wave ladder outcome shown in S3 Departments. */
export interface AgentCourseLadder {
  training_id: string
  training_name: string
  assigned_at: string
  ladder_level: LadderLevel
}

/** lld.md §1.4 AgentDrillDownRow — S3 Departments */
export interface AgentDrillDownRow {
  employee_code: string
  name: string
  designation: string
  doj: string | null
  location: string | null
  reporting_manager: string | null
  completion_pct: number
  courses_completed: number
  courses_assigned: number
  modules_done: number
  modules_total: number
  has_activity: boolean
  certifications_held: number
  course_ladder: AgentCourseLadder[]
  ladder_counts: Record<LadderLevel, number>
  avg_assessment_score: number | null
  attempts_total: number | null
  photo_url: string | null
}

/** lld.md §1.4 DeptDrillDownResponse */
export interface DeptDrillDownResponse {
  dept_code: string
  dept_name: string
  agents: AgentDrillDownRow[]
  headcount_active: number
  pct_completed: number
  department_coverage_known: number
  department_coverage_total: number
  department_coverage_pct: number
  last_synced_at: string
}

/** lld.md §1.5 LearnerSearchResult */
export interface LearnerSearchResult {
  employee_code: string
  name: string
  dept: string
  designation: string
  completion_pct: number
  courses_assigned: number
  hub_name?: string
  city?: string
  reporting_manager?: string
  specialist_status?: string
  collection_type?: string
}

/** lld.md §1.5 LearnerSearchResponse */
export interface LearnerSearchResponse {
  query: string
  results: LearnerSearchResult[]
  last_synced_at: string
}

/** lld.md §1.6 ScoreDetail */
export interface ScoreDetail {
  module_name: string
  module_type: string
  score: number | null
  max_score: number | null
  attempts: number | null
  time_spent_seconds?: number | null
  max_attempts?: number | null
  completed_at: string | null
  completed: boolean
}

/** lld.md §1.6 CourseEnrollment */
export interface CourseEnrollment {
  training_id: string
  training_name: string
  module_count: number
  ladder_level: string
  validity_state: string
  validity_expires_at: string | null
  assigned_at: string
  due_date: string | null
  completed_at: string | null
  completion_pct: number
  avg_score: number | null
  attempts: number | null
  median_time_spent_seconds?: number | null
  days_overdue: number | null
  scores: ScoreDetail[]
}

/** lld.md §1.6 LearnerProfileResponse — S4 + FieldSpecialist-360 consumer */
export interface LearnerProfileResponse {
  employee_code: string
  specialist_id?: number | null
  name: string
  designation: string
  dept: string
  doj: string | null
  phone: string | null
  email: string | null
  location: string | null
  reporting_manager: string | null
  hub_name: string | null
  city_code: string | null
  photo_url: string | null
  completion_pct: number
  enrollments_completed: CourseEnrollment[]
  enrollments_in_progress: CourseEnrollment[]
  enrollments_not_started: CourseEnrollment[]
  enrollment_history: CourseEnrollment[]
  last_synced_at: string
}

/** lld.md §1.7 MeResponse — S7 Me tab */
export interface MeResponse {
  profile_linked: boolean
  profile: LearnerProfileResponse | null
  /** null when linked; true when queued/sent; false if enqueue or retries failed. */
  link_notification_queued: boolean | null
  last_synced_at: string
}

/** lld.md §1.8 DirectReportSummary */
export interface DirectReportSummary {
  employee_code: string
  name: string
  designation: string
  photo_url: string | null
  completion_pct: number
  courses_assigned: number
  courses_completed: number
  courses_overdue: number
  max_days_overdue: number | null
  last_nudge_sent_at: string | null
  avg_assessment_score: number | null
  // Course counts per rung, KEYED by rung id. Always carries all four rungs,
  // zero-filled, and sums to courses_assigned. Feeds the S7 My Team
  // LadderMixBar (lld.md §1.8).
  //
  // This was `number[]` "in fixed order" until 2026-07-27, and the comment
  // above it still described the retired 5-tier order while the server was
  // already sending 4 — index 1 meant 'completed' server-side and
  // 'Distinction' here. Read rungs by key so a tier change cannot re-grade
  // anyone silently.
  ladder_counts: Record<LadderLevel, number>
}

export interface AssignmentAttributionCoverage {
  assignment_waves: number
  department_exact: number
  department_pct_exact: number | null
  designation_exact: number
  designation_pct_exact: number | null
  location_exact: number
  location_pct_exact: number | null
  manager_exact: number
  manager_pct_exact: number | null
}

/** lld.md §1.8 MyTeamResponse — S7 My Team tab */
export interface MyTeamResponse {
  manager_name: string
  direct_reports_count: number
  team_completion_pct: number
  team_compliance_pct: number | null
  assignment_attribution: AssignmentAttributionCoverage
  reports: DirectReportSummary[]
  last_synced_at: string
}

/** One (manager, city) team for the team-switcher tmPick */
export interface TeamListItem {
  manager_email: string
  manager_name: string
  city: string
  direct_reports_count: number
}

/** List of all teams for team-switcher (admin sees all; regular manager sees own) */
export interface AllTeamsListResponse {
  teams: TeamListItem[]
  current_manager_email: string | null
}

/** lld.md §1.9 CapabilityLearner */
export interface CapabilityLearner {
  employee_code: string
  name: string
  dept: string
  designation: string
  location: string | null
  reporting_manager: string | null
  avg_assessment_score: number | null
  ladder_level: string
  validity_state: string
  completed_at: string | null
  validity_expires_at: string | null
}

/** lld.md §1.9 CapabilityShortlistResponse — S5 */
export interface CapabilityShortlistResponse {
  course: string
  level: string
  filters_applied: Record<string, unknown>
  results: CapabilityLearner[]
  count: number
  assignment_attribution: AssignmentAttributionCoverage
  last_synced_at: string
}

/** lld.md §1.10 FollowupIndividual */
export interface FollowupIndividual {
  employee_code: string
  name: string
  dept: string
  designation: string
  location: string | null
  reporting_manager: string | null
  training_name: string
  assigned_at: string
  due_at: string
  days_overdue: number
  ladder_level: string
}

/** lld.md §1.10 FollowupLocationRollup */
export interface FollowupLocationRollup {
  location: string
  overdue_count: number
}

/** lld.md §1.10 FollowupManagerRollup */
export interface FollowupManagerRollup {
  manager_name: string
  overdue_count: number
}

/** lld.md §1.10 FollowupsResponse — S6 */
export interface FollowupsResponse {
  course: string | null
  group_by: string | null
  configuration_complete: boolean
  configured_course_count: number
  assigned_course_count: number
  unconfigured_courses: string[]
  individuals: FollowupIndividual[]
  location_rollups: FollowupLocationRollup[] | null
  manager_rollups: FollowupManagerRollup[] | null
  assignment_attribution: AssignmentAttributionCoverage
  last_synced_at: string
}

/** lld.md §1.11 AuditExportRow */
export interface AuditExportRow {
  employee_code: string
  name: string
  designation: string
  dept: string
  course: string
  ladder_level: string
  assigned_at: string
  completed_at: string | null
  validity_expires_at: string | null
  assessments_passed: boolean
  avg_score: number | null
}

/** lld.md §1.11 AuditExportResponse */
export interface AuditExportResponse {
  scope: string
  rows: AuditExportRow[]
  generated_at: string
  last_synced_at: string
  assignment_attribution: AssignmentAttributionCoverage
  /** Server-hosted CSV URL when one exists; null while CSV is built client-side. */
  csv_download_url: string | null
}

/** C5f Amendment A2 — one (manager, course) cell.
 *
 * Carries all three rates. Completion alone cannot separate "started but
 * unfinished" from "never opened it", and carries no deadline pressure.
 */
export interface ComplianceCell {
  course_name: string
  assigned: number
  completed: number
  pending: number
  completion_pct: number
  not_started_pct: number
  overdue_pct: number
}

/** C5f Amendment A1 — one manager team at dept → city → manager grain. */
export interface ComplianceTeamRow {
  department: string
  city: string
  manager_email: string
  manager_name: string
  assigned: number
  completed: number
  pending: number
  completion_pct: number
  not_started_pct: number
  overdue_pct: number
  courses: ComplianceCell[]
}

/** C5f Amendment A — GET /v1/TrainingAcademy/compliance-report.
 *
 * `needs_intervention` and `meeting_the_bar` are gated at `benchmark`: below it
 * ranks by pending headcount, at-or-above by team size. A manager below the bar
 * in any city is suppressed from the green table entirely, so the two lists can
 * never name the same person.
 */
export interface ComplianceReportResponse {
  report_type: 'weekly' | 'monthly'
  period_start: string
  period_end: string
  courses_in_scope: string[]
  assigned: number
  completed: number
  pending: number
  overall_completion_pct: number
  benchmark: number
  benchmark_met: boolean
  /** Earliest training_published_at in scope; null when no course carries one. */
  released_at: string | null
  /** Latest assigned_at + completion_window_days. */
  due_on: string | null
  needs_intervention: ComplianceTeamRow[]
  meeting_the_bar: ComplianceTeamRow[]
  teams: ComplianceTeamRow[]
  /** Learners on roll with no reporting manager — stated on the card, never dropped. */
  excluded_learner_count: number
  /** Courses with no completion window: their overdue % is NOT measurable. */
  courses_missing_window: string[]
  as_of: string | null
}

/** lld.md §1.12 PhotoUploadRequest */
export interface PhotoUploadRequest {
  employee_code: string
  photo_data: string
  content_type: 'image/jpeg' | 'image/png'
}

/** lld.md §1.12 PhotoUploadResponse */
export interface PhotoUploadResponse {
  photo_url: string
  uploaded_at: string
}

/** lld.md §1.13 LegendResponse */
export interface LegendResponse {
  levels: LadderLevelDefinition[]
  thresholds: {
    CERTIFIED_MIN_SCORE: number
    DISTINCTION_MIN_SCORE: number
  }
  validity_expiring_window_days: number
}

export interface SyncStatus {
  last_synced_at: string  // ISO UTC timestamp, e.g. "2026-07-22T05:04:11Z"
  users_expected: number
  users_succeeded: number
  users_not_found: number
  partial: boolean
}

// --------------------------------------------------------------------------- #
// Query param bags
// --------------------------------------------------------------------------- #

export interface CapabilityQuery {
  /** required — training_name */
  course: string
  /** required — ladder level string */
  level: string
  dept?: string
  location?: string
  /** default false */
  include_expired?: boolean
}

export interface FollowupsQuery {
  course?: string
  group_by?: 'location' | 'manager'
}

// --------------------------------------------------------------------------- #
// URL builders (screens pass these to useApi<T>(url) for abort/retry free)
// --------------------------------------------------------------------------- #

function qs(params: Record<string, string | number | boolean | undefined | null>): string {
  const sp = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '') continue
    sp.set(k, String(v))
  }
  const s = sp.toString()
  return s ? `?${s}` : ''
}

export function summaryUrl(scope?: { city?: string; department?: string; hub?: string }): string {
  const qs = new URLSearchParams()
  if (scope?.city) qs.set('city', scope.city)
  if (scope?.department) qs.set('department', scope.department)
  if (scope?.hub) qs.set('hub', scope.hub)
  const q = qs.toString()
  return q ? `${ACADEMY_BASE}/summary?${q}` : `${ACADEMY_BASE}/summary`
}

export function trainingsUrl(filters: TrainingFilters = {}): string {
  return `${ACADEMY_BASE}/trainings${qs({
    department: filters.department,
    manager: filters.manager,
    location: filters.location,
  })}`
}

export function trainingDetailUrl(trainingId: string, filters: TrainingFilters = {}): string {
  return `${ACADEMY_BASE}/trainings/${encodeURIComponent(trainingId)}${qs({
    department: filters.department,
    manager: filters.manager,
    location: filters.location,
  })}`
}

export function trainingLearnersUrl(trainingId: string, filters: TrainingFilters = {}): string {
  return `${ACADEMY_BASE}/trainings/${encodeURIComponent(trainingId)}/learners${qs({
    department: filters.department,
    manager: filters.manager,
    location: filters.location,
  })}`
}

export function deptAgentsUrl(deptCode: string): string {
  return `${ACADEMY_BASE}/departments/${encodeURIComponent(deptCode)}/agents`
}

export function learnersSearchUrl(query: string): string {
  return `${ACADEMY_BASE}/learners${qs({ q: query })}`
}

/** C5f Amendment A4 — course selection drives the report.
 *
 * `courses` is sent as REPEATED params (?courses=A&courses=B), which is what
 * FastAPI's `Query(list[str])` parses. A comma-joined single value would arrive
 * as one course literally named "A,B" and silently match nothing.
 */
export function complianceReportUrl(opts?: {
  report_type?: 'weekly' | 'monthly'
  courses?: string[]
}): string {
  const params: Record<string, string | number | boolean | undefined | null> = {}
  if (opts?.report_type) params.report_type = opts.report_type
  const base = `${ACADEMY_BASE}/compliance-report${qs(params)}`
  if (!opts?.courses || opts.courses.length === 0) return base
  const repeated = opts.courses
    .map((c) => `courses=${encodeURIComponent(c)}`)
    .join('&')
  return `${base}${base.includes('?') ? '&' : '?'}${repeated}`
}

export function learnerProfileUrl(employeeCode: string): string {
  return `${ACADEMY_BASE}/learner/${encodeURIComponent(employeeCode)}`
}

export function meUrl(): string {
  return `${ACADEMY_BASE}/me`
}

export function myTeamUrl(manager?: string): string {
  if (manager) {
    return `${ACADEMY_BASE}/my-team${qs({ manager })}`
  }
  return `${ACADEMY_BASE}/my-team`
}

export function allTeamsUrl(): string {
  return `${ACADEMY_BASE}/all-teams`
}

export function capabilityUrl(q: CapabilityQuery): string {
  return `${ACADEMY_BASE}/capability${qs({
    course: q.course,
    level: q.level,
    dept: q.dept,
    location: q.location,
    include_expired: q.include_expired ?? false,
  })}`
}

export function followupsUrl(q: FollowupsQuery = {}): string {
  return `${ACADEMY_BASE}/followups${qs({
    course: q.course,
    group_by: q.group_by,
  })}`
}

export function auditExportUrl(scope: string): string {
  return `${ACADEMY_BASE}/audit-export${qs({ scope })}`
}

export function legendUrl(): string {
  return `${ACADEMY_BASE}/legend`
}

export function learnerPhotoUrl(): string {
  return `${ACADEMY_BASE}/learner-photo`
}

export function syncStatusUrl(): string {
  return `${ACADEMY_BASE}/sync-status`
}

/**
 * Drop all memoized values whose URL starts with the TrainingAcademy API prefix.
 * Called when the sync watermark advances (new data available).
 * This forces screens to refetch, not from cache.
 */
export function clearAcademyMemos(): void {
  invalidateApiGetMemo(url => url.startsWith(`${ACADEMY_BASE}/`))
}

// --------------------------------------------------------------------------- #
// GET memo policy — screens sharing analytics responses (perf)
// --------------------------------------------------------------------------- #

/** Analytics payloads change at most once per sync cycle, so 60s reuse is
 *  invisible to users and kills the duplicate fetch when Dashboard +
 *  Departments + LearnerProfile (summaryUrl), Followups + CapabilityShortlist
 *  (trainingsUrl), or Me + My Team mount together. */
export const ACADEMY_GET_MEMO_TTL_MS = 60_000

/**
 * URL → memo TTL for useApi's shared-fetch path (api/client.ts).
 * Covered: summaryUrl, trainingsUrl, trainingDetailUrl, deptAgentsUrl,
 * myTeamUrl, learnerProfileUrl. learnersSearchUrl dedups concurrent calls
 * only (keystrokes mint unique URLs, so a result cache would never hit).
 * Deliberately excluded (return undefined → plain fetch): /me (identity state
 * changes on link/photo upload), /legend (own session memo above), capability,
 * followups, audit-export (filter-driven, refetch-on-change is the UX), and
 * every non-TrainingAcademy URL.
 */
export function academyGetMemoTtl(url: string): number | undefined {
  // /summary org KPIs, any scope combo (bare or ?city=&department=), + my-team.
  if (url.startsWith(`${ACADEMY_BASE}/summary`) || url === myTeamUrl())
    return ACADEMY_GET_MEMO_TTL_MS
  // /trainings list (any filter combo) and /trainings/:id detail.
  if (url.startsWith(`${ACADEMY_BASE}/trainings`)) return ACADEMY_GET_MEMO_TTL_MS
  if (url.startsWith(`${ACADEMY_BASE}/departments/`)) return ACADEMY_GET_MEMO_TTL_MS
  if (url.startsWith(`${ACADEMY_BASE}/learner/`)) return ACADEMY_GET_MEMO_TTL_MS
  if (url.startsWith(`${ACADEMY_BASE}/learners`)) return 0
  return undefined
}

registerApiGetMemo(academyGetMemoTtl)

// --------------------------------------------------------------------------- #
// Fetch wrappers
// --------------------------------------------------------------------------- #

export function getSummary(signal?: AbortSignal): Promise<OrgKPI> {
  return apiFetch<OrgKPI>(summaryUrl(), signal)
}

export function getTrainings(signal?: AbortSignal): Promise<TrainingListResponse> {
  return apiFetch<TrainingListResponse>(trainingsUrl(), signal)
}

export function getTraining(
  trainingId: string,
  signal?: AbortSignal,
  filters: TrainingFilters = {},
): Promise<TrainingDetailResponse> {
  return apiFetch<TrainingDetailResponse>(trainingDetailUrl(trainingId, filters), signal)
}

export function getDeptAgents(
  deptCode: string,
  signal?: AbortSignal,
): Promise<DeptDrillDownResponse> {
  return apiFetch<DeptDrillDownResponse>(deptAgentsUrl(deptCode), signal)
}

export function searchLearners(
  query: string,
  signal?: AbortSignal,
): Promise<LearnerSearchResponse> {
  return apiFetch<LearnerSearchResponse>(learnersSearchUrl(query), signal)
}

export function getLearner(
  employeeCode: string,
  signal?: AbortSignal,
): Promise<LearnerProfileResponse> {
  return apiFetch<LearnerProfileResponse>(learnerProfileUrl(employeeCode), signal)
}

export function getMe(signal?: AbortSignal): Promise<MeResponse> {
  return apiFetch<MeResponse>(meUrl(), signal)
}

export function getMyTeam(signal?: AbortSignal, manager?: string): Promise<MyTeamResponse> {
  return apiFetch<MyTeamResponse>(myTeamUrl(manager), signal)
}

export function getAllTeams(signal?: AbortSignal): Promise<AllTeamsListResponse> {
  return apiFetch<AllTeamsListResponse>(allTeamsUrl(), signal)
}

export function getCapability(
  q: CapabilityQuery,
  signal?: AbortSignal,
): Promise<CapabilityShortlistResponse> {
  return apiFetch<CapabilityShortlistResponse>(capabilityUrl(q), signal)
}

export function getFollowups(
  q: FollowupsQuery = {},
  signal?: AbortSignal,
): Promise<FollowupsResponse> {
  return apiFetch<FollowupsResponse>(followupsUrl(q), signal)
}

export function getAuditExport(
  scope: string,
  signal?: AbortSignal,
): Promise<AuditExportResponse> {
  return apiFetch<AuditExportResponse>(auditExportUrl(scope), signal)
}

export async function downloadAuditCsv(scope: string): Promise<void> {
  const [meta, legend] = await Promise.all([getAuditExport(scope), getLegend()])
  const dataHeaders = [
    'Employee code',
    'Name',
    'Designation',
    'Department',
    'Course',
    'Ladder level',
    'Assigned at',
    'Completed at',
    'Valid until',
    'Assessments passed',
    'Avg score',
  ]
  const dataRows = meta.rows.map((row) => [
    row.employee_code,
    row.name,
    row.designation,
    row.dept,
    row.course,
    row.ladder_level,
    row.assigned_at,
    row.completed_at ?? '',
    row.validity_expires_at ?? '',
    row.assessments_passed ? 'Yes' : 'No',
    row.avg_score ?? '',
  ])
  const headers = ['Export note', ...dataHeaders]
  const rows = [
    [
      assignmentAttributionCoverageNote(meta.assignment_attribution),
      ...dataHeaders.map(() => ''),
    ],
    ...dataRows.map((row) => ['', ...row]),
  ]
  const safeScope = scope.trim().toLowerCase().replace(/[^a-z0-9_-]+/g, '-') || 'mandatory'
  downloadCsvFile(
    `TrainingAcademy-audit-${safeScope}`,
    headers,
    rows,
    meta.last_synced_at,
    legend.levels,
  )
}

/** lld.md §1.12 — v1 write surface (S7 Me photo upload). */
export function uploadLearnerPhoto(
  body: PhotoUploadRequest,
  opts: { actorEmail?: string; signal?: AbortSignal } = {},
): Promise<PhotoUploadResponse> {
  return apiPost<PhotoUploadRequest, PhotoUploadResponse>(
    learnerPhotoUrl(),
    body,
    opts,
  )
}

// --------------------------------------------------------------------------- #
// Legend — session memo (static config; safe to reuse)
// --------------------------------------------------------------------------- #

let _legendMemo: Promise<LegendResponse> | null = null

/**
 * GET /v1/TrainingAcademy/legend with session-level memo.
 * On network/auth failure the promise rejects (memo cleared) so the next
 * call retries; screens fall back to LADDER_LEVELS offline constants.
 */
export function getLegend(signal?: AbortSignal): Promise<LegendResponse> {
  if (_legendMemo) return _legendMemo
  _legendMemo = apiFetch<LegendResponse>(legendUrl(), signal).catch((err) => {
    _legendMemo = null
    throw err
  })
  return _legendMemo
}

/** Test-only: drop the legend memo between vitest cases. */
export function __resetLegendCacheForTests(): void {
  _legendMemo = null
}

/**
 * Offline / first-paint legend built from local constants.
 * Shape matches LegendResponse so screens can swap sources without branching.
 */
export function localLegendFallback(): LegendResponse {
  return {
    levels: LADDER_LEVELS,
    thresholds: thresholdsMap(),
    validity_expiring_window_days: EXPIRING_WINDOW_DAYS,
  }
}

// --------------------------------------------------------------------------- #
// Null-safe display formatters (prd.md F15 — never fabricate)
// --------------------------------------------------------------------------- #

/** Empty / null / undefined → em-dash. Used for any optional identity field. */
export function displayOrDash(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return 'Not available'
  return String(value)
}

/**
 * DOJ null-safety (prd.md F15).
 * Accepts ISO date (`YYYY-MM-DD`) or ISO datetime; null/empty → '—'.
 * Renders as `DD Mon YYYY` (en-IN, no timezone shift for pure dates).
 */
export function fmtDoj(doj: string | null | undefined): string {
  if (doj === null || doj === undefined || doj === '') return 'Not available'
  // Pure date (YYYY-MM-DD) — parse as UTC noon to avoid TZ day-shift.
  const pure = /^\d{4}-\d{2}-\d{2}$/.test(doj)
  const d = pure ? new Date(`${doj}T12:00:00Z`) : new Date(doj)
  if (Number.isNaN(d.getTime())) return 'Not available'
  const parts = new Intl.DateTimeFormat('en-IN', {
    timeZone: pure ? 'UTC' : 'Asia/Kolkata',
    day: '2-digit',
    month: 'short',
    year: 'numeric',
  }).formatToParts(d)
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]))
  return `${map.day} ${map.month} ${map.year}`
}

/**
 * Percentage for KPI tiles / table cells.
 * null → '—'; otherwise whole-number percent with `%` suffix (e.g. `62%`).
 */
export function fmtPct(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return 'Not available'
  return `${value.toFixed(digits)}%`
}

/**
 * Percentage WITHOUT the `%` sign, for the places where the locked design puts
 * the sign in markup instead of the string — the KPI tiles render
 * `73.4<small>%</small>` (design.body.html .kpi .v), and the design's CSS sizes
 * that <small> differently from the number. Using fmtPct there produced the
 * literal `85%%` seen in prod 2026-07-29.
 *
 * Returns 'Not available' on null exactly like fmtPct, so a caller that pairs it
 * with a <small>%</small> must suppress that sign when the value is absent.
 */
export function fmtPctBare(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return 'Not available'
  return value.toFixed(digits)
}

/**
 * Score display: `score/max` or '—' when either side is null.
 * Example: (85, 100) → "85/100"; (null, 100) → "—".
 */
export function fmtScore(
  score: number | null | undefined,
  maxScore: number | null | undefined,
): string {
  if (score === null || score === undefined) return 'Not available'
  if (maxScore === null || maxScore === undefined) return String(score)
  return `${score}/${maxScore}`
}

/**
 * Format seconds into human-readable duration string (lld.md L6).
 * @param seconds — total time in seconds (or null)
 * @returns Formatted string: "45m" (<60m), "1h 20m" (≥60m), "Not available" (null/0)
 *
 * Test cases (F2 DATA-CONTRACT):
 *   - null → "Not available"
 *   - 0 → "Not available"
 *   - 30 → "30m"
 *   - 60 → "1h"
 *   - 90 → "1h 30m"
 *   - 3600 → "1h"
 *   - 3660 → "1h 1m"
 *   - 7325 → "2h 2m"
 */
export function fmtDuration(seconds: number | null): string {
  if (!seconds || seconds <= 0) {
    return 'Not available'
  }
  const totalMinutes = Math.round(seconds / 60)
  // If rounding resulted in 0 minutes, treat as "Not available"
  if (totalMinutes === 0) {
    return 'Not available'
  }
  const hours = Math.floor(totalMinutes / 60)
  const minutes = totalMinutes % 60

  if (hours === 0) {
    return `${minutes}m`
  }
  if (minutes === 0) {
    return `${hours}h`
  }
  return `${hours}h ${minutes}m`
}
