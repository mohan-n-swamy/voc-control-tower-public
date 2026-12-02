/**
 * fleetHelpers.ts — pure functions for V2-FLEET (C3 sentence composer, C8 channel guard,
 * period + label helpers). No fetch, no DOM, no numeric literals on the production path:
 * every figure is a slot filled from the API; the only literals are template words.
 */
import type { AgeSegment, CoverageLineCode, FleetChannel, SplitState } from '../../api/fleet'

export const DASH = '—'

/** lld.md §4 verbatim. */
export interface FleetSentenceSlots {
  period_label: string
  scope_label: string
  drew_n: number | null
  at_home_n: number | null
  occ_n: number | null
  not_yet_split_n: number | null
  rostered_idle_n: number | null
  joiners_n: number | null
  joiners_at_home_n: number | null
  joiners_occ_n: number | null
  joiners_e_clinic_n: number | null
  certified_before_first_draw_n: number | null
  certified_before_first_draw_of: number | null
  refresher_certified_pct: number | null
  test_excluded_specialists: number | null
  test_excluded_hubs: number | null
}

export function fmtN(v: number | null | undefined): string {
  return v === null || v === undefined ? DASH : String(v)
}

export function fmtPct(v: number | null | undefined): string {
  return v === null || v === undefined ? DASH : `${v}%`
}

/**
 * R43 — the locked template (SCREENS-BY-JOB.md:191 / prompt §FIRST SENTENCE). A null slot
 * renders an em dash; a null refresher percentage renders "— not wired" in place of "N%".
 * Nothing is computed, rounded or defaulted here.
 */
export function composeFleetSentence(s: FleetSentenceSlots): string {
  const period = s.period_label
  const scope = s.scope_label
  const refresher = s.refresher_certified_pct === null ? `${DASH} not wired` : `${s.refresher_certified_pct}%`
  return (
    `${period}, ${scope}: ${fmtN(s.drew_n)} FieldSpecialist drew at least one completed order ${DASH} ` +
    `${fmtN(s.at_home_n)} At-Home, ${fmtN(s.occ_n)} ServiceHub, ${fmtN(s.not_yet_split_n)} in channels not yet split. ` +
    `${fmtN(s.rostered_idle_n)} more are on the roster with no draws this period. ` +
    `${fmtN(s.joiners_n)} joined this week (${fmtN(s.joiners_at_home_n)} · ${fmtN(s.joiners_occ_n)} · ${fmtN(s.joiners_e_clinic_n)}); ` +
    `${fmtN(s.certified_before_first_draw_n)} of ${fmtN(s.certified_before_first_draw_of)} certified before first draw. ` +
    `Post-induction refresher: ${refresher} of those who drew hold an active certification. ` +
    `Test entities excluded: ${fmtN(s.test_excluded_specialists)} FieldSpecialist, ${fmtN(s.test_excluded_hubs)} hubs.`
  )
}

/** Which slots are not wired — composed from the data itself, never a fixed caption. */
export function slotStatus(s: FleetSentenceSlots): string {
  const missing: string[] = []
  if (s.drew_n === null) missing.push('drew-in-window')
  if (s.at_home_n === null || s.occ_n === null) missing.push('the channel split')
  if (s.rostered_idle_n === null) missing.push('rostered-idle')
  if (s.joiners_n === null) missing.push('the joiner count and its split')
  if (s.certified_before_first_draw_n === null) missing.push('certified-before-first-draw')
  if (s.refresher_certified_pct === null) missing.push('the refresher figure')
  if (s.test_excluded_specialists === null || s.test_excluded_hubs === null) missing.push('the test-exclusion counts')
  if (missing.length === 0) return 'Slot status: every figure in this sentence is a live registry slot at the selected period and scope.'
  return `Slot status: ${missing.join(', ')} ${missing.length === 1 ? 'is' : 'are'} not wired and ${missing.length === 1 ? 'reads' : 'read'} as an em dash. Narrative sits outside this verdict and never restates a figure.`
}

/**
 * C8 — GAP-5 / MEA-7 locked render for a channel cell. Three forbidden outcomes are named so
 * the test can pin them: never "0", never "—", never "" for a not-yet-split channel.
 */
export function formatChannelCell(row: { channel: string; split_state: SplitState; active_n: number | null }): string {
  if (row.split_state === 'channel_not_yet_split') return 'channel not yet split'
  if (row.active_n === null) return DASH
  return String(row.active_n)
}

export const CHANNEL_LABEL: Record<FleetChannel, string> = {
  at_home: 'At-Home',
  occ: 'ServiceHub',
  e_clinic: 'e-Clinic',
  not_yet_split: 'Not yet split',
}

export const COVERAGE_LINE_LABEL: Record<CoverageLineCode, string> = {
  post_induction_refresher: 'Post-induction refresher (monthly, % with active certification)',
  paediatric: 'Pediatric',
  difficult_vein: 'Difficult vein',
  geriatric: 'Geriatric',
  refresher: 'Refresher',
}

