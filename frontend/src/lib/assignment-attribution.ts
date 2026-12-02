import type { AssignmentAttributionCoverage } from './academy-api'

export function assignmentAttributionCoverageNote(
  coverage: AssignmentAttributionCoverage,
): string {
  const total = coverage.assignment_waves
  if (total === 0) {
    return 'Assignment-time attribution coverage unavailable: no assignment waves in this result set.'
  }

  return `Assignment-time attribution coverage among returned assignment waves: department ${coverage.department_exact}/${total} exact; designation ${coverage.designation_exact}/${total} exact; location ${coverage.location_exact}/${total} exact; manager ${coverage.manager_exact}/${total} exact. Current registry fallback fills inexact fields; location and manager are current-only.`
}
