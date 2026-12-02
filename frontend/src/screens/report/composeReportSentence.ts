// C4b — R43 template filler. Pure: no fetch, no DOM, no model.
// Locked template: SCREENS-BY-JOB.md:180 / design/prompts/V2-REPORT.txt:49.
// Every figure is a slot; null → em dash, never 0-fill, never invented.

export type ReportSlots = {
  scope_label: string | null
  period_type_label: string | null
  period_number: number | null
  period_start: string | null
  period_end: string | null
  is_provisional: boolean
  vpp_per_1000: number | null
  mpp_per_1000: number | null
  hematoma_per_1000: number | null
  orders_completed: number | null
  nps_surveys: number | null
  nps_response_rate: number | null
  specialist_nps: number | null
  nps_detractors: number | null
  vpp_per_1000_pediatric: number | null
  vpp_per_1000_geriatric: number | null
  test_excluded_specialists: number | null
  test_excluded_hubs: number | null
}

const DASH = '—'
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

function rate(v: number | null): string {
  return v === null || v === undefined || Number.isNaN(v) ? DASH : v.toFixed(1)
}

function int(v: number | null): string {
  return v === null || v === undefined || Number.isNaN(v) ? DASH : Math.round(v).toLocaleString('en-IN')
}

function plain(v: number | null): string {
  return v === null || v === undefined || Number.isNaN(v) ? DASH : String(v)
}

/** ISO calendar date (YYYY-MM-DD) → { day, monthIndex }; calendar-day arithmetic only,
 *  never `new Date()` on the as-of. */
function ymd(iso: string | null): { d: number; m: number } | null {
  if (!iso) return null
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso)
  if (!m) return null
  return { d: Number(m[3]), m: Number(m[2]) - 1 }
}

/** "18–24 Aug" when both ends share a month, "29 Dec–4 Jan" otherwise. */
export function formatDateSpan(start: string | null, end: string | null): string {
  const a = ymd(start)
  const b = ymd(end)
  if (!a || !b) return DASH
  if (a.m === b.m) return `${a.d}–${b.d} ${MONTHS[b.m]}`
  return `${a.d} ${MONTHS[a.m]}–${b.d} ${MONTHS[b.m]}`
}

export function composeReportSentence(slots: ReportSlots): string {
  const scope = slots.scope_label ?? DASH
  const ptype = slots.period_type_label ?? DASH
  const num = plain(slots.period_number)
  const span = formatDateSpan(slots.period_start, slots.period_end)
  const prov = slots.is_provisional ? ', provisional' : ''
  return (
    `${scope}, ${ptype} ${num} (${span}${prov}): ` +
    `VPP/1000 ${rate(slots.vpp_per_1000)}, MPP/1000 ${rate(slots.mpp_per_1000)}, ` +
    `Hematoma/1000 ${rate(slots.hematoma_per_1000)} on ${int(slots.orders_completed)} completed orders; ` +
    `${int(slots.nps_surveys)} surveys (${rate(slots.nps_response_rate)}% response), ` +
    `FieldSpecialist NPS ${plain(slots.specialist_nps)}, ${int(slots.nps_detractors)} detractors. ` +
    `Pediatric VPP ${rate(slots.vpp_per_1000_pediatric)}, geriatric ${rate(slots.vpp_per_1000_geriatric)}. ` +
    `Test entities excluded: ${int(slots.test_excluded_specialists)} FieldSpecialist, ${int(slots.test_excluded_hubs)} hubs.`
  )
}
