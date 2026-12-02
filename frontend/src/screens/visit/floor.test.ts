import { describe, expect, it } from 'vitest'
import { defHref, logInterventionHref, pngFooterText, rawRowsHref, startSessionHref, visitPngFilename } from './floor'

describe('visit floor (C12)', () => {
  it('PNG filename carries tab, scope and as-of', () => {
    expect(visitPngFilename('due', { kind: 'city', city_code: 'BLR' }, '2026-08-30T03:00:00+00:00'))
      .toBe('visit-due-BLR-2026-08-30T030000.png')
    expect(visitPngFilename('bottom', 'national', null)).toBe('visit-bottom-national-no-build.png')
  })

  it('PNG footer carries scope · as-of · provisional · tab', () => {
    expect(pngFooterText('requests', { kind: 'hmo', hub_ids: [1] }, '2026-08-30T03:00:00+00:00', true))
      .toBe('scope hmo · as of 2026-08-30T03:00:00+00:00 · provisional · Requests')
  })

  it('rawRowsHref preserves every filter key verbatim into #rows', () => {
    const href = rawRowsHref({ metric: 'vpp-per-1000', side: 'num', scope: 'BLR', since: '2026-01-01', until: '2026-01-31', place_id: 7 })
    expect(href.startsWith('#rows?')).toBe(true)
    const sp = new URLSearchParams(href.slice('#rows?'.length))
    expect(Object.fromEntries(sp)).toEqual({ metric: 'vpp-per-1000', side: 'num', scope: 'BLR', since: '2026-01-01', until: '2026-01-31', place_id: '7' })
  })

  it('definitions and V2-LOG hand-offs are links only', () => {
    expect(defHref('hub-bottom-x-pct')).toBe('#definitions/hub-bottom-x-pct')
    expect(startSessionHref(7)).toBe('#log?place=7&mode=field')
    expect(logInterventionHref(42)).toBe('#log?specialist=42&prefill=1')
  })
})
