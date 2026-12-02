import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { PathToTarget, type PathPeriod } from './GoldenFlowPathView'
import { SEP_2026_COMBINED } from './goldenFlowTarget.fixture'

const G = ['g1', 'g2', 'g3', 'g4', 'g5', 'g6', 'g7', 'g8']

// What GET /golden-flow returns per month: counts, combos (spec 219 months only), and the API's
// unit keys pct_orders_gX / dpmo_gX / dpmo_all derived from the counts (DPMO_OPPORTUNITIES = 86).
function withUnits(m: Record<string, number>): Record<string, number> {
  const out: Record<string, number> = { ...m }
  let all = 0
  for (const g of G) {
    const c = out[`${g}_count`]
    out[`pct_orders_${g}`] = Math.round((c / m.denominator) * 10000) / 100
    out[`dpmo_${g}`] = Math.round((c * 1e6) / (m.denominator * 86) * 10) / 10
    all += c
  }
  out.dpmo_all = Math.round((all * 1e6) / (m.denominator * 86) * 10) / 10
  out.dpmo_opportunities = 86
  return out
}
function countsFromCombos(m: Record<string, number>): Record<string, number> {
  const out: Record<string, number> = { ...m }
  for (const g of G) out[`${g}_count`] = Object.entries(m).filter(([k]) => k.startsWith('combo_') && k.slice(6).split('+').includes(g)).reduce((s, [, v]) => s + v, 0)
  return out
}
// A month stored before spec 219: counts but no combo_* rows.
const legacy = (start: string, denominator: number, golden: number, counts: number[]): PathPeriod => ({
  period_start: start, provisional: false,
  metrics: withUnits({ denominator, golden_count: golden, ...Object.fromEntries(G.map((g, i) => [`${g}_count`, counts[i]])) }),
})
const SEP: PathPeriod = {
  period_start: '2026-09-01', provisional: false,
  metrics: withUnits({ ...countsFromCombos(SEP_2026_COMBINED), stage_drain_lab_delay: 4506, stage_drain_delivery_delay: 2264, stage_drain_timing_unknown: 164 }),
}
// Jul: previous rules (not backfilled). Sep: current rules with flow data. Oct: current rules, no flow yet.
const PERIODS: PathPeriod[] = [
  { ...legacy('2026-07-01', 100274, 85364, [3259, 147, 3398, 8366, 1043, 200, 180, 150]), rules: 'previous' },
  { ...SEP, rules: 'current' },
  { ...legacy('2026-10-01', 77208, 64000, [2500, 80, 6000, 5000, 800, 30, 120, 90]), provisional: true, rules: 'current' },
]
const SCOPE = ['At-Home', 'In-Clinic', 'ServiceHub']
const html = renderToStaticMarkup(<PathToTarget periods={PERIODS} scope={SCOPE} />)
const texts = (markup: string) => [...markup.matchAll(/>([^<>]+)</g)].map(m => m[1].trim()).filter(Boolean)
const cells = (markup: string, tag: 'th' | 'td') => [...markup.matchAll(new RegExp(`<${tag}[^>]*>(.*?)</${tag}>`, 'g'))].map(m => m[1].replace(/<[^>]+>/g, ''))
function rowsOf(markup: string, caption: string) {
  const t = markup.slice(markup.indexOf(caption)); const body = t.slice(t.indexOf('<tbody>'), t.indexOf('</tbody>'))
  return [...body.matchAll(/<tr[^>]*>(.*?)<\/tr>/g)].map(r => [...r[1].matchAll(/<td[^>]*>(.*?)<\/td>/g)].map(c => c[1].replace(/<[^>]+>/g, '')))
}
const num = (s: string) => Number(s.replace(/[^0-9.\-−]/g, '').replace('−', '-'))
// One table's markup, from its caption to the end of the table.
const tableOf = (markup: string, caption: string) => { const t = markup.slice(markup.indexOf(caption)); return t.slice(0, t.indexOf('</table>')) }
const headRows = (table: string) => [...table.slice(table.indexOf('<thead>'), table.indexOf('</thead>')).matchAll(/<tr[^>]*>(.*?)<\/tr>/g)].map(r => cells(r[1], 'th'))

