/**
 * GoldenFlowTarget — the "Path to target" view of the Golden Flow page (spec 219).
 *
 * Built from the locked design specs/219-golden-flow-target/design/auteur-ui/Golden Flow Target.html
 * (ORG kit 7cbced05, locked by Mohan 2026-10-22). Every number comes from GET /golden-flow monthly
 * periods: combo_* counts (worker, spec 219), pct_orders_gX / dpmo_gX (API), and the math in
 * goldenFlowTarget.ts. A figure is in % of orders or in DPMO, never both (Mohan: "dont mix").
 *
 * The two compact Sankeys are drawn here rather than with GoldenSankey: that chart needs ≥1200px,
 * and the locked design puts two side by side at 680px each, same scale.
 */
import { useEffect, useMemo, useState } from 'react'
import { ArrowDown, ArrowUp } from 'lucide-react'
import { apiFetch } from '../api/client'
import { PanelPng } from '../components/PanelPng'
import { captionOf, pngFilename } from '../lib/export-utils'
import { istDateKey } from '../lib/time'
import {
  DEFAULT_PLAN, DRAIN_ORDER, GF_TARGET_PCT, LEAK_NAME, TREND_FROM, TREND_MONTHS, monthLabel, type Cuts, type LeakKey,
  type MonthStatus, gapToTarget, isRolling, monthIndex, monthStatus, planFlows, readCombos, recoveredByReason, roundToTotal,
  targetSankeyMetrics, trendFetchFrom, trendStart,
} from './goldenFlowTarget'

type Metrics = Record<string, number | null | undefined>
export interface PathPeriod {
  period_start: string
  provisional: boolean
  metrics: Metrics
  rules?: string | null // API: 'current' | 'previous' (spec 219 R8)
}

