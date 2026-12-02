// V2-REPORT pure helpers — labels, formatting, window math. No fetch, no DOM.
import type { MetricCell, PeriodRow, ReportDimension, ReportPeriodType } from '../../api/report'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'

export const DASH = '—'

// Display names — METRIC-REGISTRY.md §Locked definitions (compact forms per the
// design's header set). Order is NEVER taken from this map: it comes from the
// series payload's `metric_order` (server R19_ORDER / registry).
export const METRIC_LABELS: Record<string, string> = {
  'vpp-per-1000': 'VPP / 1000',
  'vpp-absolute': 'VPP abs',
  'mpp-per-1000': 'MPP / 1000',
  'mpp-absolute': 'MPP abs',
  'hematoma-per-1000': 'Hematoma / 1000',
  'hematoma-absolute': 'Hematoma abs',
  'orders-completed': 'Orders',
  'specialist-nps': 'FieldSpecialist NPS',
  'nps-detractors': 'NPS detractors',
  'nps-surveys': 'Surveys (resp %)',
  'nps-response-rate': 'Response %',
  'painful-prick-events': 'Painful pricks',
  'vpp-per-1000-paediatric': 'Pediatric VPP / 1000',
  'vpp-per-1000-geriatric': 'Geriatric VPP / 1000',
  'trainer-incentive-vpp-per-1000': 'VPP (verified complaints) / 1000',
}

/** Response % is folded beside Surveys in the UI (C5a); the CSV keeps both columns. */
export const FOLDED_INTO_SURVEYS = 'nps-response-rate'

export const RATE_IDS = new Set([
  'vpp-per-1000',
  'mpp-per-1000',
  'hematoma-per-1000',
  'nps-response-rate',
  'vpp-per-1000-paediatric',
  'vpp-per-1000-geriatric',
  'trainer-incentive-vpp-per-1000',
])

export const PERIOD_TYPES: { value: ReportPeriodType; label: string }[] = [
  { value: 'iso_week', label: 'ISO week' },
  { value: 'calendar_month', label: 'Calendar month' },
  { value: 'incentive', label: 'Incentive period' },
]

export const DIMENSIONS: { value: ReportDimension; label: string; allLabel: string }[] = [
  { value: 'city', label: 'City', allLabel: 'All cities' },
  { value: 'channel', label: 'Channel', allLabel: 'All channels' },
  { value: 'tenure_cohort', label: 'Tenure cohort', allLabel: 'All tenure buckets' },
  { value: 'age_segment', label: 'Age segment', allLabel: 'All segments' },
  { value: 'city_tenure', label: 'City × tenure', allLabel: 'All pairs' },
]

export function periodTypeLabel(t: ReportPeriodType): string {
  if (t === 'incentive') return 'Incentive period (21st to 20th)'
  return t === 'iso_week' ? 'ISO week' : 'Calendar month'
}

export function dimensionLabel(d: ReportDimension): string {
  return DIMENSIONS.find((x) => x.value === d)?.label ?? 'Total'
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

function parts(iso: string): { y: number; m: number; d: number } {
  return { y: Number(iso.slice(0, 4)), m: Number(iso.slice(5, 7)) - 1, d: Number(iso.slice(8, 10)) }
}

/** Short first-column label, the design's shape: "W34" · "Aug 2026" · "21 Jul to 20 Aug". */
export function shortPeriodLabel(p: PeriodRow, t: ReportPeriodType): string {
  if (t === 'iso_week') return p.period_key.replace(/^\d{4}-/, '')
  if (t === 'calendar_month') {
    const s = parts(p.period_start)
    return `${MONTHS[s.m]} ${s.y}`
  }
  const s = parts(p.period_start)
  const e = parts(p.period_end)
  return `${s.d} ${MONTHS[s.m]} to ${e.d} ${MONTHS[e.m]}`
}

export function fmtRate(v: number | null): string {
  return v === null || v === undefined ? DASH : v.toFixed(1)
}

export function fmtInt(v: number | null): string {
  return v === null || v === undefined ? DASH : Math.round(v).toLocaleString('en-IN')
}

export type CellText = { text: string; kind: 'value' | 'dash' | 'too-low' | 'not-wired' }

export function cellText(c: MetricCell): CellText {
  if (c.wire_state !== 'live') return { text: NEEDS_LIVE_WIRE, kind: 'not-wired' }
  if (c.value === null) return c.n_too_low ? { text: 'n too low', kind: 'too-low' } : { text: DASH, kind: 'dash' }
  if (c.metric_id === 'specialist-nps') return { text: c.value.toFixed(2), kind: 'value' }
  return { text: RATE_IDS.has(c.metric_id) ? fmtRate(c.value) : fmtInt(c.value), kind: 'value' }
}

/** Trend window (METRIC-REGISTRY §Family G, R15): 8 weeks or 6 months, latest on the right. */
export function trendWindow(periods: PeriodRow[], t: ReportPeriodType): PeriodRow[] {
  const n = t === 'calendar_month' ? 6 : 8
  return periods.slice(0, n).slice().reverse()
}

export function formatAsOfIst(iso: string | null | undefined): string {
  if (!iso) return `${DASH} (${NEEDS_LIVE_WIRE}: build run)`
  return new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' })
    .format(new Date(iso))
    .replace(',', '') + ' IST'
}

/** Snap a picked day to the enclosing bucket boundary (RF-18: no custom range). */
export function snapSince(iso: string, t: ReportPeriodType): string {
  const d = new Date(`${iso}T00:00:00Z`)
  if (t === 'iso_week') {
    const wd = (d.getUTCDay() + 6) % 7
    d.setUTCDate(d.getUTCDate() - wd)
  } else if (t === 'calendar_month') {
    d.setUTCDate(1)
  } else {
    d.setUTCDate(d.getUTCDate() - 20)
    d.setUTCDate(21)
  }
  return d.toISOString().slice(0, 10) // ist-lint-exempt: non-display — serialize date-only bucket boundaries for API filters.
}

export function snapUntil(iso: string, t: ReportPeriodType): string {
  const d = new Date(`${iso}T00:00:00Z`)
  if (t === 'iso_week') {
    const wd = (d.getUTCDay() + 6) % 7
    d.setUTCDate(d.getUTCDate() + (6 - wd))
  } else if (t === 'calendar_month') {
    d.setUTCMonth(d.getUTCMonth() + 1, 0)
  } else {
    d.setUTCDate(d.getUTCDate() - 20)
    d.setUTCMonth(d.getUTCMonth() + 1, 20)
  }
  return d.toISOString().slice(0, 10) // ist-lint-exempt: non-display — serialize date-only bucket boundaries for API filters.
}