describe('Path to 91% view', () => {
  it('defaults to the latest settled month with flow data and adds up', () => {
    expect(html).toContain('Gap to 91%: 7,783 orders · 7.08 pts')
    expect(html).toContain('Sep 2026 actual · 83.92% golden')
    expect(html).toContain('83.92 + 7.49 = 91.41% of orders, the plan figure. The plan clears the 7.08 pt gap by 0.41 pts.')
    expect(html).toContain('Arrival late 5,610 orders')
  })

  it('shows the target line and the target row', () => {
    expect(html).toContain('Target 91%')
    expect(texts(html)).toContain('91.00')
    expect(html).toMatch(/class="target"/)
  })

  it('labels every figure column with its units', () => {
    for (const caption of ['Golden Flow by month (% of orders)', 'What the plan recovers']) {
      const heads = cells(tableOf(html, caption), 'th').filter(h => !['Month', 'Recovered order group'].includes(h))
      expect(heads.length).toBeGreaterThan(1)
      for (const h of heads) expect(h).toMatch(/\((% of orders|count|count, estimate|% of orders \(estimate\))\)|\(estimate\)$/)
    }
    // Month tables: the unit sits on its own line under every column head.
    for (const [caption, unit, change] of [['Leaks by month (% of orders)', '% of orders', 'pts'], ['Leaks by month (DPMO)', 'DPMO', 'DPMO']]) {
      const [, heads] = headRows(tableOf(html, caption))
      expect(heads[0]).toBe('Leak')
      for (const h of heads.slice(1, -2)) expect(h.endsWith(unit), h).toBe(true)
      expect(heads[heads.length - 2]).toBe(`Trend${unit}, own scale`)
      expect(heads[heads.length - 1]).toBe(`Jul→Oct${change}`)
    }
    expect(html).toContain('5.10% of orders')
  })

  it('has no mixed units: no cell, header or label carries both % and DPMO', () => {
    for (const t of [...texts(html), ...cells(html, 'th'), ...cells(html, 'td')]) {
      expect(t.includes('DPMO') && t.includes('%'), t).toBe(false)
    }
  })

  it('marks the plan as an estimate', () => {
    expect(html).toContain('Target plan · 91.41% golden · estimate')
    expect(html).toContain('Estimate. Assumes each cut lands at random across orders with that leak.')
    expect(html).toContain('Orders (count, estimate)')
  })

  it('treats a legacy month as unknown, never zero', () => {
    expect(html).toMatch(/<option value="2026-07-01" disabled="">Jul 2026 \(flow not in this view\)<\/option>/)
    const jul = renderToStaticMarkup(<PathToTarget periods={PERIODS} initialMonth="2026-07-01" />)
    expect(jul).toContain('Estimate · no flow data for this month')
    expect(jul).toContain('Target plan · —% golden · estimate')
    expect(jul).not.toContain('0 to 0 orders')
    expect(jul).toContain('Gap to 91%: 5,886 orders · 5.87 pts') // the gap needs counts only
  })

  it('month tables show every month in view, picked month marked, rows in journey order', () => {
    const t = tableOf(html, 'Leaks by month (DPMO)')
    const [, heads] = headRows(t)
    expect(heads.slice(1, 4)).toEqual(['Jul 2026DPMO', 'Sep 2026DPMO', 'Oct 2026provisionalDPMO'])
    expect(rowsOf(html, 'Leaks by month (% of orders)').map(r => r[0])).toEqual(
      ['Rescheduled', 'Cancelled', 'Arrival late', 'Painful prick', 'Sample rejected', 'Report late', 'Fatal complaint', 'NPS 0-3'])
    expect(rowsOf(html, 'Leaks by month (DPMO)').map(r => r[0]).at(-1)).toBe('All leaks')
    expect(t).toMatch(/<th scope="col" class="sel-col">Sep 2026/) // Sep is the default picked month
  })

  it('change is last month minus first month, from the displayed values', () => {
    const arrival = rowsOf(html, 'Leaks by month (% of orders)').find(r => r[0] === 'Arrival late')!
    expect(arrival.slice(1, 4)).toEqual(['3.39', '6.35', '7.77']) // counted on its own, not the first-leak share
    expect(arrival[5]).toBe('+4.38 rose')
  })
})

describe('Path view edge cases', () => {
  it('with a single month the tables drop the change column instead of showing X→X 0', () => {
    const one = renderToStaticMarkup(<PathToTarget periods={[SEP]} />)
    expect(one).not.toContain('Sep→Sep')
    expect(one).not.toContain('→')
    expect(one).not.toContain('Change is red')
  })
})

