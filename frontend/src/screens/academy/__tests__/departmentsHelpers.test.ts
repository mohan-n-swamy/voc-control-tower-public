import { describe, expect, it } from 'vitest'

import type { AgentDrillDownRow } from '../../../lib/academy-api'
import { RungeID } from '../../../lib/ladder-levels'
import {
  avgCompletion,
  buildExportRows,
  countNotStarted,
  EMPTY_AGENT_FILTERS,
  filterAgentRows,
  filterOptions,
  hasActiveFilter,
  holdsRung,
  initialsFromName,
  progressBadge,
  sortAgentRows,
  type AgentFilters,
} from '../departmentsHelpers'

function row(partial: Partial<AgentDrillDownRow> & Pick<AgentDrillDownRow, 'employee_code' | 'name'>): AgentDrillDownRow {
  return {
    designation: '',
    doj: null,
    location: null,
    reporting_manager: null,
    completion_pct: 0,
    courses_completed: 0,
    courses_assigned: 0,
    modules_done: 0,
    modules_total: 0,
    has_activity: false,
    certifications_held: 0,
    course_ladder: [],
    ladder_counts: {
      [RungeID.EXPERT_CERTIFIED]: 0,
      [RungeID.COMPLETED]: 0,
      [RungeID.INCOMPLETE]: 0,
      [RungeID.NOT_STARTED]: 0,
    },
    avg_assessment_score: null,
    attempts_total: null,
    photo_url: null,
    ...partial,
  }
}

describe('progressBadge', () => {
  it('Assigned when no courses or zero progress', () => {
    expect(progressBadge(row({ employee_code: 'A', name: 'A', courses_assigned: 0 }))).toBe('Assigned')
    expect(progressBadge(row({ employee_code: 'B', name: 'B', courses_assigned: 3 }))).toBe('Assigned')
  })

  it('Complete when completion_pct >= 100 or courses done', () => {
    expect(progressBadge(row({ employee_code: 'C', name: 'C', courses_assigned: 2, courses_completed: 2, completion_pct: 100, has_activity: true }))).toBe('Complete')
  })

  it('In-progress when partial', () => {
    expect(progressBadge(row({ employee_code: 'D', name: 'D', courses_assigned: 4, courses_completed: 1, completion_pct: 25, has_activity: true }))).toBe('In-progress')
  })
})

describe('sortAgentRows', () => {
  const sample = [
    row({ employee_code: '1', name: 'Zed', completion_pct: 10 }),
    row({ employee_code: '2', name: 'Amy', completion_pct: 90 }),
    row({ employee_code: '3', name: 'Mia', completion_pct: 50 }),
  ]

  it('sorts completion_pct desc', () => {
    expect(sortAgentRows(sample, 'completion_pct', 'desc').map((r) => r.employee_code)).toEqual(['2', '3', '1'])
  })

  it('sorts name asc', () => {
    expect(sortAgentRows(sample, 'name', 'asc').map((r) => r.name)).toEqual(['Amy', 'Mia', 'Zed'])
  })

  it('null numeric values sort last', () => {
    const withNull = [
      row({ employee_code: 'a', name: 'A', avg_assessment_score: 80 }),
      row({ employee_code: 'b', name: 'B', avg_assessment_score: null }),
      row({ employee_code: 'c', name: 'C', avg_assessment_score: 40 }),
    ]
    expect(sortAgentRows(withNull, 'avg_assessment_score', 'desc').map((r) => r.employee_code)).toEqual(['a', 'c', 'b'])
  })
})

describe('countNotStarted / avgCompletion', () => {
  it('counts zero-progress agents', () => {
    const agents = [
      row({ employee_code: '1', name: 'A', courses_assigned: 1, has_activity: false }),
      row({ employee_code: '2', name: 'B', completion_pct: 50, courses_completed: 1, courses_assigned: 2, has_activity: true }),
    ]
    expect(countNotStarted(agents)).toBe(1)
    expect(avgCompletion(agents)).toBe(25)
  })

  it('includes active people without an LMS assignment as zero completion', () => {
    const agents = [
      row({ employee_code: '1', name: 'A', completion_pct: 0, courses_assigned: 0, has_activity: false }),
      row({ employee_code: '2', name: 'B', completion_pct: 76, courses_assigned: 1, has_activity: true }),
    ]
    expect(countNotStarted(agents)).toBe(0)
    expect(avgCompletion(agents)).toBe(38)
  })

  it('avgCompletion empty -> 0', () => {
    expect(avgCompletion([])).toBe(0)
  })
})