const int = (v: number | null | undefined) => (v == null ? '—' : Math.round(v).toLocaleString('en-US'))
const dp2 = (v: number | null | undefined) => (v == null ? '—' : v.toFixed(2))
const signed = (v: number, digits: number) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(digits)}`
const T = GF_TARGET_PCT // every target label on this view reads this
// roundToTotal throws when a total is unreachable; the view shows "—" instead of failing.
function attempt<T>(f: () => T): T | null {
  try { return f() } catch { return null }
}
const goldenPctOf = (m: Metrics) =>
  m.denominator && m.golden_count != null ? (m.golden_count / m.denominator) * 100 : null

// ── compact Sankey (design geometry: viewBox 680×410, branches drop below the band) ──────────
const SK = { TOP: 44, R: 12, END: 568, ROW: [0, 1, 0, 1, 0, 2, 0, 1], DROP: [200, 262, 324], X: (i: number) => 64 + 68 * i }

interface SankeyProps {
  total: number
  golden: number
  drains: Record<LeakKey, number>
  split?: { name: string; orders: number; opacity: number }[]
  isPlan: boolean
  title: string
  hover: string | null
  onHover: (k: string | null) => void
}

export function PathSankey({ total, golden, drains, split, isPlan, title, hover, onHover }: SankeyProps) {
  const K = 130 / total
  const pct = (v: number) => ((v / total) * 100).toFixed(2)
  let rem = total
  const before = DRAIN_ORDER.map(k => { const b = rem; rem -= drains[k]; return b })
  let d = `M0 ${SK.TOP} H${SK.END} V${SK.TOP + golden * K}`
  for (let i = DRAIN_ORDER.length - 1; i >= 0; i--) d += ` H${SK.X(i) - SK.R} V${SK.TOP + before[i] * K}`
  d += ' H0 Z'
  const nodeProps = (k: string, label: string) => ({
    className: `node${hover === k ? ' on' : ''}`, tabIndex: 0, 'aria-label': label,
    onMouseEnter: () => onHover(k), onMouseLeave: () => onHover(null), onFocus: () => onHover(k), onBlur: () => onHover(null),
  })
  const gy = SK.TOP + (golden * K) / 2 - 12
  return (
    <svg className={`sk${hover ? ' hovering' : ''}`} viewBox="0 0 680 410" role="img" aria-label={title}>
      <path d={d} className="band" />
      <rect x={0} y={SK.TOP} width={4} height={total * K} className="src" />
      <text x={0} y={SK.TOP - 12} className="nm">{`Orders ${int(total)} · 100% of orders`}</text>
      <g {...nodeProps('golden', `Golden ${int(golden)} orders, ${pct(golden)} percent of orders`)}>
        <rect x={SK.END} y={SK.TOP} width={6} height={golden * K} className="gold" />
        <text x={SK.END + 12} y={gy} className="gl">Golden</text>
        <text x={SK.END + 12} y={gy + 12.6}>{`${int(golden)} orders`}</text>
        <text x={SK.END + 12} y={gy + 25.2}>{`${pct(golden)}% of orders`}</text>
      </g>
      {DRAIN_ORDER.map((k, i) => {
        const v = drains[k]
        const yc = SK.TOP + before[i] * K - (v * K) / 2
        const x = SK.X(i), sx = x - SK.R, dy = SK.DROP[SK.ROW[i]]
        const isReport = k === 'g4'
        let off = x - (v * K) / 2
        return (
          <g key={k} {...nodeProps(k, `${LEAK_NAME[k]} ${int(v)} orders, ${pct(v)} percent of orders`)}>
            <title>{`${LEAK_NAME[k]} ${int(v)} · ${pct(v)}% of orders`}</title>
            <path className="br" strokeWidth={Math.max(v * K, 1.5)}
              d={`M${sx} ${yc} A${SK.R} ${SK.R} 0 0 1 ${x} ${yc + SK.R} L${x} ${dy}`} />
            {isReport && !isPlan && split?.map(p => {
              const w = Math.max(p.orders * K, 1)
              const r = <rect key={p.name} x={off} y={dy - 26} width={w} height={26} className="cap" opacity={p.opacity} />
              off += w
              return r
            })}
            <rect x={x - 6} y={dy} width={12} height={2.4} className="cap" />
            {isReport ? (
              <>
                <text x={300} y={dy + 14} className="nm">Report late</text>
                <text x={300} y={dy + 26.6}>{`${int(v)} orders · ${pct(v)}% of orders`}</text>
                {!isPlan && split
                  ? split.map((p, j) => (
                    <g key={p.name}>
                      <rect x={300} y={dy + 41 + j * 13.5 - 7.5} width={8} height={8} rx={1.5} className="cap" opacity={p.opacity} />
                      <text x={313} y={dy + 41 + j * 13.5}>{`${p.name} · ${int(p.orders)} orders · ${pct(p.orders)}% of orders`}</text>
                    </g>))
                  : isPlan && <text x={300} y={dy + 41}>Split by lab timing not estimated for the plan.</text>}
              </>
            ) : (
              <>
                <text x={x} y={dy + 14} textAnchor="middle" className="nm">{LEAK_NAME[k]}</text>
                <text x={x} y={dy + 26.6} textAnchor="middle">{`${int(v)} orders`}</text>
                <text x={x} y={dy + 39.2} textAnchor="middle">{`${pct(v)}% of orders`}</text>
              </>
            )}
          </g>
        )
      })}
    </svg>
  )
}

// ── month-wise trends: locked design design/auteur-trends/Golden Flow Trends.html (2026-10-23) ──
const STATUS_TEXT: Record<MonthStatus, string> = { cur: 'Current rules', prev: 'Previous rules, backfill pending', none: 'No flow data yet' }
const statusOf = (p: PathPeriod) => monthStatus(p.rules, readCombos(p.metrics) != null)

/** Runs of adjacent months with the same status: the table header groups and the chart bands. */
function statusGroups(months: PathPeriod[]) {
  const g: { s: MonthStatus; i: number; n: number }[] = []
  months.forEach((p, i) => {
    const s = statusOf(p), last = g[g.length - 1]
    if (last && last.s === s) last.n++
    else g.push({ s, i, n: 1 })
  })
  return g
}

/** "Jan to Mar, Sep": runs of consecutive calendar months that pass the test. */
function runText(months: PathPeriod[], keep: (p: PathPeriod) => boolean): string {
  const runs: PathPeriod[][] = []
  months.forEach((p, i) => {
    if (!keep(p)) return
    const prev = months[i - 1]
    if (prev && keep(prev) && monthIndex(p.period_start) - monthIndex(prev.period_start) === 1) runs[runs.length - 1].push(p)
    else runs.push([p])
  })
  const short = (p: PathPeriod) => monthLabel(p.period_start, true)
  return runs.map(r => (r.length === 1 ? short(r[0]) : `${short(r[0])} to ${short(r[r.length - 1])}`)).join(', ')
}

const listText = (xs: string[]) => (xs.length < 2 ? xs.join('') : `${xs.slice(0, -1).join(', ')} and ${xs[xs.length - 1]}`)
const scopeText = (cols: string[]) =>
  cols.length === 1 ? `${cols[0]} only` : `${listText(cols)}${cols.includes('Camps') ? '' : ', Camps excluded'}`

function Change({ v, digits }: { v: number | null; digits: number }) {
  if (v == null) return <span className="na">—</span>
  if (v === 0) return <span className="chg flat"><span>{(0).toFixed(digits)}</span><span className="sr"> no change</span></span>
  const up = v > 0
  const Icon = up ? ArrowUp : ArrowDown
  return (
    <span className={`chg ${up ? 'up' : 'down'}`}>
      <Icon aria-hidden="true" strokeWidth={1.5} /><span>{signed(v, digits)}</span>
      <span className="sr">{up ? ' rose' : ' fell'}</span>
    </span>
  )
}

/** Polyline point lists, one per run of known values: an unknown month breaks the line, never bridged. */
function segments(vals: (number | null)[], pt: (i: number, v: number) => string): string[] {
  const out: string[][] = [[]]
  vals.forEach((v, i) => {
    if (v != null) out[out.length - 1].push(pt(i, v))
    else if (out[out.length - 1].length) out.push([])
  })
  return out.filter(s => s.length).map(s => s.join(' '))
}

/** Row sparkline on its own scale: orange dot on the picked month, hollow dot on the last month. */
function Spark({ vals, selIdx }: { vals: (number | null)[]; selIdx: number }) {
  const known = vals.filter((v): v is number => v != null)
  if (known.length === 0) return <span className="na">—</span>
  const w = 96, h = 24, n = vals.length, lo = Math.min(...known), range = Math.max(...known) - lo || 1
  const px = (i: number) => 3 + (w - 6) * (n === 1 ? 0.5 : i / (n - 1))
  const py = (v: number) => h - 3 - ((v - lo) / range) * (h - 6)
  const lastV = vals[n - 1], selV = selIdx >= 0 ? vals[selIdx] : null // picked month may sit outside the window
  return (
    <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} aria-hidden="true">
      {segments(vals, (i, v) => `${px(i)},${py(v)}`).map((pts, k) => <polyline key={k} className="sp" points={pts} />)}
      {lastV != null && <circle cx={px(n - 1)} cy={py(lastV)} r={2.4} className="sp-last" />}
      {selV != null && <circle cx={px(selIdx)} cy={py(selV)} r={2.4} className="sp-sel" />}
    </svg>
  )
}

interface TrendRow { name: string; values: (number | null)[]; total?: boolean }

function MonthTable({ title, sub, unit, changeUnit, months, rows, digits, selIdx, png }: {
  title: string; sub: string; unit: string; changeUnit: string; months: PathPeriod[]; rows: TrendRow[]; digits: number; selIdx: number
  png: React.ReactNode
}) {
  const first = months[0], last = months[months.length - 1]
  const showChange = months.length > 1 // one month has no change to show
  const fmt = (v: number | null) => (v == null ? '—' : digits === 0 ? int(v) : v.toFixed(digits))
  const selCls = (i: number) => (i === selIdx ? 'sel-col' : undefined)
  return (
    <section className="card" data-png-panel><div className="tscroll" tabIndex={0} aria-label={`${title}, scrolls sideways`}><table className="mt">
      <caption><h3>{title}</h3><p className="sub">{sub}</p></caption>
      <thead>
        <tr className="status">
          <th scope="col"><span className="sr">Month status</span></th>
          {statusGroups(months).map(g => <th key={g.i} colSpan={g.n} scope="colgroup" className={`grp ${g.s}`}>{STATUS_TEXT[g.s]}</th>)}
          <th aria-hidden="true" />{showChange && <th aria-hidden="true" />}
        </tr>
        <tr>
          <th scope="col">Leak</th>
          {months.map((p, i) => (
            <th key={p.period_start} scope="col" className={selCls(i)}>
              {monthLabel(p.period_start)}{p.provisional && <span className="pv">provisional</span>}<span className="u">{unit}</span>
            </th>))}
          <th scope="col" className="spark">Trend<span className="u">{`${unit}, own scale`}</span></th>
          {showChange && <th scope="col">{`${monthLabel(first.period_start, true)}→${monthLabel(last.period_start, true)}`}<span className="u">{changeUnit}</span></th>}
        </tr>
      </thead>
      <tbody>{rows.map(r => {
        const a = r.values[0], b = r.values[r.values.length - 1]
        const change = a != null && b != null ? Number((b - a).toFixed(digits)) : null // from the displayed values
        return (
          <tr key={r.name} className={r.total ? 'total' : undefined}>
            <td>{r.name}</td>
            {r.values.map((v, i) => <td key={i} className={selCls(i)}>{fmt(v)}</td>)}
            <td className="spark"><Spark vals={r.values} selIdx={selIdx} /></td>
            {showChange && <td><Change v={change} digits={digits} /></td>}
          </tr>
        )
      })}
      </tbody>
    </table></div>{png}</section>
  )
}

// ── the view ─────────────────────────────────────────────────────────────────────────────────
const cutText = (c: Cuts) => Object.fromEntries(DRAIN_ORDER.map(k => [k, String(Math.round((c[k] ?? 0) * 100))])) as Record<LeakKey, string>
const validCut = (s: string) => /^\d{1,3}$/.test(s.trim()) && Number(s) <= 100

export function PathToTarget({ periods, initialMonth, scope, onMonth }: {
  periods: PathPeriod[]; initialMonth?: string; scope?: string[]
  /** Tells the page which month is picked, for the page PNG's name and caption. */
  onMonth?: (periodStart: string) => void
}) {
  // One window for the picker, the tables and the trends (R8, R9): every month from Jan 2026; once
  // there are more, the TREND_MONTHS calendar months ending at the last stored month.
  const months = useMemo(() => {
    const fromJan = periods.filter(p => p.period_start >= TREND_FROM).sort((a, b) => a.period_start.localeCompare(b.period_start))
    const last = fromJan[fromJan.length - 1]?.period_start
    return last ? fromJan.filter(p => p.period_start >= trendStart(last)) : []
  }, [periods])
  const withFlows = months.filter(p => readCombos(p.metrics) != null)
  const defaultMonth = [...withFlows].reverse().find(p => !p.provisional) ?? withFlows[withFlows.length - 1] ?? months[months.length - 1]
  const [monthStart, setMonthStart] = useState(initialMonth ?? defaultMonth?.period_start ?? '')
  const [inputs, setInputs] = useState<Record<LeakKey, string>>(() => cutText(DEFAULT_PLAN))
  const [committed, setCommitted] = useState<Cuts>(DEFAULT_PLAN) // last valid cut per leak
  const [hover, setHover] = useState<string | null>(null)
  const sel = months.find(p => p.period_start === monthStart) ?? defaultMonth
  const picked = sel?.period_start
  useEffect(() => { if (picked) onMonth?.(picked) }, [picked, onMonth])
  useEffect(() => () => onMonth?.(''), [onMonth]) // unmounted (loading, another view): no month on the page PNG
  if (!sel) return <section className="card"><p className="sub">No monthly Golden Flow data for this scope yet.</p></section>

  const defaults = cutText(DEFAULT_PLAN)
  const cuts = committed
  const edited = DRAIN_ORDER.some(k => inputs[k] !== defaults[k])
  const m = sel.metrics
  const label = monthLabel(sel.period_start)
  const actual = planFlows(m)
  const target = attempt(() => targetSankeyMetrics(m, cuts))
  const actualPct = goldenPctOf(m)
  const gap = gapToTarget(m)
  const total = m.denominator ?? 0

  // Recovery table: rows rounded so they add up to the displayed totals.
  const recovered = recoveredByReason(m, cuts) ?? []
  const recOrders = target && m.golden_count != null ? (target.golden_count as number) - m.golden_count : 0
  const recOrderRows = (target && attempt(() => roundToTotal(recovered.map(r => r.orders), recOrders))) || []
  // Points come from the integer order rows, so rows and total add up at any denominator.
  const recPtsHundredths = total ? Math.round((recOrders / total) * 10000) : 0
  const recPtRows = (total && target && attempt(() => roundToTotal(recOrderRows.map(o => (o / total) * 10000), recPtsHundredths).map(v => v / 100))) || []
  const recPts = recPtsHundredths / 100
  const singles = recovered.filter(r => r.reason !== 'multiple').slice(0, 2)
  const targetPct = target ? (target.golden_pct as number) : null
  const margin = targetPct != null ? Number((targetPct - GF_TARGET_PCT).toFixed(2)) : null
  const singlesOrders = singles.reduce((sum, r) => sum + recOrderRows[recovered.indexOf(r)], 0)
  const closesGap = margin != null && margin >= 0 && gap != null && singlesOrders >= gap.orders

  const selIdx = months.findIndex(p => p.period_start === sel.period_start)
  // The DPMO divisor comes from the API (DPMO_OPPORTUNITIES, schemas_s9.py), never a copy here.
  const opportunities = m.dpmo_opportunities == null ? '—' : String(m.dpmo_opportunities)
  const round = (v: number | null | undefined, digits: number) => (v == null ? null : Number(v.toFixed(digits)))
  // Rows in journey order (the Sankey node order), each unit in its own table.
  const pctRows: TrendRow[] = DRAIN_ORDER.map(g => ({ name: LEAK_NAME[g], values: months.map(p => round(p.metrics[`pct_orders_${g}`], 2)) }))
  const dpmoRows: TrendRow[] = DRAIN_ORDER.map(g => ({ name: LEAK_NAME[g], values: months.map(p => round(p.metrics[`dpmo_${g}`], 0)) }))
  // All leaks = the formula under the table (API dpmo_all). Each month's leak cells are rounded so
  // they add up to it; if that is impossible they stay independently rounded.
  months.forEach((p, i) => {
    const raw = DRAIN_ORDER.map(g => p.metrics[`dpmo_${g}`])
    if (p.metrics.dpmo_all == null || raw.some(v => v == null)) return
    const fitted = attempt(() => roundToTotal(raw as number[], Math.round(p.metrics.dpmo_all as number)))
    if (fitted) dpmoRows.forEach((r, j) => { r.values[i] = fitted[j] })
  })
  dpmoRows.push({ name: 'All leaks', values: months.map(p => round(p.metrics.dpmo_all, 0)), total: true })

  const firstT = months[0], lastT = months[months.length - 1]
  const span = !firstT ? '' : firstT === lastT ? monthLabel(firstT.period_start) : `${monthLabel(firstT.period_start)} to ${monthLabel(lastT.period_start)}`
  const count = `${months.length} month${months.length > 1 ? 's' : ''}`
  const windowLabel = firstT && isRolling(lastT.period_start)
    ? `Rolling ${TREND_MONTHS} months · ${span}${months.length < TREND_MONTHS ? ` · ${count} with data` : ''}`
    : `${span} · ${count}`
  const windowText = firstT ? `${windowLabel}.${scope ? ` ${scopeText(scope)}.` : ''}` : ''
  // Same split as the status header: anything not on current rules is on the previous rules.
  const curText = runText(months, p => p.rules === 'current'), prevText = runText(months, p => p.rules !== 'current')
  const provisional = months.filter(p => p.provisional)

  // Every data panel downloads as its own PNG (T-26). The caption says what the image shows.
  const scopeLine = scope ? scopeText(scope) : null
  const monthCaption = captionOf('Golden Flow', `Path to ${T}%`, `${label}${sel.provisional ? ' (provisional)' : ''}`, scopeLine)
  const trendCaption = captionOf('Golden Flow', `Path to ${T}%`, windowLabel, `month picked ${label}`, scopeLine)
  const png = (slug: string, name: string, caption = monthCaption) => (
    <PanelPng name={name} caption={caption}
      filename={pngFilename('golden-flow-path', slug, sel.period_start.slice(0, 7), ...(scope ?? []))} />
  )

  const split = ['lab_delay', 'delivery_delay', 'timing_unknown'].every(k => m[`stage_drain_${k}`] != null)
    ? [
      { name: 'Delay in lab', orders: m.stage_drain_lab_delay as number, opacity: 1 },
      { name: 'Within lab allowance', orders: m.stage_drain_delivery_delay as number, opacity: 0.62 },
      { name: 'Timing unknown', orders: m.stage_drain_timing_unknown as number, opacity: 0.32 },
    ]
    : undefined

  return (
    <div className="gft">
      <style>{GFT_CSS}</style>
      <section className="card" aria-label={`Path to ${T}% controls`}>
        <div className="controls">
          <label className="field"><span>Month</span>
            <select className="sel" value={sel.period_start} onChange={e => setMonthStart(e.target.value)}>
              {[...months].reverse().map(p => {
                const legacy = readCombos(p.metrics) == null
                return (
                  <option key={p.period_start} value={p.period_start} disabled={legacy}>
                    {`${monthLabel(p.period_start)}${p.provisional ? ' (provisional)' : ''}${legacy ? ' (flow not in this view)' : ''}`}
                  </option>
                )
              })}
            </select>
          </label>
        </div>
      </section>

      <section className="card" aria-label="Headline" data-png-panel>
        <div className="headline">
          <div className="headline__gap"><span className="label">{`Path to ${T}% · ${label}`}</span>
            <strong>{gap ? `Gap to ${T}%: ${int(gap.orders)} orders · ${gap.pts.toFixed(2)} pts` : `Gap to ${T}%: —`}</strong></div>
          <div className="kv"><span className="label">{`${label} golden`}</span>
            <b className="g">{`${dp2(actualPct)}% of orders`}</b><span>{`${int(m.golden_count)} of ${int(total)} orders`}</span></div>
          <div className="kv"><span className="label">Target plan</span>
            <b>{targetPct == null ? '—' : `${targetPct.toFixed(2)}% of orders`}</b>
            <span>{target ? `Estimate · ${int(target.golden_count)} of ${int(total)} orders` : 'Estimate · no flow data for this month'}</span></div>
          {singles.length > 0 && (
            <div className="kv"><span className="label">{closesGap ? (singles.length === 2 ? 'Two leaks close it' : 'Leak that closes it') : 'Largest recovered groups'}</span>
              <div className="leakpair">{singles.map(r => <span key={r.reason}><i />{LEAK_NAME[r.reason as LeakKey]}</span>)}</div>
              <span>{`Together ${int(singlesOrders)} of the ${int(recOrders)} recovered orders`}</span></div>
          )}
        </div>
        {png('headline', `the path to ${T}% headline`)}
      </section>

      <div className="row">
        <section className="card skcard" data-png-panel>
          <div className="card-head"><h3>{`${label} actual · ${dp2(actualPct)}% golden`}</h3><span className="sub">Orders, counted once at the first leak</span></div>
          {actual
            ? <PathSankey total={total} golden={actual.golden} drains={actual.drains} split={split} isPlan={false}
              title={`${label} actual flow`} hover={hover} onHover={setHover} />
            : <p className="sub">—</p>}
          <div className="legend"><span><i className="lg-band" />Orders still golden</span><span><i className="lg-red" />Leak, sized by orders</span><span><i className="lg-green" />Golden at report sent</span></div>
          <p className="est">Same scale and node order as the plan. Branches under 1.5px are drawn at 1.5px so they stay visible.</p>
          {png('actual-flow', `the ${label} actual flow`)}
        </section>
        <section className="card skcard" data-png-panel>
          <div className="card-head"><h3>{`Target plan · ${targetPct == null ? '—' : targetPct.toFixed(2)}% golden · estimate`}</h3><span className="sub">Orders, counted once at the first leak</span></div>
          {edited && (
            <div className="notice" role="status"><span>Plan edited. The target flow and the recovery table use your cuts.</span>
              <button type="button" className="btn" data-png-skip onClick={() => { setInputs(cutText(DEFAULT_PLAN)); setCommitted(DEFAULT_PLAN) }}>Reset to default plan</button></div>
          )}
          {target
            ? <PathSankey total={total} golden={target.golden_count as number}
              drains={Object.fromEntries(DRAIN_ORDER.map(k => [k, target[`stage_drain_${k}`] as number])) as Record<LeakKey, number>}
              isPlan title="Target plan flow, estimate" hover={hover} onHover={setHover} />
            : <p className="sub">—</p>}
          <div className="plan" aria-label="Plan controls">
            <div className="plan__row head"><span>Leak</span><span>Cut (% of its orders)</span><span className="num">Orders, actual to plan</span></div>
            {DRAIN_ORDER.map(k => {
              const ok = validCut(inputs[k])
              return (
                <div key={k} className="plan__row">
                  <span className="nm">{LEAK_NAME[k]}</span>
                  <span><span className="cut">
                    <input type="number" inputMode="numeric" min={0} max={100} step={1} value={inputs[k]}
                      aria-label={`${LEAK_NAME[k]} cut, percent of its orders`} aria-invalid={!ok}
                      className={ok && inputs[k] !== defaults[k] ? 'edited' : undefined}
                      onChange={e => {
                        const v = e.target.value
                        setInputs(prev => ({ ...prev, [k]: v }))
                        if (validCut(v)) setCommitted(prev => ({ ...prev, [k]: Number(v) / 100 }))
                      }} />
                    <span>%</span></span>
                    {!ok && <span className="plan__err">Enter a whole number from 0 to 100.</span>}
                  </span>
                  <span className="num">{actual && target ? `${int(actual.drains[k])} to ${int(target[`stage_drain_${k}`])} orders` : '—'}</span>
                </div>
              )
            })}
          </div>
          <p className="est">Estimate. Assumes each cut lands at random across orders with that leak.</p>
          {png('target-plan', 'the target plan flow')}
        </section>
      </div>

      <div className="row">
        <section className="card" data-png-panel><table>
          <caption><h3>Golden Flow by month (% of orders)</h3><p className="sub">Orders with report sent, by month.</p></caption>
          <thead><tr><th scope="col">Month</th><th scope="col">Orders (count)</th><th scope="col">Golden orders (count)</th><th scope="col">Golden (% of orders)</th></tr></thead>
          <tbody>
            {months.map(p => (
              <tr key={p.period_start} className={p.period_start === sel.period_start ? 'sel-month' : undefined}>
                <td>{`${monthLabel(p.period_start)}${p.provisional ? ' (provisional)' : ''}`}</td>
                <td>{int(p.metrics.denominator)}</td><td>{int(p.metrics.golden_count)}</td><td>{dp2(goldenPctOf(p.metrics))}</td>
              </tr>))}
            <tr className="target"><td>Target</td><td><span className="na">n/a</span></td><td><span className="na">n/a</span></td><td>{GF_TARGET_PCT.toFixed(2)}</td></tr>
          </tbody></table>{png('golden-by-month', 'Golden Flow by month', trendCaption)}</section>
        <section className="card" data-png-panel><table>
          <caption><h3>What the plan recovers (orders · pts of % of orders, estimate)</h3><p className="sub">{`${label} orders that turn golden under the plan.`}</p></caption>
          <thead><tr><th scope="col">Recovered order group</th><th scope="col">Orders (count, estimate)</th><th scope="col">Pts of % of orders (estimate)</th></tr></thead>
          <tbody>
            {target ? (
              <>
                {recovered.map((r, i) => (
                  <tr key={r.reason}>
                    <td>{r.reason === 'multiple' ? 'Had 2+ leaks, all cut' : `${LEAK_NAME[r.reason]} was the only leak`}</td>
                    <td>{int(recOrderRows[i])}</td><td>{recPtRows[i].toFixed(2)}</td>
                  </tr>))}
                <tr className="total"><td>Total</td><td>{int(recOrders)}</td><td>{recPts.toFixed(2)}</td></tr>
              </>
            ) : <tr><td>—</td><td>—</td><td>—</td></tr>}
          </tbody></table>
          {target && actualPct != null && targetPct != null && margin != null && (
            <p className="est">{`${actualPct.toFixed(2)} + ${recPts.toFixed(2)} ${Number((Number(actualPct.toFixed(2)) + recPts).toFixed(2)) === Number(targetPct.toFixed(2)) ? '=' : '≈'} ${targetPct.toFixed(2)}% of orders, the plan figure. ${margin >= 0
              ? `The plan clears the ${gap?.pts.toFixed(2)} pt gap by ${margin.toFixed(2)} pts.`
              : `The plan falls short of ${T}% by ${Math.abs(margin).toFixed(2)} pts.`}`}</p>
          )}
          {png('plan-recovers', 'what the plan recovers')}
        </section>
      </div>

      {firstT && (
        <>
          <section className="card" aria-labelledby="gft-trends">
            <div className="sechead">
              <div><h2 id="gft-trends">Month-wise trends</h2><p className="sub">{windowText}</p></div>
              <div className="legend" aria-label="Month status legend"><span className="label">Month status</span>
                {(['cur', 'prev', 'none'] as const).map(s => <span key={s}><i className={`st ${s}`} />{STATUS_TEXT[s]}</span>)}
                <span><i className="lg-pick" />Month picked</span></div>
            </div>
          </section>

          <section className="card" aria-labelledby="gft-trend-t" data-png-panel>
            <div className="sechead"><h3 id="gft-trend-t">Golden Flow trend (% of orders)</h3>
              <div className="legend"><span><i className="lg-line" />Golden (% of orders)</span><span><i className="lg-dash" />{`Target ${T}%`}</span><span><i className="lg-prov" />Provisional</span></div></div>
            <TrendChart months={months} selIdx={selIdx} />
            {png('golden-trend', 'the Golden Flow trend', trendCaption)}
          </section>

          <MonthTable title="Leaks by month (% of orders)" unit="% of orders" changeUnit="pts" digits={2} months={months} rows={pctRows} selIdx={selIdx}
            png={png('leaks-pct', 'leaks by month in % of orders', trendCaption)}
            sub={`Rows in journey order. Sparklines use each row's own scale.${months.length > 1 ? ' Change is red when a leak rose, green when it fell.' : ''}`} />
          <MonthTable title="Leaks by month (DPMO)" unit="DPMO" changeUnit="DPMO" digits={0} months={months} rows={dpmoRows} selIdx={selIdx}
            png={png('leaks-dpmo', 'leaks by month in DPMO', trendCaption)}
            sub={`DPMO = defects × 1,000,000 ÷ (orders × ${opportunities}). Rows in journey order, All leaks last.`} />
        </>
      )}

      <section className="card" aria-label="Notes">
        <span className="label">Notes</span>
        <ul className="foot">
          {provisional.length > 0 && <li>{`${listText(provisional.map(p => monthLabel(p.period_start)))} ${provisional.length > 1 ? 'are' : 'is'} provisional: reports, complaints and surveys are still arriving.`}</li>}
          {prevText && <li>{curText
            ? `Compare across the rules change with care. Current rules: ${curText}. Previous rules: ${prevText}.`
            : 'Every month in view still uses the previous rules until its backfill finishes.'}</li>}
          {scope && <li>{`Scope: ${scopeText(scope)}.`}</li>}
          <li>Arrival late applies to At-Home only.</li>
          <li>NPS and Painful prick come from surveys (~9% respond).</li>
          <li>A month computed before this view existed shows no value for the target and recovery.</li>
          <li>The two flows count each non-golden order once, at its first leak. The month tables count each leak on its own, so the leak rows do not sum to the gap between Golden Flow and 100%.</li>
        </ul>
        <details><summary>Definitions, formulas and sources</summary>
          <dl>
            <div><dt>Golden Flow</dt><dd>{`Share of orders (report sent) with zero customer-affecting defects. Target ${T}%.`}</dd></div>
            <div><dt>First leak</dt><dd>A non-golden order counts once, at its first leak in journey order: Rescheduled, Cancelled, Arrival late, Painful prick, Sample rejected, Report late, Fatal complaint, NPS 0-3.</dd></div>
            <div><dt>% of orders</dt><dd>Orders with the leak ÷ orders with report sent in the month × 100.</dd></div>
            <div><dt>pts</dt><dd>Percentage points of % of orders. In the month tables, last month in view minus first month in view.</dd></div>
            <div><dt>DPMO</dt><dd>{`Defects per million opportunities. Defects × 1,000,000 ÷ (orders × ${opportunities}).`}</dd></div>
            <div><dt>Month window</dt><dd>{`Every month from January 2026. Above ${TREND_MONTHS} months, the latest ${TREND_MONTHS} show, as a rolling window.`}</dd></div>
            <div><dt>Previous rules</dt><dd>The month is still computed on the earlier Golden Flow rules until its backfill finishes. Temporary.</dd></div>
            <div><dt>No flow data yet</dt><dd>The month is on current rules but its journey flow has not been computed yet.</dd></div>
            <div><dt>Target plan</dt><dd>Estimate. Cuts each leak by its plan percentage, assuming the cut lands at random across orders with that leak.</dd></div>
            <div><dt>Sources</dt><dd>golden_flow.rollup, monthly, for the selected collection scope. Defect combinations from the nightly Golden Flow worker.</dd></div>
          </dl></details>
      </section>
    </div>
  )
}

