/**
 * S4 Learner Profile pure helpers.
 * No React. No fetch. No PII logging.
 */
import type { CourseEnrollment, LearnerProfileResponse, LearnerSearchResult, ScoreDetail } from "../../lib/academy-api";
import { fmtDoj } from "../../lib/academy-api";
import { safeCsvCell } from './csvSafe'

export type ProgressBadge = "Complete" | "In-progress" | "Assigned";

export const COURSE_EXPORT_HEADERS = [
  "Course",
  "Assigned",
  "Level",
  "Validity",
  "Completed",
  "Completion %",
  "Avg Score",
  "Attempts",
  "Modules",
] as const;

export const MODULE_EXPORT_HEADERS = [
  "Course",
  "Module",
  "Type",
  "Status",
  "Score",
  "Max Score",
  "Attempts",
  "Completed on",
] as const;

type ProfileExportCell = string | number | null;

export const LEARNER_PROFILE_EXPORT_HEADERS = [
  "Record",
  "As of",
  "Employee code",
  "Name",
  "Designation",
  "Department",
  "Date of joining",
  "Phone",
  "Email",
  "Location",
  "Reporting manager",
  "Profile completion %",
  "Enrollment status",
  "Training ID",
  "Course",
  "Assigned at",
  "Due date",
  "Ladder",
  "Validity",
  "Valid until",
  "Course completed at",
  "Course completion %",
  "Course avg score",
  "Course attempts",
  "Module count",
  "Modules completed",
  "Module",
  "Module type",
  "Module status",
  "Module score",
  "Module max score",
  "Module attempts",
  "Module completed at",
] as const;

/** Full S4 export: identity, every assignment wave, and every module result. */
export function learnerProfileExportRows(profile: LearnerProfileResponse): ProfileExportCell[][] {
  const common: Record<string, ProfileExportCell> = {
    "As of": profile.last_synced_at,
    "Employee code": profile.employee_code,
    "Name": profile.name,
    "Designation": profile.designation,
    "Department": profile.dept,
    "Date of joining": profile.doj,
    "Phone": profile.phone,
    "Email": profile.email,
    "Location": profile.location,
    "Reporting manager": profile.reporting_manager,
    "Profile completion %": profile.completion_pct,
  };
  const records: Record<string, ProfileExportCell>[] = [{ ...common, Record: "profile" }];

  const addEnrollment = (status: string, course: CourseEnrollment) => {
    const courseFields: Record<string, ProfileExportCell> = {
      ...common,
      "Enrollment status": status,
      "Training ID": course.training_id,
      "Course": course.training_name,
      "Assigned at": course.assigned_at,
      "Due date": course.due_date,
      "Ladder": course.ladder_level,
      "Validity": validityStateForEnrollment(course),
      "Valid until": validityExpiryForEnrollment(course),
      "Course completed at": course.completed_at,
      "Course completion %": course.completion_pct,
      "Course avg score": course.avg_score,
      "Course attempts": course.attempts,
      "Module count": course.module_count,
      "Modules completed": completedModulesCount(course),
    };
    records.push({ ...courseFields, Record: "course" });
    for (const score of course.scores) {
      records.push({
        ...courseFields,
        Record: "module",
        "Module": score.module_name,
        "Module type": score.module_type,
        "Module status": score.completed ? "Completed" : "Pending",
        "Module score": score.score,
        "Module max score": score.max_score,
        "Module attempts": score.attempts,
        "Module completed at": score.completed_at,
      });
    }
  };

  const history = profile.enrollment_history ?? [
    ...profile.enrollments_completed,
    ...profile.enrollments_in_progress,
    ...profile.enrollments_not_started,
  ];
  for (const course of history) {
    const badge = progressBadgeForEnrollment(course);
    const status = badge === "Complete"
      ? "Completed"
      : badge === "In-progress" ? "In progress" : "Not started";
    addEnrollment(status, course);
  }

  return records.map((record) =>
    LEARNER_PROFILE_EXPORT_HEADERS.map((header) => record[header] ?? null),
  );
}

// 4-tier per migration 177: expert_certified absorbs Certified; Distinction
// folded into completed.
const ATTAINED_LEVELS = new Set(["expert_certified", "completed"]);

export function isAssessmentModule(score: ScoreDetail): boolean {
  const type = score.module_type.toLowerCase();
  return type === "assessment" || type === "evaluation";
}

export function completedModulesCount(course: CourseEnrollment): number {
  return course.scores.filter((score) => !isAssessmentModule(score) && score.completed).length;
}

