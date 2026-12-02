import { describe, expect, it } from 'vitest'
import { buildHeatmapReason, hrefDvVppRows, hrefLogIntervention, hrefOpenRecord } from './heatmapLinks'
import { parseDrillToken } from '../../lib/drill'
import type { HeatmapCellDetail, HeatmapParams } from '../../api/heatmap'

describe('heatmap handoffs', () => {
  const sel = { specialist_id: 592, column: 'vpp', persistence_tier: 'tier 1', scope: 'national', period_label: '90d', channel: 'all', segment: 'all' }

  it('pins the reason string', () => {
    expect(buildHeatmapReason(sel)).toBe('tier 1, VPP, 90d, national scope')
  })

  it('builds hash-only handoffs', () => {
    expect(hrefLogIntervention(592)).toBe('#log?specialist=592&prefill=1')
    expect(hrefOpenRecord(sel)).toMatch(/^#specialist:592\?/)
  })

  it('DV drill preserves the exact server window, side and closed filter keys', () => {
    const detail = { specialist_id: 592, period_start: '2026-06-08', period_end: '2026-09-07',
      cell: { rate_per_1000: 50 } } as HeatmapCellDetail
    const params = { scope: 'hmo:77', period_type: 'rolling', period_days: 90,
      channel: 'all', segment: 'geriatric', mode: 'per_1000' } as HeatmapParams
    for (const side of ['numerator', 'denominator'] as const) {
      const href = hrefDvVppRows(detail, params, side)
      const drill = parseDrillToken(decodeURIComponent(href.slice('#rows/'.length)))
      expect(drill).toEqual({ metric_id: 'vpp-per-1000-difficult-vein', side, scope: 'hmo:77',
        period_type: 'custom', period_start: '2026-06-08', period_end: '2026-09-06', rate: '50',
        filters: { channel: 'At-Home', specialist_id: '592', age_segment: 'geriatric' } })
    }
  })
})
