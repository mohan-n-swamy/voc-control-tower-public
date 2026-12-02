import { describe, expect, it } from 'vitest'
import { SEP_2026_COMBINED as SEP } from './goldenFlowTarget.fixture'
import {
  DEFAULT_PLAN, DRAIN_ORDER, GF_TARGET_PCT, bestRemoval, fmtDpmo, fmtPctOrders, gapToTarget, goldenPctIfRemoved,
  isRolling, monthStatus, planFlows, readCombos, recoveredByReason, roundToTotal, soleCause, targetSankeyMetrics,
  trendFetchFrom, trendStart,
} from './goldenFlowTarget'

const r2 = (v: number | null | undefined) => (v == null ? v : Math.round(v * 100) / 100)

// Expected values come from the independent Python recompute of 2026-10-22
// v2 (.private-data/golden-flow-leaks-20261022/analysis-output-v2.txt, sankey-output-v2.txt).
describe('path to target on September 2026, combined scope', () => {
  it('actual flows match the stored rollup and the first-leak Sankey', () => {
    const p = planFlows(SEP)!
    expect(r2(p.goldenPct)).toBe(83.92)
    expect(p.golden).toBe(92222)
    expect(p.drains).toEqual({ g1: 3693, g2: 70, g3: 5610, g8: 124, g5: 1062, g4: 6934, g6: 123, g7: 57 })
  })

  it('removing one or two leaks', () => {
    expect(r2(goldenPctIfRemoved(SEP, ['g4']))).toBe(90.2)
    expect(r2(goldenPctIfRemoved(SEP, ['g3']))).toBe(88.6)
    expect(r2(goldenPctIfRemoved(SEP, ['g3', 'g4']))).toBe(95.16)
    expect(bestRemoval(SEP, 1)!.leaks).toEqual(['g4'])
    expect(bestRemoval(SEP, 2)!.leaks).toEqual(['g3', 'g4'])
    expect(r2(bestRemoval(SEP, 3)!.goldenPct)).toBe(98.41)
  })

  it('sole-cause orders', () => {
    expect(soleCause(SEP)).toMatchObject({ g4: 6902, g3: 5142, g1: 2126, g5: 879 })
  })

  it('default plan clears the target and its recoveries add up', () => {
    const p = planFlows(SEP, DEFAULT_PLAN)!
    expect(r2(p.goldenPct)).toBe(91.41)
    expect(p.goldenPct).toBeGreaterThan(GF_TARGET_PCT)
    const rec = recoveredByReason(SEP, DEFAULT_PLAN)!
    expect(rec.map(x => [x.reason, Math.round(x.orders)])).toEqual([['g4', 4141], ['g3', 3085], ['g1', 638], ['multiple', 368]])
    expect(rec.reduce((s, x) => s + x.orders, 0)).toBeCloseTo(p.golden - 92222, 6)
  })

  it('gap to target', () => {
    expect(gapToTarget(SEP)).toEqual({ orders: 7783, pts: expect.closeTo(7.08, 2) })
  })

  it('target Sankey metrics are integers that sum to orders', () => {
    const t = targetSankeyMetrics(SEP, DEFAULT_PLAN)!
    const total = DRAIN_ORDER.reduce((s, k) => s + (t[`stage_drain_${k}`] as number), 0) + (t.golden_count as number)
    expect(total).toBe(109895)
    expect(t.golden_count).toBe(100454)
    expect(t.stage_drain_g3).toBe(2402)
    expect(t.stage_drain_g4).toBe(2876)
  })

  it('report-late split keeps the actual proportions and sums to the target report-late drain', () => {
    const t = targetSankeyMetrics({ ...SEP, stage_drain_lab_delay: 4506, stage_drain_delivery_delay: 2264, stage_drain_timing_unknown: 164 }, DEFAULT_PLAN)!
    const parts = [t.stage_drain_lab_delay, t.stage_drain_delivery_delay, t.stage_drain_timing_unknown] as number[]
    expect(parts.reduce((s, v) => s + v, 0)).toBe(t.stage_drain_g4)
    expect(parts[0] / t.stage_drain_g4!).toBeCloseTo(4506 / 6934, 2)
  })
})

