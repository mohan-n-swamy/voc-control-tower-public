import { describe, expect, it } from 'vitest'

import { assignmentAttributionCoverageNote } from '../assignment-attribution'

describe('assignmentAttributionCoverageNote', () => {
  it('reports every exact numerator against the assignment-wave denominator', () => {
    expect(assignmentAttributionCoverageNote({
      assignment_waves: 12,
      department_exact: 3,
      department_pct_exact: 25,
      designation_exact: 2,
      designation_pct_exact: 16.7,
      location_exact: 0,
      location_pct_exact: 0,
      manager_exact: 0,
      manager_pct_exact: 0,
    })).toBe(
      'Assignment-time attribution coverage among returned assignment waves: department 3/12 exact; designation 2/12 exact; location 0/12 exact; manager 0/12 exact. Current registry fallback fills inexact fields; location and manager are current-only.',
    )
  })

  it('does not manufacture a percentage or ratio without a denominator', () => {
    expect(assignmentAttributionCoverageNote({
      assignment_waves: 0,
      department_exact: 0,
      department_pct_exact: null,
      designation_exact: 0,
      designation_pct_exact: null,
      location_exact: 0,
      location_pct_exact: null,
      manager_exact: 0,
      manager_pct_exact: null,
    })).toBe('Assignment-time attribution coverage unavailable: no assignment waves in this result set.')
  })
})