describe('buildExportRows', () => {
  it('formats null score/attempts via caller formatters', () => {
    const rows = buildExportRows(
      [row({
        employee_code: 'OH1',
        name: 'Ada',
        designation: 'Phlebo',
        doj: '2024-03-15',
        completion_pct: 80,
        courses_completed: 2,
        courses_assigned: 3,
        modules_done: 8,
        modules_total: 10,
        has_activity: true,
        certifications_held: 1,
        course_ladder: [{
          training_id: 'Course A',
          training_name: 'Course A',
          assigned_at: '2026-07-01T00:00:00Z',
          ladder_level: 'expert_certified',
        }],
      })],
      (d) => (d ? '15 Mar 2024' : '—'),
      (n) => (n == null ? '—' : String(n)),
      (n) => (n == null ? '—' : String(n)),
    )
    expect(rows[0]).toEqual([
      'Ada', 'OH1', 'Phlebo', '', '', '15 Mar 2024', '80', '2', '3', '8', '10', '1',
      'Course A [2026-07-01]: expert_certified', 'In-progress', '—', '—',
    ])
  })
})

describe('initialsFromName', () => {
  it('builds two-letter initials', () => {
    expect(initialsFromName('Ada Lovelace')).toBe('AL')
    expect(initialsFromName('Prince')).toBe('PR')
    expect(initialsFromName('')).toBe('?')
  })

  describe('agent filters (PORT-SPEC §4.2)', () => {
    const bengaluru = row({
      employee_code: 'A1',
      name: 'Aarti Kulkarni',
      location: 'Midtown',
      reporting_manager: 'R. Venkatesh',
      designation: 'Senior phlebotomist',
      ladder_counts: {
        [RungeID.EXPERT_CERTIFIED]: 2,
        [RungeID.COMPLETED]: 3,
        [RungeID.INCOMPLETE]: 1,
        [RungeID.NOT_STARTED]: 0,
      },
    })
    const noCerts = row({
      employee_code: 'B2',
      name: 'Rahul Bhatt',
      location: 'Eastgate',
      reporting_manager: 'Anjali Suresh',
      designation: 'Sample logistics',
      ladder_counts: {
        [RungeID.EXPERT_CERTIFIED]: 0,
        [RungeID.COMPLETED]: 1,
        [RungeID.INCOMPLETE]: 1,
        [RungeID.NOT_STARTED]: 4,
      },
    })
    const agents = [bengaluru, noCerts]

    it('returns the same array when nothing is filtered', () => {
      expect(hasActiveFilter(EMPTY_AGENT_FILTERS)).toBe(false)
      expect(filterAgentRows(agents, EMPTY_AGENT_FILTERS)).toBe(agents)
    })

    it('filters each axis independently', () => {
      const only = (f: Partial<AgentFilters>) =>
        filterAgentRows(agents, { ...EMPTY_AGENT_FILTERS, ...f }).map((a) => a.employee_code)
      expect(only({ location: 'Eastgate' })).toEqual(['B2'])
      expect(only({ manager: 'R. Venkatesh' })).toEqual(['A1'])
      expect(only({ role: 'Sample logistics' })).toEqual(['B2'])
    })

    it('combines axes as AND, not OR', () => {
      expect(
        filterAgentRows(agents, {
          ...EMPTY_AGENT_FILTERS,
          location: 'Midtown',
          manager: 'Anjali Suresh',
        }),
      ).toEqual([])
    })

    it('matches an outcome the agent holds on at least one course', () => {
      const byOutcome = (outcome: AgentFilters['outcome']) =>
        filterAgentRows(agents, { ...EMPTY_AGENT_FILTERS, outcome }).map((a) => a.employee_code)
      expect(byOutcome(RungeID.EXPERT_CERTIFIED)).toEqual(['A1'])
      expect(byOutcome(RungeID.NOT_STARTED)).toEqual(['B2'])
      // Both hold at least one Completed course.
      expect(byOutcome(RungeID.COMPLETED)).toEqual(['A1', 'B2'])
    })

    it('treats a zero count as not holding the rung', () => {
      expect(holdsRung(noCerts, RungeID.EXPERT_CERTIFIED)).toBe(false)
      expect(holdsRung(bengaluru, RungeID.EXPERT_CERTIFIED)).toBe(true)
    })

    it('survives a row whose ladder_counts is missing the rung entirely', () => {
      // A payload that carries no rung keys at all — the type permits it, and a
      // partial API response really can look like this.
      const sparse = row({ employee_code: 'C3', name: 'Sparse Row' })
      sparse.ladder_counts = {}
      expect(holdsRung(sparse, RungeID.COMPLETED)).toBe(false)
      expect(
        filterAgentRows([sparse], { ...EMPTY_AGENT_FILTERS, outcome: RungeID.COMPLETED }),
      ).toEqual([])
    })

    it('builds sorted option lists from the rows on screen, dropping blanks', () => {
      const withBlank = [...agents, row({ employee_code: 'D4', name: 'No Location' })]
      expect(filterOptions(withBlank, 'location')).toEqual(['Eastgate', 'Midtown'])
      expect(filterOptions(withBlank, 'reporting_manager')).toEqual(['Anjali Suresh', 'R. Venkatesh'])
      expect(filterOptions(withBlank, 'designation')).toEqual(['Sample logistics', 'Senior phlebotomist'])
    })
  })
})
