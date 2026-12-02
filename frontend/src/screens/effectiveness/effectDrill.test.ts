import { describe, expect, it } from 'vitest'

import { parseDrillToken } from '../../lib/drill'
import { effectDrill } from './effectDrill'

const BASE = { scope: 'national', metricId: 'vpp-per-1000', cohortType: 'painful_prick_vpp' as const, trainedOn: '2026-06-01', windowWeeks: 12 }

function ctxOf(link: { href: string } | { blocked: string }) {
  if (!('href' in link)) throw new Error(`expected an href, got blocked: ${link.blocked}`)
  return parseDrillToken(decodeURIComponent(link.href.slice('#rows/'.length)))
}

describe('effectiveness drill contexts', () => {
  it('the before window is [trained_on - 12w, trained_on), inclusive end on the wire', () => {
    // routes/effect.py _facts_cte: f.e_date >= trained_on - 12w AND f.e_date < trained_on
    const ctx = ctxOf(effectDrill('before', 'denominator', BASE))
    expect(ctx).toMatchObject({ period_type: 'custom', period_start: '2026-03-09', period_end: '2026-05-31', side: 'denominator' })
  })

  it('the after window is [trained_on, trained_on + 12w)', () => {
    const ctx = ctxOf(effectDrill('after', 'denominator', BASE))
    expect(ctx).toMatchObject({ period_start: '2026-06-01', period_end: '2026-08-23' })
  })

  it('the age-segment cohorts carry the segment both sides restrict on', () => {
    expect(ctxOf(effectDrill('before', 'denominator', { ...BASE, cohortType: 'paediatric' })).filters).toEqual({ age_segment: 'paediatric' })
    expect(ctxOf(effectDrill('after', 'numerator', { ...BASE, cohortType: 'geriatric' })).filters).toEqual({ age_segment: 'geriatric' })
  })

  it('a cohort type whose metric has no fact-row predicate stays disabled', () => {
    for (const cohortType of ['difficult_vein', 'dv_watchlist_automation'] as const) {
      expect(effectDrill('before', 'denominator', { ...BASE, cohortType })).toHaveProperty('blocked')
    }
  })

  it('no closed wave means no window to open', () => {
    expect(effectDrill('before', 'denominator', { ...BASE, trainedOn: null })).toHaveProperty('blocked')
    expect(effectDrill('before', 'denominator', { ...BASE, metricId: null })).toHaveProperty('blocked')
  })

  it('an unresolved scope is stated, never silently defaulted', () => {
    expect(effectDrill('after', 'denominator', { ...BASE, scope: null })).toHaveProperty('blocked')
  })
})
