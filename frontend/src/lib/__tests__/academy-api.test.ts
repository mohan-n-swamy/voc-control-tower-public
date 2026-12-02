import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  ACADEMY_BASE,
  type AuditExportResponse,
  __resetLegendCacheForTests,
  auditExportUrl,
  capabilityUrl,
  deptAgentsUrl,
  displayOrDash,
  followupsUrl,
  fmtDoj,
  fmtPct,
  fmtScore,
  learnerProfileUrl,
  learnersSearchUrl,
  legendUrl,
  localLegendFallback,
  meUrl,
  myTeamUrl,
  summaryUrl,
  trainingDetailUrl,
  trainingsUrl,
} from '../academy-api'

afterEach(() => {
  __resetLegendCacheForTests()
  vi.restoreAllMocks()
})

describe('academy-api URL builders (lld.md §1 paths)', () => {
  it('locks the base path', () => {
    expect(ACADEMY_BASE).toBe('/v1/TrainingAcademy')
  })

  it('builds every v1 read path', () => {
    expect(summaryUrl()).toBe('/v1/TrainingAcademy/summary')
    expect(trainingsUrl()).toBe('/v1/TrainingAcademy/trainings')
    expect(trainingDetailUrl('Phlebotomy Basics')).toBe(
      '/v1/TrainingAcademy/trainings/Phlebotomy%20Basics',
    )
    expect(deptAgentsUrl('OPS')).toBe('/v1/TrainingAcademy/departments/OPS/agents')
    expect(learnersSearchUrl('TrainingLead')).toBe('/v1/TrainingAcademy/learners?q=TrainingLead')
    expect(learnerProfileUrl('ORG-1234')).toBe('/v1/TrainingAcademy/learner/ORG-1234')
    expect(meUrl()).toBe('/v1/TrainingAcademy/me')
    expect(myTeamUrl()).toBe('/v1/TrainingAcademy/my-team')
    expect(legendUrl()).toBe('/v1/TrainingAcademy/legend')
    expect(auditExportUrl('mandatory')).toBe(
      '/v1/TrainingAcademy/audit-export?scope=mandatory',
    )
  })

  it('capability query encodes required + optional filters', () => {
    expect(
      capabilityUrl({
        course: 'Phlebotomy Basics',
        level: 'Certified',
        dept: 'OPS',
        include_expired: false,
      }),
    ).toBe(
      '/v1/TrainingAcademy/capability?course=Phlebotomy+Basics&level=Certified&dept=OPS&include_expired=false',
    )
  })

  it('followups query omits empty params', () => {
    expect(followupsUrl()).toBe('/v1/TrainingAcademy/followups')
    expect(followupsUrl({ course: 'X', group_by: 'location' })).toBe(
      '/v1/TrainingAcademy/followups?course=X&group_by=location',
    )
  })

  it('encodes employee codes with reserved characters', () => {
    expect(learnerProfileUrl('ORG/1 2')).toBe('/v1/TrainingAcademy/learner/ORG%2F1%202')
  })
})

describe('audit export contract', () => {
  it('allows no server CSV URL because the client builds the CSV locally', () => {
    const response: AuditExportResponse = {
      scope: 'mandatory',
      rows: [],
      generated_at: '2026-07-19T06:00:00Z',
      last_synced_at: '2026-07-19T05:00:00Z',
      assignment_attribution: {
        assignment_waves: 0,
        department_exact: 0,
        department_pct_exact: null,
        designation_exact: 0,
        designation_pct_exact: null,
        location_exact: 0,
        location_pct_exact: null,
        manager_exact: 0,
        manager_pct_exact: null,
      },
      csv_download_url: null,
    }

    expect(response.csv_download_url).toBeNull()
  })
})

describe('null-safety formatters (prd.md F15)', () => {
  it('displayOrDash maps null/empty → em-dash', () => {
    expect(displayOrDash(null)).toBe('Not available')
    expect(displayOrDash(undefined)).toBe('Not available')
    expect(displayOrDash('')).toBe('Not available')
    expect(displayOrDash('TrainingLead')).toBe('TrainingLead')
    expect(displayOrDash(0)).toBe('0')
  })

  it('fmtDoj: null → em-dash; ISO date → DD Mon YYYY', () => {
    expect(fmtDoj(null)).toBe('Not available')
    expect(fmtDoj(undefined)).toBe('Not available')
    expect(fmtDoj('')).toBe('Not available')
    expect(fmtDoj('not-a-date')).toBe('Not available')
    expect(fmtDoj('2024-03-15')).toBe('15 Mar 2024')
  })

  it('fmtPct: null → em-dash; number → whole percent', () => {
    expect(fmtPct(null)).toBe('Not available')
    expect(fmtPct(undefined)).toBe('Not available')
    expect(fmtPct(62.29)).toBe('62%')
    expect(fmtPct(62.29, 1)).toBe('62.3%')
  })

  it('fmtScore: either side null → em-dash', () => {
    expect(fmtScore(null, 100)).toBe('Not available')
    expect(fmtScore(85, null)).toBe('85')
    expect(fmtScore(85, 100)).toBe('85/100')
  })
})

describe('localLegendFallback', () => {
  it('mirrors LLD §1.13 shape from local constants', () => {
    const leg = localLegendFallback()
    expect(leg.thresholds).toEqual({
      CERTIFIED_MIN_SCORE: 90,
      DISTINCTION_MIN_SCORE: 80,
    })
    expect(leg.validity_expiring_window_days).toBe(30)
    expect(leg.levels).toHaveLength(4)
    expect(leg.levels[0].level).toBe('expert_certified')
  })
})
