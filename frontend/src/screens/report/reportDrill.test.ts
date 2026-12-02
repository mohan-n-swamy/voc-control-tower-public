import { describe, expect, it } from 'vitest'

import { parseDrillToken } from '../../lib/drill'
import { makeReportDrill } from './reportDrill'

const WEEK = { period_start: '2026-08-17', period_end: '2026-08-23' }
const INCENTIVE = { period_start: '2026-07-21', period_end: '2026-08-20' }

/** Every produced href must survive the ONE consumer's parser (RawRowsApp). */
function ctxOf(link: { href: string } | { blocked: string }) {
  if (!('href' in link)) throw new Error(`expected an href, got blocked: ${link.blocked}`)
  expect(link.href.startsWith('#rows/')).toBe(true)
  return parseDrillToken(decodeURIComponent(link.href.slice('#rows/'.length)))
}

describe('report drill contexts', () => {
  it('an ISO-week city cell drills to that city, that week, that side', () => {
    const ctx = ctxOf(makeReportDrill('national', 'iso_week', 'city')(WEEK, 'BLR', 'vpp-per-1000', 'numerator'))
    expect(ctx).toMatchObject({
      metric_id: 'vpp-per-1000',
      side: 'numerator',
      scope: 'national',
      period_type: 'week',
      period_start: '2026-08-17',
      filters: { city: 'BLR' },
    })
    // week windows are derived from period_start server-side (routes/rows.py)
    expect(ctx.period_end).toBeUndefined()
  })

  it('a total-dimension cell carries no filter, and honours an hmo scope', () => {
    const ctx = ctxOf(makeReportDrill('hmo:77', 'calendar_month', 'total')({ period_start: '2026-08-01', period_end: '2026-08-31' }, null, 'orders-completed', 'denominator'))
    expect(ctx).toMatchObject({ scope: 'hmo:77', period_type: 'month', side: 'denominator', filters: {} })
  })

  it('the incentive period carries its inclusive end, which the rows API needs', () => {
    const ctx = ctxOf(makeReportDrill('BLR', 'incentive', 'city')(INCENTIVE, 'BLR', 'vpp-per-1000', 'numerator'))
    expect(ctx.period_type).toBe('trainer_incentive')
    expect(ctx.period_end).toBe('2026-08-20')
  })

  it('the report age-segment labels map onto the rows filter vocabulary', () => {
    const drill = makeReportDrill('national', 'iso_week', 'age_segment')
    expect(ctxOf(drill(WEEK, 'Neither pediatric nor geriatric', 'vpp-per-1000', 'numerator')).filters).toEqual({ age_segment: 'neither' })
    // 'Pediatric' / 'Geriatric' alias server-side after .lower() — passed through verbatim
    expect(ctxOf(drill(WEEK, 'Pediatric', 'vpp-per-1000', 'numerator')).filters).toEqual({ age_segment: 'Pediatric' })
  })

  it('a dimension outside DRILL_KEYS stays disabled and says why', () => {
    for (const dim of ['tenure_cohort', 'city_tenure'] as const) {
      const link = makeReportDrill('national', 'iso_week', dim)(WEEK, 'BLR × 0-3m', 'vpp-per-1000', 'numerator')
      expect(link).toHaveProperty('blocked')
      expect('blocked' in link && link.blocked).toMatch(/tenure/)
    }
  })

  it('an unresolved scope is stated, never silently defaulted to national', () => {
    const link = makeReportDrill(null, 'iso_week', 'city')(WEEK, 'BLR', 'vpp-per-1000', 'numerator')
    expect(link).toHaveProperty('blocked')
  })

  it('a value the token grammar forbids blocks instead of throwing in a table cell', () => {
    const link = makeReportDrill('national', 'iso_week', 'channel')(WEEK, 'ServiceHub;At-Home', 'vpp-per-1000', 'numerator')
    expect(link).toHaveProperty('blocked')
  })
})