export function validityStateForEnrollment(course: CourseEnrollment): string {
  if (!ATTAINED_LEVELS.has(course.ladder_level)) return "Not attained";
  return course.validity_state || "Not available";
}

export function validityExpiryForEnrollment(course: CourseEnrollment): string | null {
  return ATTAINED_LEVELS.has(course.ladder_level) ? course.validity_expires_at : null;
}

export function moduleOutcomeText(score: ScoreDetail): string {
  const status = score.completed ? "Completed" : "Pending";
  if (!isAssessmentModule(score)) return status;
  if (score.score == null) return score.completed ? "Completed, score not available" : "Pending";
  const max = score.max_score == null ? "" : `/${score.max_score}`;
  const attempts = score.attempts == null
    ? "attempts not available"
    : `${score.attempts} attempt${score.attempts === 1 ? "" : "s"}`;
  return `${status}, score ${score.score}${max}, ${attempts}`;
}

/**
 * Group courses into view sections without moving them.
 * Returns indices into the original enrollments array.
 */
export function groupEnrollmentsIndices(
  completed: CourseEnrollment[],
  inProgress: CourseEnrollment[],
  notStarted: CourseEnrollment[],
): { completed: number[]; inProgress: number[]; notStarted: number[] } {
  return {
    completed: completed.map((_, i) => i),
    inProgress: inProgress.map((_, i) => i),
    notStarted: notStarted.map((_, i) => i),
  };
}

/**
 * Determine badge for a course enrollment.
 */
export function progressBadgeForEnrollment(
  enrollment: CourseEnrollment,
): ProgressBadge {
  // 4-tier per migration 177. "In-Progress" is a UI-only display value the
  // learner-profile API substitutes for a not_started row that has observed
  // progress (learner_service._ui_ladder_level), so it stays in the second arm.
  if (
    enrollment.ladder_level === "expert_certified" ||
    enrollment.ladder_level === "completed"
  ) {
    return "Complete";
  }
  if (
    enrollment.ladder_level === "In-Progress" ||
    enrollment.ladder_level === "incomplete"
  ) {
    return "In-progress";
  }
  return "Assigned";
}

/**
 * Build TSV row from a course enrollment.
 */
export function enrollmentTsvRow(
  course: CourseEnrollment,
  displayOrDash: (v: string | number | null | undefined) => string,
  formatDate: (d: string | null | undefined) => string,
  fmtPct: (v: string | number | null | undefined) => string,
): string {
  const fields = [
    course.training_name,
    formatDate(course.assigned_at),
    course.ladder_level,
    course.validity_state,
    formatDate(course.completed_at),
    fmtPct(course.completion_pct),
    displayOrDash(course.avg_score),
    displayOrDash(course.attempts),
    course.module_count,
  ];
  // safeCsvCell (formula-injection guard) then strip tab/newline — sec-review 2026-07-18.
  return fields
    .map((f) => safeCsvCell(f).replace(/[\t\r\n]+/g, " "))
    .join("\t");
}

/**
 * Build TSV row from a score detail.
 */
export function scoreDetailTsvRow(
  courseName: string,
  score: ScoreDetail,
  displayOrDash: (v: string | number | null | undefined) => string,
): string {
  const fields = [
    courseName,
    score.module_name,
    score.module_type,
    score.completed ? "Completed" : "Pending",
    isAssessmentModule(score) ? displayOrDash(score.score) : "Not applicable",
    isAssessmentModule(score) ? displayOrDash(score.max_score) : "Not applicable",
    isAssessmentModule(score) ? displayOrDash(score.attempts) : "Not applicable",
    fmtDoj(score.completed_at),
  ];
  // safeCsvCell (formula-injection guard) then strip tab/newline — sec-review 2026-07-18.
  return fields
    .map((f) => safeCsvCell(f).replace(/[\t\r\n]+/g, " "))
    .join("\t");
}

/**
 * CSV escape: quote cells containing comma, quote, CR, LF; double embedded quotes.
 */
/**
 * CSV escape: quote cells containing comma, quote, CR, LF; double embedded quotes.
 * Also blocks formula injection via safeCsvCell.
 */
export function csvEscape(cell: string): string {
  const safe = safeCsvCell(cell)
  if (!safe) return ""
  if (
    safe.includes(",") ||
    safe.includes('"') ||
    safe.includes("\n") ||
    safe.includes("\r")
  ) {
    return `"${safe.replace(/"/g, '""')}"`
  }
  return safe
}

