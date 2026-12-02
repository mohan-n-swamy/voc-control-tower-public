// Spec 219 — path to the golden target. Target-plan flows from the worker's combo_* counts
// (combo_g3+g4 = orders that fired exactly G3 and G4). One place computes every removal, cut,
// recovery and target Sankey, so the panel, the tables and the Sankey cannot disagree.

export const GF_TARGET_PCT = 91

export type LeakKey = 'g1' | 'g2' | 'g3' | 'g4' | 'g5' | 'g6' | 'g7' | 'g8'
export const LEAK_KEYS: LeakKey[] = ['g1', 'g2', 'g3', 'g4', 'g5', 'g6', 'g7', 'g8']
// Journey order the worker drains in (golden_flow_sync._DEFECT_PRIORITY): an order counts once,
// at its first leak in this order.
export const DRAIN_ORDER: LeakKey[] = ['g1', 'g2', 'g3', 'g8', 'g5', 'g4', 'g6', 'g7']

// Display names, in the page's words, and month labels ("Sep 2026" / "Sep").
export const LEAK_NAME: Record<LeakKey, string> = {
  g1: 'Rescheduled', g2: 'Cancelled', g3: 'Arrival late', g8: 'Painful prick',
  g5: 'Sample rejected', g4: 'Report late', g6: 'Fatal complaint', g7: 'NPS 0-3',
}
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
export const monthLabel = (start: string, short = false) => {
  const [y, m] = start.split('-')
  return short ? MONTHS[Number(m) - 1] : `${MONTHS[Number(m) - 1]} ${y}`
}

// Month-wise trends (PRD R8, R9): every month from Jan 2026; above 12 months, the latest 12 (rolling).
export const TREND_FROM = '2026-01-01'
export const TREND_MONTHS = 12
export const monthIndex = (start: string) => { const [y, m] = start.split('-').map(Number); return y * 12 + m - 1 }
const monthFromIndex = (i: number) => `${Math.floor(i / 12)}-${String((i % 12) + 1).padStart(2, '0')}-01`
/** First month of the trend window ending in `last` (YYYY-MM-DD): max(TREND_FROM, 11 months back). */
export function trendStart(last: string): string {
  const s = monthFromIndex(monthIndex(last) - (TREND_MONTHS - 1))
  return s > TREND_FROM ? s : TREND_FROM
}
/** Fetch bound for `today` (YYYY-MM-DD): max(TREND_FROM, 16 months before today's month). At most
 *  17 months (≤ 527 days) stays inside GET /golden-flow's 550-day span cap (_MAX_SPAN_DAYS), and the
 *  12-month window still fits while the newest stored month lags today by up to 4 months. */
export function trendFetchFrom(today: string): string {
  const s = monthFromIndex(monthIndex(today) - 16)
  return s > TREND_FROM ? s : TREND_FROM
}
/** True once months since TREND_FROM exceed the window, so the window rolls. */
export const isRolling = (last: string) => monthIndex(last) - monthIndex(TREND_FROM) >= TREND_MONTHS
// Month status from the API's `rules` field: current rules with flow data, current rules without it, or not yet backfilled.
export type MonthStatus = 'cur' | 'none' | 'prev'
export const monthStatus = (rules: string | null | undefined, hasFlow: boolean): MonthStatus =>
  rules === 'current' ? (hasFlow ? 'cur' : 'none') : 'prev'

// Share of each leak removed, 0..1. The default plan clears the target on September 2026 (combined scope).
export type Cuts = Partial<Record<LeakKey, number>>
export const DEFAULT_PLAN: Cuts = { g3: 0.6, g4: 0.6, g1: 0.3 }

type Metrics = Record<string, number | null | undefined>
export interface Combo { leaks: LeakKey[]; orders: number }

const COMBO_PREFIX = 'combo_'

// null = this period has no combination data (stored before spec 219): the overlap is unknown,
// so every removal or cut is unknown too. Never read that as zero.
export function readCombos(m: Metrics): Combo[] | null {
  const denom = m.denominator, golden = m.golden_count
  if (!denom || golden == null) return null // a zero-order month has no flow to show
  const combos: Combo[] = []
  for (const [k, v] of Object.entries(m)) {
    if (!k.startsWith(COMBO_PREFIX) || v == null) continue
    combos.push({ leaks: k.slice(COMBO_PREFIX.length).split('+') as LeakKey[], orders: v })
  }
  const nonGolden = combos.reduce((s, c) => s + c.orders, 0)
  return nonGolden === denom - golden ? combos : null
}

export interface PlanResult {
  denominator: number
  golden: number // expected golden orders (fractional under partial cuts)
  goldenPct: number // % of orders
  drains: Record<LeakKey, number> // expected orders whose FIRST remaining leak is k
}

// Each cut lands at random across the orders with that leak, independently per leak: an order
// with leaks {a, b} turns golden with probability cut_a x cut_b. An estimate, not a forecast.
export function planFlows(m: Metrics, cuts: Cuts = {}): PlanResult | null {
  const combos = readCombos(m)
  if (!combos) return null
  const denominator = m.denominator as number
  const drains = Object.fromEntries(LEAK_KEYS.map(k => [k, 0])) as Record<LeakKey, number>
  let golden = m.golden_count as number
  for (const c of combos) {
    let removedSoFar = 1
    for (const k of DRAIN_ORDER) {
      if (!c.leaks.includes(k)) continue
      const cut = cuts[k] ?? 0
      drains[k] += c.orders * removedSoFar * (1 - cut)
      removedSoFar *= cut
    }
    golden += c.orders * removedSoFar
  }
  return { denominator, golden, goldenPct: (golden / denominator) * 100, drains }
}