describe('review findings (2026-10-22)', () => {

  it('recovery rows add up to the total at a small denominator', () => {
    const small: Record<string, number> = {}
    for (const [k, v] of Object.entries(SEP_2026_COMBINED)) if (k.startsWith('combo_')) small[k] = Math.round(v / 50)
    const nonGolden = Object.values(small).reduce((s, v) => s + v, 0)
    const m = withUnits(countsFromCombos({ denominator: 2194, golden_count: 2194 - nonGolden, ...small }))
    const rows = rowsOf(renderToStaticMarkup(<PathToTarget periods={[{ period_start: '2026-09-01', provisional: false, metrics: m }]} />), 'What the plan recovers')
    const total = rows[rows.length - 1], body = rows.slice(0, -1)
    expect(total[0]).toBe('Total')
    expect(body.reduce((s, r) => s + num(r[1]), 0)).toBe(num(total[1]))
    expect(Math.round(body.reduce((s, r) => s + num(r[2]), 0) * 100)).toBe(Math.round(num(total[2]) * 100))
  })

  it('DPMO All leaks equals the sum of the rows shown', () => {
    const rows = rowsOf(html, 'Leaks by month (DPMO)')
    const all = rows.find(r => r[0] === 'All leaks')!
    const leaks = rows.filter(r => r[0] !== 'All leaks')
    for (let col = 1; col <= 3; col++) expect(leaks.reduce((s, r) => s + num(r[col]), 0)).toBe(num(all[col]))
  })

  it('does not claim the gap closes when the plan falls short', () => {
    const jul = { ...SEP, metrics: { ...SEP.metrics, golden_count: SEP.metrics.golden_count - 3000, combo_g3: SEP.metrics.combo_g3 + 3000 } }
    const short = renderToStaticMarkup(<PathToTarget periods={[withG3(jul)]} />)
    expect(short).toContain('The plan falls short of 91%')
    expect(short).not.toContain('Two leaks close it')
    expect(short).toContain('Largest recovered groups')
  })
})

describe('month-wise trends (PRD R8, R9)', () => {
  const month = (start: string, extra: Partial<PathPeriod> = {}): PathPeriod => ({
    ...legacy(start, 100000, 83000, [3000, 100, 6000, 7000, 1000, 200, 150, 120]), rules: 'previous', ...extra,
  })

  it('states the window and scope: every month from Jan 2026', () => {
    expect(html).toContain('Jul 2026 to Oct 2026 · 3 months. At-Home, In-Clinic and ServiceHub, Camps excluded.')
    expect(html).toContain('Scope: At-Home, In-Clinic and ServiceHub, Camps excluded.')
  })

  it('rolls to the latest 12 months once there are more, and never shows months before Jan 2026', () => {
    const starts = ['2025-12-01', ...Array.from({ length: 14 }, (_, i) => `${2026 + Math.floor(i / 12)}-${String((i % 12) + 1).padStart(2, '0')}-01`)]
    const out = renderToStaticMarkup(<PathToTarget periods={starts.map(s => month(s))} initialMonth="2027-02-01" />)
    expect(out).toContain('Rolling 12 months · Mar 2026 to Feb 2027.')
    const [, heads] = headRows(tableOf(out, 'Leaks by month (DPMO)'))
    expect(heads.slice(1, -2)).toHaveLength(12)
    expect(heads[1]).toBe('Mar 2026DPMO')
    expect(out).not.toContain('Dec 2025DPMO')
    expect(heads.at(-1)).toBe('Mar→FebDPMO')
  })

  it('groups the month headers and the chart bands by month status', () => {
    const t = tableOf(html, 'Leaks by month (% of orders)')
    const [status] = headRows(t)
    expect(status.slice(1, 4)).toEqual(['Previous rules, backfill pending', 'Current rules', 'No flow data yet'])
    const run = renderToStaticMarkup(<PathToTarget periods={[month('2026-04-01'), month('2026-05-01'), { ...SEP, rules: 'current' }]} />)
    expect(run).toMatch(/<th colSpan="2" scope="colgroup" class="grp prev">Previous rules, backfill pending<\/th>/i)
    expect(html).toMatch(/class="stband prev"/)
    expect(html).toMatch(/class="stband cur"/)
    expect(html).toMatch(/class="stband none"/)
  })

  it('warns when months on both rules sit side by side, and marks the provisional month', () => {
    expect(html).toContain('Compare across the rules change with care. Current rules: Sep to Oct. Previous rules: Jul.')
    expect(html).toContain('Oct 2026 is provisional: reports, complaints and surveys are still arriving.')
    const allCurrent = renderToStaticMarkup(<PathToTarget periods={[{ ...SEP, rules: 'current' }]} />)
    expect(allCurrent).not.toContain('Compare across the rules change')
  })

  it('draws one sparkline per row in both tables, and the trend with every month', () => {
    expect([...html.matchAll(/<polyline class="sp"/g)]).toHaveLength(8 + 9)
    expect(html).toContain('Golden Flow by month, percent of orders: Jul 2026 85.13%, Sep 2026 83.92%, Oct 2026 82.89% provisional. Target 91%. Month picked: Sep 2026.')
    expect(html).toMatch(/class="dot prov"/)
  })
})

