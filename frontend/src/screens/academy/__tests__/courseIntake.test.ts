import { describe, expect, it } from 'vitest'

import {
  createCoursePolicyUrl,
  daysUnmeasured,
  learnersAffected,
  rankByExposure,
  seedPolicy,
  unconfiguredCoursesUrl,
  validatePolicy,
  type UnconfiguredCourseRow,
} from '../courseIntake'

function row(
  course_name: string,
  learner_count: number,
  first_assigned_on: string | null = null,
): UnconfiguredCourseRow {
  return { course_name, learner_count, first_assigned_on }
}

// Fixed clock: a real Date.now() would make the age assertions drift.
const NOW = new Date('2026-07-28T00:00:00Z')

describe('unconfigured-course intake', () => {
  it('points at the endpoints the backend actually serves', () => {
    expect(unconfiguredCoursesUrl()).toBe('/v1/TrainingAcademy/course-config/unconfigured')
    expect(createCoursePolicyUrl()).toBe('/v1/TrainingAcademy/course-config/')
  })

  describe('daysUnmeasured', () => {
    it('counts whole days since the first assignment', () => {
      expect(daysUnmeasured(row('A', 1, '2026-07-18'), NOW)).toBe(10)
      expect(daysUnmeasured(row('A', 1, '2025-07-28'), NOW)).toBe(365)
    })

    it('returns null rather than 0 when the date is missing or unparseable', () => {
      // 0 would read as "arrived today" and hide an old gap.
      expect(daysUnmeasured(row('A', 1, null), NOW)).toBeNull()
      expect(daysUnmeasured(row('A', 1, 'not-a-date'), NOW)).toBeNull()
    })

    it('clamps a future-dated assignment at zero', () => {
      expect(daysUnmeasured(row('A', 1, '2026-08-30'), NOW)).toBe(0)
    })
  })

  describe('rankByExposure', () => {
    it('puts the most learners first', () => {
      const ranked = rankByExposure(
        [row('Small', 3, '2026-01-01'), row('Big', 90, '2026-07-01')],
        NOW,
      )
      expect(ranked.map((r) => r.course_name)).toEqual(['Big', 'Small'])
    })

    it('breaks a tie on how long it has gone unmeasured', () => {
      const ranked = rankByExposure(
        [row('Recent', 40, '2026-07-20'), row('Old', 40, '2025-09-01')],
        NOW,
      )
      expect(ranked.map((r) => r.course_name)).toEqual(['Old', 'Recent'])
    })

    it('sorts a missing date last within its learner-count band, then by name', () => {
      const ranked = rankByExposure(
        [row('Zulu', 5, null), row('Alpha', 5, null), row('Dated', 5, '2026-06-01')],
        NOW,
      )
      expect(ranked.map((r) => r.course_name)).toEqual(['Dated', 'Alpha', 'Zulu'])
    })

    it('does not mutate the caller’s array', () => {
      const input = [row('A', 1), row('B', 9)]
      const copy = [...input]
      rankByExposure(input, NOW)
      expect(input).toEqual(copy)
    })
  })

  it('sums the learners whose compliance is currently unmeasurable', () => {
    expect(learnersAffected([row('A', 12), row('B', 30)])).toBe(42)
    expect(learnersAffected([])).toBe(0)
  })

  describe('validatePolicy', () => {
    it('accepts a sane policy', () => {
      expect(validatePolicy(seedPolicy('Painless Single Prick')).ok).toBe(true)
    })

    it('accepts a permanent certificate (null recertification)', () => {
      const p = { ...seedPolicy('X'), validity_months: null }
      expect(validatePolicy(p).ok).toBe(true)
    })

    it('rejects a completion window outside 1..365', () => {
      for (const days of [0, -5, 366, 3.5]) {
        const v = validatePolicy({ ...seedPolicy('X'), completion_window_days: days })
        expect(v.ok).toBe(false)
        if (!v.ok) expect(v.problems.join(' ')).toContain('Completion window')
      }
    })

    it('rejects a course name that did not come from the list', () => {
      const v = validatePolicy({ ...seedPolicy(''), course_name: '   ' })
      expect(v.ok).toBe(false)
      if (!v.ok) expect(v.problems.join(' ')).toContain('unconfigured list')
    })

    it('rejects an unknown tier', () => {
      const v = validatePolicy({
        ...seedPolicy('X'),
        tier: 'Optional' as unknown as ReturnType<typeof seedPolicy>['tier'],
      })
      expect(v.ok).toBe(false)
      if (!v.ok) expect(v.problems.join(' ')).toContain('Tier')
    })

    it('reports every problem at once, not just the first', () => {
      const v = validatePolicy({
        ...seedPolicy(''),
        completion_window_days: 0,
        validity_months: 0,
      })
      expect(v.ok).toBe(false)
      if (!v.ok) expect(v.problems.length).toBeGreaterThanOrEqual(3)
    })
  })

  it('seeds the form without pretending the placeholder is policy', () => {
    const p = seedPolicy('Biomedical waste handling')
    expect(p.course_name).toBe('Biomedical waste handling')
    // 30/12 are the placeholder values the unconfigured state exists to flag —
    // they seed the form, and the UI must label them unset until saved.
    expect(p.completion_window_days).toBe(30)
    expect(p.validity_months).toBe(12)
    expect(p.dept_mandatory).toEqual([])
  })
})