/** Golden % by month on a fixed band around the target (design geometry: viewBox 1310×262). */
function TrendChart({ months, selIdx }: { months: PathPeriod[]; selIdx: number }) {
  const vals = months.map(p => goldenPctOf(p.metrics))
  const known = vals.filter((v): v is number => v != null)
  if (known.length === 0) return <p className="sub">—</p>
  const L = 56, R = 1210, TOP = 24, B = 170, n = months.length
  const LO = Math.min(78, Math.floor(Math.min(...known)) - 2), HI = Math.max(92, Math.ceil(Math.max(...known)) + 1)
  const X = (i: number) => (n === 1 ? (L + R) / 2 : L + ((R - L) * i) / (n - 1))
  const Y = (v: number) => B - ((v - LO) / (HI - LO)) * (B - TOP)
  const step = n > 1 ? (R - L) / (n - 1) : 200
  const grid: number[] = []
  for (let v = Math.ceil(LO / 5) * 5; v < HI; v += 5) if (v > LO) grid.push(v)
  const desc = `Golden Flow by month, percent of orders: ${months.map((p, i) => `${monthLabel(p.period_start)} ${vals[i] == null ? 'no value' : `${vals[i]!.toFixed(2)}%`}${p.provisional ? ' provisional' : ''}`).join(', ')}. Target ${T}%.${selIdx >= 0 ? ` Month picked: ${monthLabel(months[selIdx].period_start)}.` : ''}`
  return (
    <svg className="trend" viewBox="0 0 1310 262" role="img" aria-label={desc}>
      {selIdx >= 0 && <rect x={X(selIdx) - step / 2 + 4} y={TOP - 14} width={step - 8} height={B - TOP + 66} rx={3.8} className="pick" />}
      {grid.map(v => (
        <g key={v}>
          <line x1={L - 12} x2={R + 12} y1={Y(v)} y2={Y(v)} className="grid" />
          <text x={L - 18} y={Y(v) + 3.5} textAnchor="end">{`${v}%`}</text>
        </g>))}
      <line x1={L - 12} x2={R + 12} y1={Y(GF_TARGET_PCT)} y2={Y(GF_TARGET_PCT)} className="target" />
      <text x={R + 20} y={Y(GF_TARGET_PCT) + 3.5} className="v">{`Target ${T}%`}</text>
      {segments(vals, (i, v) => `${X(i)},${Y(v)}`).map((pts, k) => <polyline key={k} className="line" points={pts} />)}
      {months.map((p, i) => {
        const v = vals[i], isSel = i === selIdx
        return (
          <g key={p.period_start}>
            {v != null && <>
              <circle cx={X(i)} cy={Y(v)} r={isSel ? 5 : 3.8} className={`dot${p.provisional ? ' prov' : ''}`} />
              <text x={X(i)} y={Y(v) - 11} textAnchor="middle" className={isSel ? 'vs' : 'v'}>{`${v.toFixed(2)}%`}</text>
            </>}
            <text x={X(i)} y={B + 22} textAnchor="middle" className="mo">{monthLabel(p.period_start)}</text>
            <text x={X(i)} y={B + 35} textAnchor="middle">{`${int(p.metrics.denominator)} orders`}</text>
            {p.provisional && <text x={X(i)} y={B + 48} textAnchor="middle">provisional</text>}
          </g>
        )
      })}
      {statusGroups(months).map(g => {
        const x1 = X(g.i) - step / 2 + 10, x2 = X(g.i + g.n - 1) + step / 2 - 10
        return (
          <g key={g.i}>
            <line x1={x1} x2={x2} y1={B + 66} y2={B + 66} className={`stband ${g.s}`} />
            <text x={x1} y={B + 79}>{STATUS_TEXT[g.s]}</text>
          </g>
        )
      })}
    </svg>
  )
}