describe('review findings (Grok, 2026-10-23)', () => {
  const month = (start: string, extra: Partial<PathPeriod> = {}): PathPeriod => ({
    ...legacy(start, 100000, 83000, [3000, 100, 6000, 7000, 1000, 200, 150, 120]), rules: 'previous', ...extra,
  })

  it('a short rolling window says how many months have data and never shows X→X', () => {
    const out = renderToStaticMarkup(<PathToTarget periods={[month('2026-01-01'), month('2027-01-01')]} />)
    expect(out).toContain('Rolling 12 months · Jan 2027 · 1 month with data.')
    expect(out).not.toContain('Jan→Jan')
  })

  it('an unknown month breaks the trend line instead of being drawn through', () => {
    const gap = month('2026-03-01')
    const out = renderToStaticMarkup(<PathToTarget periods={[month('2026-01-01'), month('2026-02-01'),
      { ...gap, metrics: { ...gap.metrics, golden_count: null } }, month('2026-04-01')]} />)
    expect([...out.matchAll(/<polyline class="line"/g)]).toHaveLength(2)
  })

  it('rules runs follow the calendar; the note and the header split months the same way', () => {
    const out = renderToStaticMarkup(<PathToTarget periods={[month('2026-01-01'), month('2026-03-01'),
      month('2026-04-01', { rules: null }), { ...SEP, period_start: '2026-05-01', rules: 'current' }]} />)
    expect(out).toContain('Compare across the rules change with care. Current rules: May. Previous rules: Jan, Mar to Apr.')
    const [status] = headRows(tableOf(out, 'Leaks by month (DPMO)'))
    expect(status.slice(1)).toEqual(['Previous rules, backfill pending', 'Current rules', '', ''])
  })

  it('one window for the picker, the month table and the trends', () => {
    // 14 stored months: the window is the 12 ending at the last stored one, everywhere on the view.
    const starts = Array.from({ length: 14 }, (_, i) => `${2026 + Math.floor(i / 12)}-${String((i % 12) + 1).padStart(2, '0')}-01`)
    const out = renderToStaticMarkup(<PathToTarget periods={[month('2025-12-01'), ...starts.map(s => month(s))]} initialMonth="2026-01-01" />)
    for (const gone of ['Dec 2025', 'Jan 2026', 'Feb 2026']) expect(out, gone).not.toContain(gone)
    expect(rowsOf(out, 'Golden Flow by month (% of orders)').map(r => r[0])[0]).toBe('Mar 2026')
    expect(out).toContain('<option value="2026-03-01"')
    expect(out).toMatch(/class="sel-col"/) // the picker falls back to a month inside the window
  })
})

describe('PNG per panel (T-26)', () => {
  it('every data panel carries one PNG button, kept out of its own image', () => {
    const panels = html.match(/ data-png-panel="/g) ?? [] // the attribute, not the CSS selector
    const buttons = html.match(/<button[^>]*data-png-skip[^>]*aria-label="Download [^"]+ as a PNG"/g) ?? []
    expect(panels.length).toBe(8) // headline, two flows, two tables, trend chart, two month tables
    expect(buttons.length).toBe(8)
  })
})

function withG3(p: PathPeriod): PathPeriod {
  const m = p.metrics as Record<string, number>
  return { ...p, metrics: withUnits({ ...m, g3_count: m.g3_count + 3000 }) }
}
