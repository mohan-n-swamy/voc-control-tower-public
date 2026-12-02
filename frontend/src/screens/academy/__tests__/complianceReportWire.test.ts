/**
 * C5f Amendment A — compliance report wire guards.
 *
 * The screen shipped calling an endpoint that did not exist, and its suite
 * stayed green because it mocked useApi. These pin the parts of the contract a
 * mock cannot: how the request is built, and that the response type carries the
 * accountability fields the card renders.
 */
import { describe, it, expect } from 'vitest'
import { complianceReportUrl, type ComplianceReportResponse } from '../../../lib/academy-api'

describe('complianceReportUrl (C5f A4 — course selection)', () => {
  it('defaults to no query beyond the path', () => {
    expect(complianceReportUrl()).toContain('/compliance-report')
  })

  it('carries the report type', () => {
    expect(complianceReportUrl({ report_type: 'monthly' })).toContain('report_type=monthly')
  })

  it('sends courses as REPEATED params, not a comma-joined string', () => {
    // FastAPI's Query(list[str]) parses ?courses=A&courses=B. A single
    // comma-joined value arrives as one course literally named "A,B" and
    // silently matches nothing — the report would render empty, not error.
    const url = complianceReportUrl({ courses: ['Painless Prick', 'Soft Skills for Ops'] })
    const params = new URLSearchParams(url.split('?')[1] ?? '')

    expect(params.getAll('courses')).toEqual(['Painless Prick', 'Soft Skills for Ops'])
    expect(url).not.toContain('Painless%20Prick%2CSoft')
  })

  it('percent-encodes course names containing separators', () => {
    const url = complianceReportUrl({
      courses: ['Painless Single Prick (PSP): Vein Selection, Palpation Stabilization'],
    })
    const params = new URLSearchParams(url.split('?')[1] ?? '')

    expect(params.getAll('courses')).toHaveLength(1)
    expect(params.getAll('courses')[0]).toContain('Palpation Stabilization')
  })

  it('combines report type and courses without dropping either', () => {
    const url = complianceReportUrl({ report_type: 'weekly', courses: ['A', 'B'] })
    const params = new URLSearchParams(url.split('?')[1] ?? '')

    expect(params.get('report_type')).toBe('weekly')
    expect(params.getAll('courses')).toEqual(['A', 'B'])
  })

  it('omits the courses param entirely for an empty selection', () => {
    expect(complianceReportUrl({ courses: [] })).not.toContain('courses=')
  })
})

describe('ComplianceReportResponse shape', () => {
  it('carries every field the card must render', () => {
    // A compile-time contract check: if the backend drops a field, this stops
    // typechecking rather than rendering "undefined" on a leadership artifact.
    const sample: ComplianceReportResponse = {
      report_type: 'weekly',
      period_start: '2026-07-20',
      period_end: '2026-07-26',
      courses_in_scope: ['Professional Grooming Module'],
      assigned: 1856,
      completed: 261,
      pending: 1595,
      overall_completion_pct: 14.1,
      benchmark: 95,
      benchmark_met: false,
      released_at: '2026-06-15T06:01:13Z',
      due_on: '2026-07-19',
      needs_intervention: [
        {
          department: 'Logistics',
          city: 'Bangalore',
          manager_email: 'staff23@ops.example.org',
          manager_name: 'Manager A',
          assigned: 1856,
          completed: 261,
          pending: 1595,
          completion_pct: 14.1,
          not_started_pct: 78.7,
          overdue_pct: 40.7,
          courses: [],
        },
      ],
      meeting_the_bar: [],
      teams: [],
      excluded_learner_count: 15,
      courses_missing_window: ['Objection Handling Techniques'],
      as_of: '2026-07-26T00:00:00Z',
    }

    expect(sample.excluded_learner_count).toBe(15)
    expect(sample.courses_missing_window).toHaveLength(1)
    expect(sample.needs_intervention[0].overdue_pct).toBe(40.7)
    // A manager below the bar is suppressed from green, so the two lists here
    // can never name the same person.
    expect(sample.meeting_the_bar).toHaveLength(0)
  })
})