export const AGE_SEGMENT_LABEL: Record<AgeSegment, string> = {
  paediatric: 'Pediatric',
  adult: 'Adult',
  geriatric: 'Geriatric',
  not_recorded: 'Segment not recorded',
}

export type PeriodGrain = 'week' | 'month'

/** ISO week key for a date: 2026-08-19 -> '2026-W34'. */
export function isoWeekKey(d: Date): string {
  const t = new Date(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()))
  const day = t.getUTCDay() || 7
  t.setUTCDate(t.getUTCDate() + 4 - day)
  const yearStart = Date.UTC(t.getUTCFullYear(), 0, 1)
  const week = Math.ceil(((t.getTime() - yearStart) / 86400000 + 1) / 7)
  return `${t.getUTCFullYear()}-W${String(week).padStart(2, '0')}`
}

export function monthKey(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

/** The period the screen should OPEN on: the last COMPLETE one, not the current one.
 *
 * Opening on the running period means opening on day 1 of it, when nothing has
 * been collected yet — QA on 2026-08-31 (a Monday, ISO week 36) found Fleet
 * showing "Week 36, national: 0 FieldSpecialist drew at least one completed order" and
 * every block at zero, while week 35 held 810 active FieldSpecialist. A screen whose
 * default state reads as an outage is a broken screen, even when the number is
 * arithmetically true.
 *
 * The user can still step forward to the running period; it just isn't the
 * first thing they see.
 */
export function currentPeriod(grain: PeriodGrain, now: Date = new Date()): string {
  return stepPeriod(grain === 'week' ? isoWeekKey(now) : monthKey(now), -1)
}

/** The period containing `now` — the running, incomplete one. */
export function runningPeriod(grain: PeriodGrain, now: Date = new Date()): string {
  return grain === 'week' ? isoWeekKey(now) : monthKey(now)
}

export function grainOf(period: string): PeriodGrain {
  return /-W\d{2}$/.test(period) ? 'week' : 'month'
}

/** Step an ISO-week or month key by n periods (negative = earlier). */
export function stepPeriod(period: string, n: number): string {
  const week = /^(\d{4})-W(\d{2})$/.exec(period)
  if (week) {
    // Monday of that ISO week, then +7n days
    const year = Number(week[1])
    const w = Number(week[2])
    const jan4 = new Date(Date.UTC(year, 0, 4))
    const jan4Day = jan4.getUTCDay() || 7
    const monday = new Date(jan4.getTime() - (jan4Day - 1) * 86400000 + (w - 1) * 7 * 86400000 + n * 7 * 86400000)
    return isoWeekKey(new Date(monday.getUTCFullYear(), monday.getUTCMonth(), monday.getUTCDate()))
  }
  const m = /^(\d{4})-(\d{2})$/.exec(period)
  if (!m) return period
  const idx = Number(m[1]) * 12 + (Number(m[2]) - 1) + n
  const y = Math.floor(idx / 12)
  const mo = (idx % 12) + 1
  return `${y}-${String(mo).padStart(2, '0')}`
}

export function readPeriodHash(fallback: string): string {
  const match = location.hash.match(/[?&]period=(\d{4}-(?:W\d{2}|\d{2}))\b/)
  return match ? match[1] : fallback
}

export function writePeriodHash(period: string): void {
  const cleaned = location.hash.replace(/^#/, '')
  const [head, query = ''] = cleaned.split('?')
  const params = new URLSearchParams(query)
  params.set('period', period)
  location.hash = `#${head || 'fleet'}?${params.toString()}`
}

/** "2026-08-17" .. "2026-08-23" -> "17 to 23 Aug" (same month) or "31 Aug to 6 Sep". */
export function windowLabel(start: string, end: string): string {
  const s = new Date(`${start}T00:00:00`)
  const e = new Date(`${end}T00:00:00`)
  const mon = (d: Date) => MONTH_ABBR[d.getMonth()]
  if (s.getMonth() === e.getMonth()) return `${s.getDate()} to ${e.getDate()} ${mon(e)}`
  return `${s.getDate()} ${mon(s)} to ${e.getDate()} ${mon(e)}`
}

/** Fixed three-letter months: Node's en-GB locale renders September as "Sept". */
const MONTH_ABBR = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** "→ N rows" / "→ n of n rows" — the R3 affordance label; null stays an em dash. */
export function rowsLabel(n: number | null | undefined): string {
  return `→ ${fmtN(n)} rows`
}

export function fmtDate(iso: string | null): string {
  if (!iso) return DASH
  const d = new Date(`${iso.slice(0, 10)}T00:00:00`)
  if (Number.isNaN(d.getTime())) return DASH
  return `${d.getDate()} ${MONTH_ABBR[d.getMonth()]} ${d.getFullYear()}`
}

export function fmtAsOfIST(iso: string | null): string {
  if (!iso) return `Data as of ${DASH}`
  return `Data as of ${new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' }).format(new Date(iso))} IST`
}