/** Data wrapper: monthly series for the page-wide scope, from Jan 2026 (at most 17 months back). */
export function GoldenFlowTarget({ collections, onMonth }: { collections: string[]; onMonth?: (periodStart: string) => void }) {
  const [periods, setPeriods] = useState<PathPeriod[] | null>(null)
  const [loadedFor, setLoadedFor] = useState('')
  const [error, setError] = useState<string | null>(null)
  const coll = collections.join(',')
  useEffect(() => {
    const ctrl = new AbortController()
    const since = trendFetchFrom(istDateKey(new Date().toISOString())) // ist-lint-exempt: non-display — India-day query bound.
    setError(null)
    setPeriods(null) // never show the previous scope's numbers under the new scope
    apiFetch<{ periods: PathPeriod[] }>(
      `/voc-complaints/v1/metrics/golden-flow?period_type=month&dimension=overall&since=${since}&collection=${encodeURIComponent(coll)}`,
      ctrl.signal,
    )
      .then(r => { setPeriods(r.periods); setLoadedFor(coll) })
      .catch(e => { if ((e as { name?: string })?.name !== 'AbortError') setError(String((e as Error)?.message ?? e)) })
    return () => ctrl.abort()
  }, [coll])
  if (error) return <div className="gft"><style>{GFT_CSS}</style><section className="card"><p className="sub">{`Couldn't load the monthly series: ${error}`}</p></section></div>
  if (!periods) return <div className="gft"><style>{GFT_CSS}</style><section className="card"><p className="sub">{`Loading the path to ${T}%…`}</p></section></div>
  return (
    <>
      <div className="gft"><style>{GFT_CSS}</style><p className="sub">{`All cities and channels · ${loadedFor.split(',').join(' + ')}`}</p></div>
      <PathToTarget key={loadedFor} periods={periods} scope={loadedFor.split(',')} onMonth={onMonth} />
    </>
  )
}