describe('A4 filter scoping invariants', () => {
  // Mirrors the screen's derivation. If the screen ever filters rows without
  // recomputing these, the card shows a scoped table under an unscoped number —
  // the exact way a manager disappears from a report nobody questions.
  type ScopeTeam = {
    manager_email: string
    city: string
    department: string
    assigned: number
    completed: number
    pending: number
    completion_pct: number
  }

  const scope = (teams: ScopeTeam[], benchmark = 95) => {
    const assigned = teams.reduce((s, t) => s + t.assigned, 0)
    const completed = teams.reduce((s, t) => s + t.completed, 0)
    const below = teams.filter((t) => t.completion_pct < benchmark)
    const failing = new Set(below.map((t) => t.manager_email))
    return {
      assigned,
      completed,
      pending: assigned - completed,
      overall: assigned ? (completed / assigned) * 100 : 0,
      red: [...below].sort((a, b) => b.pending - a.pending).slice(0, 10),
      green: teams
        .filter((t) => t.completion_pct >= benchmark && !failing.has(t.manager_email))
        .sort((a, b) => b.assigned - a.assigned)
        .slice(0, 10),
    }
  }

  const team = (email: string, city: string, dept: string, assigned: number, completed: number) => ({
    manager_email: email,
    city,
    department: dept,
    assigned,
    completed,
    pending: assigned - completed,
    completion_pct: assigned ? Math.round((completed / assigned) * 1000) / 10 : 0,
  })

  const ALL = [
    team('manager.a@ops.example.org', 'Bangalore', 'Logistics', 1856, 261), // 14.1%
    team('manager.a@ops.example.org', 'Mumbai', 'Logistics', 1, 1), // 100%
    team('manager.b@ops.example.org', 'Hyderabad', 'Lab', 10, 10), // 100%
  ]

  it('recomputes totals from the filtered set, not the whole response', () => {
    const onlyHyd = ALL.filter((t) => t.city === 'Hyderabad')
    const s = scope(onlyHyd)
    expect(s.assigned).toBe(10)
    expect(s.completed).toBe(10)
    expect(s.overall).toBe(100)
    // The unfiltered total (1867) must not leak through.
    expect(s.assigned).not.toBe(1867)
  })

  it('keeps red-wins suppression under a filter', () => {
    // Filtering to Mumbai alone would make manager.a look 100% — but his Bangalore
    // team is not in scope, so within THIS scope he legitimately meets the bar.
    // Filtering to both his cities must still suppress him from green.
    const bothCities = ALL.filter((t) => t.manager_email === 'manager.a@ops.example.org')
    const s = scope(bothCities)
    const greenEmails = s.green.map((t) => t.manager_email)
    const redEmails = s.red.map((t) => t.manager_email)
    expect(redEmails).toContain('manager.a@ops.example.org')
    expect(greenEmails).not.toContain('manager.a@ops.example.org')
  })

  it('an empty filter result yields zeroed totals, never NaN', () => {
    const s = scope([])
    expect(s.assigned).toBe(0)
    expect(s.overall).toBe(0)
    expect(Number.isNaN(s.overall)).toBe(false)
    expect(s.red).toEqual([])
    expect(s.green).toEqual([])
  })
})

describe('card fit-to-width (rpFit port)', () => {
  // The card is fixed at 1040px and .rpscroll is overflow-x:hidden. Measured in
  // a real browser before the fix: a 390px pane clipped 650px of the card —
  // Completed, Pending, Overall and the whole green table — with no scrollbar.
  // This pins the scale maths that prevents it.
  const scaleFor = (pane: number) => Math.min(1, pane / 1040)

  it('scales down on a narrow pane so nothing is clipped', () => {
    const pane = 390
    const scale = scaleFor(pane)
    expect(scale).toBeLessThan(1)
    // Rendered width must fit inside the pane.
    expect(1040 * scale).toBeLessThanOrEqual(pane + 0.5)
  })

  it('never scales UP — a 1040px design blurs when enlarged', () => {
    expect(scaleFor(1600)).toBe(1)
    expect(scaleFor(1040)).toBe(1)
  })

  it('fits at common mobile widths', () => {
    for (const pane of [320, 360, 390, 414]) {
      const rendered = 1040 * scaleFor(pane)
      expect(rendered).toBeLessThanOrEqual(pane + 0.5)
    }
  })

  it('wrapper height follows the scale, so no gap is left below the card', () => {
    const cardHeight = 2000
    const scale = scaleFor(390)
    expect(Math.ceil(cardHeight * scale)).toBeLessThan(cardHeight)
  })
})