describe('legacy periods (no combination rows)', () => {
  const legacy = { denominator: 79376, golden_count: 68560, g3_count: 1942 }
  it('read as unknown, never as zero', () => {
    expect(readCombos(legacy)).toBeNull()
    expect(planFlows(legacy, DEFAULT_PLAN)).toBeNull()
    expect(goldenPctIfRemoved(legacy, ['g4'])).toBeNull()
    expect(soleCause(legacy)).toBeNull()
    expect(targetSankeyMetrics(legacy, DEFAULT_PLAN)).toBeNull()
  })
  it('an all-golden period is known, with nothing to recover', () => {
    expect(readCombos({ denominator: 10, golden_count: 10 })).toEqual([])
    expect(goldenPctIfRemoved({ denominator: 10, golden_count: 10 }, ['g4'])).toBe(100)
  })
  it('the gap is still known without combinations', () => {
    expect(gapToTarget(legacy)!.orders).toBe(Math.ceil(0.91 * 79376) - 68560)
  })
})

describe('helpers', () => {
  it('roundToTotal keeps the total', () => {
    expect(roundToTotal([1.4, 1.4, 1.2], 4)).toEqual([2, 1, 1])
  })
  it('one unit per formatter', () => {
    expect(fmtPctOrders(6.3512)).toBe('6.35% of orders')
    expect(fmtDpmo(738.8)).toBe('739 DPMO')
    expect(fmtPctOrders(null)).toBe('—')
    expect(fmtDpmo(undefined)).toBe('—')
    expect(fmtPctOrders(6.35)).not.toMatch(/DPMO/)
    expect(fmtDpmo(739)).not.toMatch(/%/)
  })
})

describe('review findings (2026-10-22)', () => {
  it('a zero-order month reads unknown, not empty', () => {
    expect(readCombos({ denominator: 0, golden_count: 0 })).toBeNull()
  })
  it('roundToTotal refuses a total it cannot reach', () => {
    expect(() => roundToTotal([1.2, 1.2], 5)).toThrow(RangeError)
  })
})

describe('month-wise trend window (PRD R8, R9)', () => {
  it('window: every month from Jan 2026, then the 12 calendar months ending at the last stored month', () => {
    expect(trendStart('2026-10-01')).toBe('2026-01-01')
    expect(trendStart('2026-12-01')).toBe('2026-01-01')
    expect(trendStart('2027-01-01')).toBe('2026-02-01')
    expect(trendStart('2027-03-01')).toBe('2026-04-01')
  })
  it('fetch bound stays inside the API 550-day span cap and leaves room for a lagging month', () => {
    expect(trendFetchFrom('2026-10-23')).toBe('2026-01-01')
    expect(trendFetchFrom('2027-07-06')).toBe('2026-03-01') // Grok 2026-10-23: Jan 2026 would be 551 days
    const day = (s: string) => Date.UTC(Number(s.slice(0, 4)), Number(s.slice(5, 7)) - 1, Number(s.slice(8, 10)))
    for (let y = 2026; y <= 2030; y++) for (let m = 1; m <= 12; m++) {
      const today = `${y}-${String(m).padStart(2, '0')}-${m === 2 ? 28 : m === 4 || m === 6 || m === 9 || m === 11 ? 30 : 31}`
      expect((day(today) - day(trendFetchFrom(today))) / 86400000, today).toBeLessThanOrEqual(550) // _MAX_SPAN_DAYS
      // the 12-month window ending 4 months before today is fully fetched
      const lag = `${m > 4 ? y : y - 1}-${String(((m - 5 + 12) % 12) + 1).padStart(2, '0')}-01`
      expect(trendFetchFrom(today) <= trendStart(lag), today).toBe(true)
    }
  })
  it('rolls only once months since Jan 2026 exceed 12', () => {
    expect(isRolling('2026-12-01')).toBe(false)
    expect(isRolling('2027-01-01')).toBe(true)
  })
  it('month status: current with flow, current without flow, previous otherwise', () => {
    expect(monthStatus('current', true)).toBe('cur')
    expect(monthStatus('current', false)).toBe('none')
    expect(monthStatus('previous', true)).toBe('prev')
    expect(monthStatus(null, false)).toBe('prev')
  })
})
