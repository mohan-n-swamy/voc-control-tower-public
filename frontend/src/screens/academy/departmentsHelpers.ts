/**
 * S3 Departments pure helpers.
 * No React. No fetch. No PII logging.
 */
import type { AgentDrillDownRow, LadderLevel } from '../../lib/academy-api'

export type AgentSortKey =
  | 'completion_pct'
  | 'name'
  | 'employee_code'
  | 'doj'
  | 'location'
  | 'reporting_manager'
  | 'avg_assessment_score'
  | 'attempts_total'
  | 'courses_completed'

export type SortDir = 'asc' | 'desc'
export type ProgressBadge = 'Complete' | 'In-progress' | 'Assigned'

export const EXPORT_HEADERS = [
  'Name',
  'Emp code',
  'Designation',
  'Location',
  'Reporting manager',
  'DOJ',
  'Completion %',
  'Courses completed',
  'Courses assigned',
  'Modules done',
  'Modules total',
  'Certifications held',
  'Course ladder',
  'Progress',
  'Avg score',
  'Attempts',
] as const

export function progressBadge(row: AgentDrillDownRow): ProgressBadge {
  if (!row.has_activity) return 'Assigned'
  if (row.completion_pct >= 100 || row.courses_completed >= row.courses_assigned) {
    return 'Complete'
  }
  if (row.completion_pct <= 0 && row.courses_completed <= 0) return 'Assigned'
  return 'In-progress'
}

/**
 * Departments filter state (PORT-SPEC §4.2 — the mock's fLoc/fMgr/fRole/fOut).
 * Empty string means "no filter on this axis", matching the mock's `<option value="">`.
 */
export type AgentFilters = {
  location: string
  manager: string
  role: string
  /** A ladder rung_id the agent must hold on at least one course. */
  outcome: LadderLevel | ''
}

export const EMPTY_AGENT_FILTERS: AgentFilters = {
  location: '',
  manager: '',
  role: '',
  outcome: '',
}

export function hasActiveFilter(f: AgentFilters): boolean {
  return Boolean(f.location || f.manager || f.role || f.outcome)
}

/**
 * Distinct values for one filter select, sorted, blanks dropped.
 * Options come from the rows actually on screen, so a department with no
 * managers mapped shows an empty Manager select rather than a stale global list.
 */
export function filterOptions(
  agents: AgentDrillDownRow[],
  field: 'location' | 'reporting_manager' | 'designation',
): string[] {
  const seen = new Set<string>()
  for (const a of agents) {
    const v = a[field]
    if (v) seen.add(v)
  }
  return [...seen].sort((x, y) => x.localeCompare(y, undefined, { sensitivity: 'base' }))
}

/**
 * Outcome filter asks "does this agent hold rung X on ANY course", which is what
 * the mock's `a[12].includes(out)` does over the per-course ladder array.
 * ladder_counts is keyed by rung_id, so a rung the agent holds zero of is either
 * absent or 0 — both fall through as "no".
 */
export function holdsRung(row: AgentDrillDownRow, rung: LadderLevel): boolean {
  return (row.ladder_counts?.[rung] ?? 0) > 0
}

export function filterAgentRows(
  agents: AgentDrillDownRow[],
  f: AgentFilters,
): AgentDrillDownRow[] {
  if (!hasActiveFilter(f)) return agents
  return agents.filter(
    (a) =>
      (!f.location || a.location === f.location) &&
      (!f.manager || a.reporting_manager === f.manager) &&
      (!f.role || a.designation === f.role) &&
      (!f.outcome || holdsRung(a, f.outcome)),
  )
}

export function countNotStarted(agents: AgentDrillDownRow[]): number {
  return agents.filter((a) => a.courses_assigned > 0 && !a.has_activity).length
}

export function countUnassigned(agents: AgentDrillDownRow[]): number {
  return agents.filter((a) => a.courses_assigned === 0).length
}

export function avgCompletion(agents: AgentDrillDownRow[]): number {
  if (agents.length === 0) return 0
  const sum = agents.reduce(
    (acc, agent) => acc + (Number.isFinite(agent.completion_pct) ? agent.completion_pct : 0),
    0,
  )
  return sum / agents.length
}

export function sortAgentRows(
  agents: AgentDrillDownRow[],
  key: AgentSortKey,
  dir: SortDir,
): AgentDrillDownRow[] {
  const mult = dir === 'asc' ? 1 : -1
  return [...agents].sort((a, b) => {
    const av = a[key]
    const bv = b[key]
    if (av == null && bv == null) return a.name.localeCompare(b.name)
    if (av == null) return 1
    if (bv == null) return -1
    if (typeof av === 'number' && typeof bv === 'number') {
      if (av === bv) return a.name.localeCompare(b.name)
      return av < bv ? -1 * mult : 1 * mult
    }
    const cmp = String(av).localeCompare(String(bv), undefined, { sensitivity: 'base' })
    if (cmp === 0) return a.name.localeCompare(b.name)
    return cmp * mult
  })
}

export function buildExportRows(
  agents: AgentDrillDownRow[],
  fmtDoj: (d: string | null | undefined) => string,
  fmtScore: (n: number | null | undefined) => string,
  fmtAttempts: (n: number | null | undefined) => string,
): string[][] {
  return agents.map((r) => [
    r.name,
    r.employee_code,
    r.designation || '',
    r.location || '',
    r.reporting_manager || '',
    fmtDoj(r.doj),
    String(Number.isFinite(r.completion_pct) ? r.completion_pct : 0),
    String(r.courses_completed),
    String(r.courses_assigned),
    String(r.modules_done),
    String(r.modules_total),
    String(r.certifications_held),
    r.course_ladder
      .map((course) => `${course.training_name} [${course.assigned_at.slice(0, 10)}]: ${course.ladder_level}`)
      .join(' | '),
    progressBadge(r),
    fmtScore(r.avg_assessment_score),
    fmtAttempts(r.attempts_total),
  ])
}

export function initialsFromName(name: string): string {
  const parts = (name || '').trim().split(/\s+/).filter(Boolean)
  if (parts.length === 0) return '?'
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase()
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase()
}

export function avatarHue(code: string): number {
  let h = 0
  for (let i = 0; i < code.length; i += 1) h = (h * 31 + code.charCodeAt(i)) >>> 0
  return h % 360
}
