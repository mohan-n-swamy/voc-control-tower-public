/**
 * Unconfigured-course intake — the self-healing half of Course config.
 *
 * Mple authors courses; we only supply the policy. A course that arrives with no
 * `TrainingAcademy.course_config` row has NO completion window, so the compliance report
 * reports 0% overdue for every learner on it however long they stay pending — an
 * unlabelled 0% on a card that names managers. The backend already surfaces these
 * (GET /course-config/unconfigured); nothing called it until now.
 *
 * Lives in its own module rather than inside CourseConfig.tsx so the URL builders,
 * wire types and pure ranking logic are testable without rendering the screen.
 *
 * No React, no fetch, no PII logging.
 */

const ACADEMY_BASE = '/v1/TrainingAcademy'

// ─── wire types (mirror src/services/academy_api/models.py) ──────────────────

/** One course Mple assigns to live learners with no course_config row. */
export interface UnconfiguredCourseRow {
  course_name: string
  /** Distinct live learners currently assigned. */
  learner_count: number
  /** Earliest assignment; how long it has gone unmeasured. ISO date or null. */
  first_assigned_on: string | null
}

export interface UnconfiguredCoursesResponse {
  courses: UnconfiguredCourseRow[]
}

/**
 * POST /course-config/ body. `course_name` always comes from the unconfigured
 * list, never from something a human typed — this endpoint attaches a policy to
 * a course Mple already owns, it does not create a course.
 */
export interface CreateCoursePolicyRequest {
  course_name: string
  completion_window_days: number
  validity_months: number | null
  tier: CourseTier
  dept_mandatory: string[]
  role_mandatory: string[]
}

export type CourseTier = 'Mandatory' | 'Specialised' | 'Mastery'

export const COURSE_TIERS: CourseTier[] = ['Mandatory', 'Specialised', 'Mastery']

// ─── urls ────────────────────────────────────────────────────────────────────

export function unconfiguredCoursesUrl(): string {
  return `${ACADEMY_BASE}/course-config/unconfigured`
}

export function createCoursePolicyUrl(): string {
  return `${ACADEMY_BASE}/course-config/`
}

// ─── pure logic ──────────────────────────────────────────────────────────────

/**
 * Whole days a course has gone unmeasured. Null when the backend could not
 * determine a first assignment — rendered as "date unknown", never as 0 days,
 * because 0 reads as "arrived today" and would hide an old gap.
 */
export function daysUnmeasured(
  row: UnconfiguredCourseRow,
  now: Date = new Date(),
): number | null {
  if (!row.first_assigned_on) return null
  const then = new Date(row.first_assigned_on)
  if (Number.isNaN(then.getTime())) return null
  const ms = now.getTime() - then.getTime()
  // A future-dated assignment is not negative exposure; clamp at 0.
  return Math.max(0, Math.floor(ms / 86_400_000))
}

/**
 * Exposure ranks the intake list: learners affected first, then how long it has
 * been unmeasured, then name for a stable order.
 *
 * Learner count leads because it is the size of the population whose compliance
 * is currently unmeasurable. Age breaks ties: two courses affecting 40 people
 * each are not equally urgent if one has been drifting for a year.
 */
export function rankByExposure(
  rows: UnconfiguredCourseRow[],
  now: Date = new Date(),
): UnconfiguredCourseRow[] {
  return [...rows].sort((a, b) => {
    if (a.learner_count !== b.learner_count) return b.learner_count - a.learner_count
    const da = daysUnmeasured(a, now) ?? -1
    const db = daysUnmeasured(b, now) ?? -1
    if (da !== db) return db - da
    return a.course_name.localeCompare(b.course_name)
  })
}

/** Total learners currently unmeasurable across every unconfigured course. */
export function learnersAffected(rows: UnconfiguredCourseRow[]): number {
  return rows.reduce((sum, r) => sum + (Number.isFinite(r.learner_count) ? r.learner_count : 0), 0)
}

/**
 * The default policy offered when an admin opens an unconfigured course.
 *
 * Deliberately NOT a silent 30/12 default: those are the placeholder values the
 * unconfigured state exists to flag. They seed the form so the admin has
 * something to adjust, and the UI must label them as unset until saved.
 */
export function seedPolicy(courseName: string): CreateCoursePolicyRequest {
  return {
    course_name: courseName,
    completion_window_days: 30,
    validity_months: 12,
    tier: 'Mandatory',
    dept_mandatory: [],
    role_mandatory: [],
  }
}

/**
 * `problems` is present on BOTH arms — empty when valid — rather than only on
 * the failure arm. This project compiles without `strict`, so strictNullChecks
 * is off and TypeScript will not discriminate a union on a literal boolean:
 * `if (!v.ok) v.problems` failed to narrow and errored on four call sites.
 * Carrying the field on both arms keeps the union honest under either setting.
 */
export type PolicyValidation =
  | { ok: true; problems: string[] }
  | { ok: false; problems: string[] }

/**
 * Guards the create call. The window drives the compliance report's overdue
 * metric, so an out-of-range or absent value must never reach the server as a
 * silent default.
 */
export function validatePolicy(p: CreateCoursePolicyRequest): PolicyValidation {
  const problems: string[] = []
  if (!p.course_name.trim()) {
    problems.push('Course name is required and must come from the unconfigured list.')
  }
  if (!Number.isInteger(p.completion_window_days) || p.completion_window_days < 1 || p.completion_window_days > 365) {
    problems.push('Completion window must be a whole number of days between 1 and 365.')
  }
  if (
    p.validity_months !== null &&
    (!Number.isInteger(p.validity_months) || p.validity_months < 1 || p.validity_months > 120)
  ) {
    problems.push('Recertification must be between 1 and 120 months, or left permanent.')
  }
  if (!COURSE_TIERS.includes(p.tier)) {
    problems.push('Tier must be Mandatory, Specialised or Mastery.')
  }
  return problems.length ? { ok: false, problems } : { ok: true, problems: [] }
}