// Tokens and rules from the locked design, every selector scoped under .gft so nothing leaks into
// the rest of the page (the phone-book .rail lesson in CLAUDE.md).
// .gft .legend resets the whole box: academy-design.css ships a bare .legend (column, top rule).
const GFT_CSS = `
.gft{--gf-card:#FFFFFF;--gf-rule:#E2E3E3;--gf-rule-strong:#C8C9C9;--gf-head:#333333;--gf-body:#616262;--gf-orange:#F7941D;--gf-green:#17A578;--gf-green-ink:#0E7A57;--gf-red:#D64541;--gf-red-ink:#B83A2F;--gf-band:#CCF0E4;--gf-chip-on:#FFF5E7;--gf-notice:#FFF5E7;display:flex;flex-direction:column;gap:24px;font-family:Montserrat,system-ui,sans-serif;font-size:12.6px;line-height:1.272;color:var(--gf-body)}
.gft [data-png-panel]{position:relative}
.gft [data-png-panel]>.card-head,.gft [data-png-panel]>.sechead,.gft [data-png-panel] .headline,.gft [data-png-panel] caption{padding-right:76px}
.gft .card{background:var(--gf-card);border:1px solid var(--gf-rule);border-radius:6px;padding:16px;min-width:0;display:flex;flex-direction:column;gap:12.6px}
.gft .row{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,600px),1fr));gap:24px;align-items:stretch}
.gft h3{margin:0;font-size:16px;font-weight:600;color:var(--gf-head)}
.gft .sub{margin:0;font-size:12.6px;color:var(--gf-body)}
.gft .label{font-size:9.9px;font-weight:600;letter-spacing:.14em;text-transform:uppercase;color:var(--gf-body)}
.gft .btn{display:inline-flex;align-items:center;gap:6px;min-height:28px;padding:0 12.6px;border-radius:3.8px;border:1px solid var(--gf-rule-strong);background:var(--gf-card);color:var(--gf-head);font:600 12.6px Montserrat,system-ui,sans-serif;cursor:pointer}
.gft .btn:hover{border-color:var(--gf-head)}
.gft .btn:focus-visible,.gft .sel:focus-visible,.gft .cut input:focus-visible,.gft .node:focus-visible,.gft summary:focus-visible{outline:2px solid var(--gf-head);outline-offset:2px}
.gft .controls{display:flex;align-items:flex-end;gap:24px;flex-wrap:wrap}
.gft .field{display:flex;flex-direction:column;gap:3.8px}
.gft .field>span{font-size:12.6px;font-weight:600;color:var(--gf-head)}
.gft .sel{min-height:32px;padding:0 9.9px;border-radius:3.8px;border:1px solid var(--gf-rule-strong);background:#fff;color:var(--gf-head);font:600 12.6px Montserrat,system-ui,sans-serif}
.gft .notice{display:flex;gap:9.9px;align-items:center;flex-wrap:wrap;padding:9.9px 12.6px;border-radius:3.8px;background:var(--gf-notice);border-left:2.4px solid var(--gf-orange);color:var(--gf-head)}
.gft .headline{display:flex;flex-wrap:wrap;gap:16px 24px;align-items:flex-end}
.gft .headline>*{flex:1 1 200px;min-width:0}
.gft .headline>.headline__gap{flex:1.6 1 400px;border-left:3.8px solid var(--gf-orange);padding-left:12.6px}
.gft .headline__gap strong{display:block;font-size:33px;font-weight:700;line-height:1.1;color:var(--gf-head)}
.gft .kv{display:flex;flex-direction:column;gap:3.8px;min-width:0}
.gft .kv b{font-size:20.4px;font-weight:700;color:var(--gf-head)}
.gft .kv b.g{color:var(--gf-green-ink)}
.gft .leakpair{display:flex;gap:6px;flex-wrap:wrap}
.gft .leakpair span{display:inline-flex;align-items:center;gap:6px;font-weight:600;color:var(--gf-head)}
.gft .leakpair i{width:9.9px;height:9.9px;border-radius:2.4px;background:var(--gf-red);display:inline-block}
.gft .sk{display:block;width:100%;max-width:680px;height:auto;margin:0 auto;overflow:visible}
.gft .sk text{font-family:Montserrat,sans-serif;fill:var(--gf-body);font-size:9.9px}
.gft .sk .nm{font-weight:600;fill:var(--gf-head)}
.gft .sk .gl{fill:var(--gf-green-ink);font-weight:700}
.gft .sk .band{fill:var(--gf-band)}
.gft .sk .gold{fill:var(--gf-green)}
.gft .sk .src{fill:var(--gf-head)}
.gft .sk .br{fill:none;stroke:var(--gf-red)}
.gft .sk .cap{fill:var(--gf-red)}
.gft .node{outline:none;transition:opacity .14s cubic-bezier(.2,0,.2,1)}
.gft .sk.hovering .node{opacity:.35}
.gft .sk.hovering .node.on{opacity:1}
.gft .skcard .card-head{display:flex;align-items:baseline;justify-content:space-between;gap:12.6px;flex-wrap:wrap}
.gft .legend{display:flex;flex-direction:row;flex-wrap:wrap;gap:6px 16px;margin:0;padding:0;border:0}
.gft .legend span{display:inline-flex;align-items:center;gap:6px}
.gft .legend i{display:inline-block;width:16px;height:9.9px;border-radius:2.4px}
.gft .legend .lg-band{background:var(--gf-band)}.gft .legend .lg-red{background:var(--gf-red)}.gft .legend .lg-green{background:var(--gf-green)}
.gft .legend .lg-line{background:var(--gf-green);height:2.4px}.gft .legend .lg-dash{height:0;border-top:2px dashed var(--gf-head);border-radius:0}
.gft .plan{display:flex;flex-direction:column;border-top:1px solid var(--gf-rule)}
.gft .plan__row{display:grid;grid-template-columns:minmax(140px,1.4fr) minmax(120px,1fr) minmax(170px,1.4fr);gap:12.6px;align-items:center;padding:6.1px 0;border-bottom:1px solid var(--gf-rule)}
.gft .plan__row.head{font-size:9.9px;font-weight:600;letter-spacing:.14em;text-transform:uppercase}
.gft .plan__row .nm{font-weight:600;color:var(--gf-head)}
.gft .cut{display:inline-flex;align-items:center;gap:6px}
.gft .cut input{width:64px;min-height:28px;padding:0 6px;border-radius:3.8px;border:1px solid var(--gf-rule-strong);background:#fff;color:var(--gf-head);font:600 12.6px Montserrat,system-ui,sans-serif;text-align:right}
.gft .cut input[aria-invalid="true"]{border-color:var(--gf-red)}
.gft .cut input.edited{border-color:var(--gf-orange)}
.gft .plan__err{display:block;font-weight:600;color:var(--gf-red-ink)}
.gft .num{text-align:right;white-space:nowrap}
.gft .est{margin:0;color:var(--gf-body)}
.gft table{width:100%;border-collapse:collapse}
.gft caption{text-align:left;caption-side:top;padding:0 0 9.9px}
.gft caption h3{margin-bottom:3.8px}
.gft th,.gft td{padding:6.1px 9.9px;border-bottom:1px solid var(--gf-rule);font-size:12.6px;vertical-align:bottom}
.gft th{font-size:9.9px;font-weight:600;letter-spacing:.1em;text-transform:uppercase;color:var(--gf-body);border-bottom-color:var(--gf-rule-strong);text-align:right}
.gft th:first-child,.gft td:first-child{text-align:left;padding-left:0}
.gft th:last-child,.gft td:last-child{padding-right:0}
.gft td{text-align:right}
.gft td:first-child{color:var(--gf-head);font-weight:600;white-space:nowrap}
.gft tr.total td{font-weight:700;color:var(--gf-head);border-bottom:0;border-top:1px solid var(--gf-rule-strong)}
.gft tr.target td{color:var(--gf-head);font-weight:600}
.gft tr.sel-month td{background:var(--gf-chip-on)}
.gft .chg{display:inline-flex;align-items:center;justify-content:flex-end;gap:3.8px;font-weight:600}
.gft .up{color:var(--gf-red-ink)}.gft .down{color:var(--gf-green-ink)}
.gft .na{font-weight:400}
.gft .sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.gft h2{margin:0;font-size:25.9px;font-weight:700;color:var(--gf-head)}
.gft .sechead{display:flex;align-items:baseline;justify-content:space-between;gap:12.6px 24px;flex-wrap:wrap}
.gft .legend .st{width:24px;height:0;border-radius:0;border-top:1.5px solid var(--gf-rule-strong)}
.gft .legend .st.prev{border-top-style:dotted;border-top-width:2.4px}
.gft .legend .st.none{border-top-style:dashed}
.gft .legend .lg-pick{background:var(--gf-chip-on);border:1px solid var(--gf-orange)}
.gft .legend .lg-prov{width:9.9px;height:9.9px;border-radius:50%;border:2px solid var(--gf-green);background:var(--gf-card)}
.gft .trend{display:block;width:100%;height:auto}
.gft .trend text{font-family:Montserrat,sans-serif;font-size:9.9px;fill:var(--gf-body);font-variant-numeric:tabular-nums}
.gft .trend .v{fill:var(--gf-head);font-weight:600}
.gft .trend .vs{fill:var(--gf-head);font-weight:700;font-size:12.6px}
.gft .trend .mo{fill:var(--gf-head);font-weight:600}
.gft .trend .pick{fill:var(--gf-chip-on)}
.gft .trend .grid{stroke:var(--gf-rule);stroke-width:1}
.gft .trend .target{stroke:var(--gf-head);stroke-width:1.5;stroke-dasharray:6 4}
.gft .trend .line{fill:none;stroke:var(--gf-green);stroke-width:2;stroke-linejoin:round}
.gft .trend .dot{fill:var(--gf-green)}
.gft .trend .dot.prov{fill:var(--gf-card);stroke:var(--gf-green);stroke-width:2}
.gft .trend .stband{stroke:var(--gf-rule-strong);stroke-width:1.5}
.gft .trend .stband.prev{stroke-width:2.4;stroke-dasharray:0.1 4.5;stroke-linecap:round}
.gft .trend .stband.none{stroke-dasharray:6 4}
.gft .tscroll{position:relative;overflow-x:auto;overflow-y:hidden}
.gft .tscroll:focus-visible{outline:2px solid var(--gf-head);outline-offset:2px}
.gft .mt{border-collapse:separate;border-spacing:0;min-width:1240px}
.gft .mt th,.gft .mt td{font-variant-numeric:tabular-nums}
.gft .mt th{letter-spacing:.06em;line-height:1.272}
.gft .mt th .u,.gft .mt th .pv{display:block;font-weight:400;letter-spacing:0;text-transform:none}
.gft .mt th .pv{color:var(--gf-head)}
.gft .mt th:first-child,.gft .mt td:first-child{position:sticky;left:0;z-index:1;background:var(--gf-card);min-width:150px;box-shadow:1px 0 0 var(--gf-rule)}
.gft .mt tr.status th{border-bottom:0;padding-top:0;padding-bottom:3.8px;text-transform:none;letter-spacing:0;font-weight:400;text-align:left}
.gft .mt tr.status th.grp{border-top:1.5px solid var(--gf-rule-strong);padding-top:3.8px}
.gft .mt tr.status th.grp.prev{border-top-style:dotted;border-top-width:2.4px}
.gft .mt tr.status th.grp.none{border-top-style:dashed}
.gft .mt tr.status th:first-child{box-shadow:none}
.gft .mt .sel-col{background:var(--gf-chip-on)}
.gft .mt th.sel-col{color:var(--gf-head)}
.gft .mt td.spark,.gft .mt th.spark{text-align:center;width:112px}
.gft .mt td.spark svg{display:block;margin:0 auto}
.gft .sp{fill:none;stroke:var(--gf-body);stroke-width:1.5;stroke-linejoin:round}
.gft .sp-sel{fill:var(--gf-orange)}
.gft .sp-last{fill:var(--gf-card);stroke:var(--gf-body);stroke-width:1.5}
.gft .chg svg{width:12.6px;height:12.6px}
.gft .flat{color:var(--gf-body)}
.gft .foot{display:flex;flex-direction:column;gap:6.1px;margin:0;padding:0;list-style:none}
.gft .foot li{display:flex;gap:6px}
.gft .foot li::before{content:"";flex:0 0 auto;width:3.8px;height:3.8px;border-radius:50%;background:var(--gf-body);margin-top:6px}
.gft details{border-top:1px solid var(--gf-rule);padding-top:9.9px}
.gft summary{font-size:9.9px;font-weight:600;letter-spacing:.14em;text-transform:uppercase;cursor:pointer}
.gft dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:9.9px 24px;margin:12.6px 0 0}
.gft dt{font-weight:600;color:var(--gf-head)}
.gft dd{margin:0}
`
