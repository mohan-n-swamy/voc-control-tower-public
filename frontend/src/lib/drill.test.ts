import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

import { composeRowSentence, drillHref, drillToRows, drillToken, parseDrillToken, type DrillContext } from './drill'

const EM_DASH = String.fromCharCode(8212)
const SOURCE = readFileSync(fileURLToPath(new URL('./drill.ts', import.meta.url)), 'utf8')

const DRILL_SCENARIOS: Record<string, DrillContext> = {
  numerator: {
    metric_id: 'vpp-per-1000',
    side: 'numerator',
    scope: 'national',
    period_type: 'month',
    period_start: '2026-07-01',
    filters: { city: 'BLR' },
  },
  denominator: {
    metric_id: 'vpp-per-1000',
    side: 'denominator',
    scope: 'BLR',
    period_type: 'month',
    period_start: '2026-07-01',
    rate: '4.9',
    filters: { hub_id: '12', channel: 'At-Home' },
  },
  hmo: {
    metric_id: 'specialist-nps',
    side: 'denominator',
    scope: 'hmo:77',
    period_type: 'rolling',
    period_start: '2026-06-01',
    period_days: 90,
    saved_filter: 'nps_lte3',
    filters: {},
  },
  empty: {
    metric_id: 'orders-completed',
    side: 'denominator',
    scope: 'national',
    period_type: 'custom',
    period_start: '2026-07-01',
    period_end: '2026-07-14',
    filters: {},
  },
}

describe('drill token round-trip (INV-1 step 1, verbatim)', () => {
  for (const [name, ctx] of Object.entries(DRILL_SCENARIOS)) {
    it(`${name}: parse(token(ctx)) deep-equals ctx and re-serialises byte-identically`, () => {
      const token = drillToken(ctx)
      const back = parseDrillToken(token)
      expect(back).toEqual(ctx)
      expect(drillToken(back)).toBe(token)
    })
  }

  it('emits context keys first, filters in vocabulary order', () => {
    expect(drillToken(DRILL_SCENARIOS.denominator)).toBe(
      'metric_id=vpp-per-1000;side=denominator;scope=BLR;period_type=month;period_start=2026-07-01;rate=4.9;channel=At-Home;hub_id=12',
    )
  })

  it('throws on an unknown filter key at link-build time', () => {
    expect(() => drillToken({ ...DRILL_SCENARIOS.numerator, filters: { hub: '12' } })).toThrow(/unknown filter key 'hub'/)
  })

  it('throws on an unknown key when parsing', () => {
    expect(() => parseDrillToken('metric_id=x;side=numerator;period_type=month;period_start=2026-07-01;hub=1')).toThrow(/unknown key/)
  })

  it('throws when a required context key is missing', () => {
    expect(() => parseDrillToken('metric_id=x;side=numerator')).toThrow(/missing period_type/)
  })

  it('rejects a side outside numerator | denominator', () => {
    expect(() => parseDrillToken('metric_id=x;side=either;period_type=month;period_start=2026-07-01')).toThrow(/side/)
  })

  it('drillHref / drillToRows produce the #rows/ family with an encoded token', () => {
    expect(drillHref(DRILL_SCENARIOS.numerator)).toBe(`#rows/${encodeURIComponent(drillToken(DRILL_SCENARIOS.numerator))}`)
    expect(drillToRows('vpp-per-1000', 'numerator', { scope: 'national', period_type: 'month', period_start: '2026-07-01', filters: { city: 'BLR' } })).toBe(
      drillHref(DRILL_SCENARIOS.numerator),
    )
  })
})

describe('composeRowSentence (R43, locked template)', () => {
  it('is character-pinned for a full slot set', () => {
    const s = composeRowSentence({
      'scope-label': 'Westside hub',
      'period-label': 'Jul 2026',
      'metric-label': 'VPP/1000',
      rate: '4.9',
      'numerator-n': '6',
      'numerator-phrase': 'painful pricks',
      'denominator-n': '1,224',
      'denominator-phrase': 'completed At-Home orders',
      'side-n': '6',
      side: 'numerator',
      'as-of': '27 Aug 02:15',
    })
    expect(s).toBe(
      'Westside hub, Jul 2026, VPP/1000 = 4.9: 6 painful pricks over 1,224 completed At-Home orders. Showing the 6 numerator rows. Data as of 27 Aug 02:15 IST.',
    )
  })

  it('renders every null/undefined slot as an em dash, never 0', () => {
    const s = composeRowSentence({ 'metric-label': 'VPP/1000', rate: null, 'numerator-n': undefined })
    expect(s).toBe(
      `${EM_DASH}, ${EM_DASH}, VPP/1000 = ${EM_DASH}: ${EM_DASH} ${EM_DASH} over ${EM_DASH} ${EM_DASH}. Showing the ${EM_DASH} ${EM_DASH} rows. Data as of ${EM_DASH} IST.`,
    )
    expect(s).not.toContain(' 0 ')
  })

  it('the module carries no mock figures (4.9, 1,224, Westside) outside tests', () => {
    expect(SOURCE).not.toMatch(/4\.9|1,224|1224|Westside/)
  })
})