export function goldenPctIfRemoved(m: Metrics, leaks: LeakKey[]): number | null {
  return planFlows(m, Object.fromEntries(leaks.map(k => [k, 1])))?.goldenPct ?? null
}

// Orders whose ONLY leak is k: what removing k alone recovers.
export function soleCause(m: Metrics): Record<LeakKey, number> | null {
  const combos = readCombos(m)
  if (!combos) return null
  const out = Object.fromEntries(LEAK_KEYS.map(k => [k, 0])) as Record<LeakKey, number>
  for (const c of combos) if (c.leaks.length === 1) out[c.leaks[0]] += c.orders
  return out
}

function subsets(keys: LeakKey[], size: number): LeakKey[][] {
  if (size === 0) return [[]]
  return keys.flatMap((k, i) => subsets(keys.slice(i + 1), size - 1).map(rest => [k, ...rest]))
}

export function bestRemoval(m: Metrics, size: number): { leaks: LeakKey[]; goldenPct: number } | null {
  if (!readCombos(m)) return null
  let best: { leaks: LeakKey[]; goldenPct: number } | null = null
  for (const leaks of subsets(LEAK_KEYS, size)) {
    const goldenPct = goldenPctIfRemoved(m, leaks) as number
    if (!best || goldenPct > best.goldenPct) best = { leaks, goldenPct }
  }
  return best
}

// Orders the plan recovers, by reason: the single leak that was fixed, or 'multiple'.
export function recoveredByReason(m: Metrics, cuts: Cuts): { reason: LeakKey | 'multiple'; orders: number }[] | null {
  const combos = readCombos(m)
  if (!combos) return null
  const by = new Map<LeakKey | 'multiple', number>()
  for (const c of combos) {
    const p = c.leaks.reduce((acc, k) => acc * (cuts[k] ?? 0), 1)
    if (p === 0) continue
    const reason = c.leaks.length === 1 ? c.leaks[0] : 'multiple'
    by.set(reason, (by.get(reason) ?? 0) + c.orders * p)
  }
  return [...by].map(([reason, orders]) => ({ reason, orders })).sort((a, b) => b.orders - a.orders)
}

export function gapToTarget(m: Metrics): { orders: number; pts: number } | null {
  const denom = m.denominator, golden = m.golden_count
  if (!denom || golden == null) return null
  const orders = Math.max(0, Math.ceil((GF_TARGET_PCT / 100) * denom) - golden)
  return { orders, pts: Math.max(0, GF_TARGET_PCT - (golden / denom) * 100) }
}

// Integers that keep their total (largest remainder), so a Sankey's widths still sum to orders.
export function roundToTotal(values: number[], total: number): number[] {
  const floors = values.map(Math.floor)
  let left = total - floors.reduce((s, v) => s + v, 0)
  // Reachable totals are Σfloor … Σfloor + n. Outside that, rounding cannot add up: fail loudly.
  if (left < 0 || left > values.length) throw new RangeError(`roundToTotal: total ${total} unreachable from ${values.length} values`)
  const order = values.map((v, i) => [v - Math.floor(v), i] as const).sort((a, b) => b[0] - a[0])
  for (const [, i] of order) {
    if (left <= 0) break
    floors[i] += 1
    left -= 1
  }
  return floors
}

// Metrics in the shape GoldenSankey reads (stage_drain_*, golden_count, golden_pct), for the plan.
// The report-late split (lab / delivery / unknown) keeps the actual period's proportions.
export function targetSankeyMetrics(m: Metrics, cuts: Cuts): Metrics | null {
  const plan = planFlows(m, cuts)
  if (!plan) return null
  const ints = roundToTotal([...DRAIN_ORDER.map(k => plan.drains[k]), plan.golden], plan.denominator)
  const out: Metrics = { denominator: plan.denominator }
  DRAIN_ORDER.forEach((k, i) => { out[`stage_drain_${k}`] = ints[i] })
  out.golden_count = ints[ints.length - 1]
  out.golden_pct = Math.round((out.golden_count / plan.denominator) * 10000) / 100
  const split = ['stage_drain_lab_delay', 'stage_drain_delivery_delay', 'stage_drain_timing_unknown']
  const actual = split.map(k => m[k])
  const actualReport = actual.reduce<number>((s, v) => s + (v ?? 0), 0)
  if (actual.every(v => v != null) && actualReport > 0) {
    const scaled = roundToTotal(actual.map(v => ((v as number) / actualReport) * (out.stage_drain_g4 as number)), out.stage_drain_g4 as number)
    split.forEach((k, i) => { out[k] = scaled[i] })
  }
  return out
}

// One formatter per unit. A figure is in % of orders or in DPMO, never both.
export const fmtPctOrders = (v: number | null | undefined, dp = 2): string =>
  v == null ? '—' : `${v.toFixed(dp)}% of orders`
export const fmtDpmo = (v: number | null | undefined): string =>
  v == null ? '—' : `${Math.round(v).toLocaleString('en-IN')} DPMO`