/**
 * Build CSV row from a course enrollment.
 */
export function enrollmentCsvRow(
  course: CourseEnrollment,
  displayOrDash: (v: string | number | null | undefined) => string,
  formatDate: (d: string | null | undefined) => string,
  fmtPct: (v: string | number | null | undefined) => string,
): string {
  const fields = [
    course.training_name,
    formatDate(course.assigned_at),
    course.ladder_level,
    course.validity_state,
    formatDate(course.completed_at),
    fmtPct(course.completion_pct),
    displayOrDash(course.avg_score),
    displayOrDash(course.attempts),
    course.module_count,
  ];
  return fields.map(csvEscape).join(",");
}

/**
 * Build CSV row from a score detail.
 */
export function scoreDetailCsvRow(
  courseName: string,
  score: ScoreDetail,
  displayOrDash: (v: string | number | null | undefined) => string,
): string {
  const fields = [
    courseName,
    score.module_name,
    score.module_type,
    score.completed ? "Completed" : "Pending",
    isAssessmentModule(score) ? displayOrDash(score.score) : "Not applicable",
    isAssessmentModule(score) ? displayOrDash(score.max_score) : "Not applicable",
    isAssessmentModule(score) ? displayOrDash(score.attempts) : "Not applicable",
    fmtDoj(score.completed_at),
  ];
  return fields.map(csvEscape).join(",");
}

/**
 * Count non-empty course groups.
 */
export function hasAnyEnrollments(
  completed: CourseEnrollment[],
  inProgress: CourseEnrollment[],
  notStarted: CourseEnrollment[],
): boolean {
  return completed.length > 0 || inProgress.length > 0 || notStarted.length > 0;
}

/**
 * Render initials fallback for photo failure (non-PII: initials only).
 */
export function getInitials(name: string): string {
  if (!name) return "?";
  const parts = name.trim().split(/\s+/);
  if (parts.length >= 2) {
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  }
  return parts[0].substring(0, 2).toUpperCase();
}

export const LEARNER_SEARCH_MIN_CHARS = 2

export function normalizedLearnerQuery(query: string): string {
  return query.trim().replace(/\s+/g, ' ')
}

export function shouldSearchLearners(query: string): boolean {
  return normalizedLearnerQuery(query).length >= LEARNER_SEARCH_MIN_CHARS
}

export function learnerProfileHref(employeeCode: string): string {
  return `#TrainingAcademy/learner/${encodeURIComponent(employeeCode)}`
}

/** Cascading filter helpers for Learner Profile city → hub → dept → manager */

export interface CascadeFilters {
  city?: string
  hub?: string
  dept?: string
  manager?: string
}

/** Get distinct cities from learner results */
export function getCities(results: LearnerSearchResult[]): string[] {
  const cities = new Set<string>()
  results.forEach((r) => {
    if (r.city) cities.add(r.city)
  })
  return Array.from(cities).sort()
}

/** Get distinct hubs for a given city */
export function getHubsByCity(results: LearnerSearchResult[], city: string): string[] {
  const hubs = new Set<string>()
  results.forEach((r) => {
    if (r.city === city && r.hub_name) hubs.add(r.hub_name)
  })
  return Array.from(hubs).sort()
}

/** Get distinct departments for a given city + hub */
export function getDeptsByCityHub(
  results: LearnerSearchResult[],
  city: string,
  hub: string
): string[] {
  const depts = new Set<string>()
  results.forEach((r) => {
    if (r.city === city && r.hub_name === hub && r.dept) depts.add(r.dept)
  })
  return Array.from(depts).sort()
}

/** Get distinct managers for a given city + hub + dept */
export function getManagersByCityHubDept(
  results: LearnerSearchResult[],
  city: string,
  hub: string,
  dept: string
): string[] {
  const managers = new Set<string>()
  results.forEach((r) => {
    if (r.city === city && r.hub_name === hub && r.dept === dept && r.reporting_manager) {
      managers.add(r.reporting_manager)
    }
  })
  return Array.from(managers).sort()
}

/** Filter learner results by cascade selections */
export function filterLearnersByCascade(
  results: LearnerSearchResult[],
  filters: CascadeFilters
): LearnerSearchResult[] {
  return results.filter((r) => {
    if (filters.city && r.city !== filters.city) return false
    if (filters.hub && r.hub_name !== filters.hub) return false
    if (filters.dept && r.dept !== filters.dept) return false
    if (filters.manager && r.reporting_manager !== filters.manager) return false
    return true
  })
}
