// V2-REPORT API client — mirrors src/services/specialist_360_api/routes/report.py
// (spec 217 pack/V2-REPORT lld §2), snake_case verbatim.
import { apiFetch } from './client'

export const REPORT_BASE = '/specialist-360/v1/report'

export type ReportPeriodType = 'iso_week' | 'calendar_month' | 'incentive'
export type ReportDimension = 'total' | 'city' | 'channel' | 'tenure_cohort' | 'age_segment' | 'city_tenure'
export type ReportScope = 'national' | 'city' | 'hubs'
export type WireState = 'live' | 'needs_live_wire'

export interface MetricCell {
  metric_id: string
  value: number | null
  numerator: number | null
  denominator: number | null
  n_too_low: boolean
  wire_state: WireState
}

export interface DimRow {
  dim_value: string | null
  cells: MetricCell[]
}

export interface PeriodRow {
  period_key: string
  period_label: string
  period_start: string
  period_end: string
  state_code: number
  state_alias: string
  provisional: boolean
  partial: boolean
  degraded: boolean
  rows: DimRow[]
}

export interface SentenceSlots {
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

export interface ReportScopeObj {
  kind: ReportScope
  city_code?: string | null
  hub_ids?: number[]
}

export interface ReportSeriesResponse {
  as_of: string
  data_as_of: string
  provisional: boolean
  scope: ReportScopeObj
  test_excluded: { specialist: number | null; hubs: number | null }
  test_rule: string | null
  denominator_basis: string | null
  wire_state: { hematoma: string; difficult_vein: string; reschedule_reason: string }
  period: { grain: string; since: string; until: string; clamped_to_floor: boolean }
  period_type: ReportPeriodType
  dimension: ReportDimension
  dimension_value: string | null
  dimension_values: string[] | null
  metric_order: string[]
  periods: PeriodRow[]
  sentence_slots: SentenceSlots
  rem5_floor_orders: number
  blocked_on: string[]
}

export interface ReportValue {
  value: string
  label: string
  wire_state: WireState
  channel?: string
}

export interface ReportValuesResponse {
  as_of: string
  scope: ReportScopeObj
  test_excluded: { specialist: number | null; hubs: number | null }
  dimension: ReportDimension
  values: ReportValue[]
}

export interface ReportQuery {
  scope: ReportScope
  period_type: ReportPeriodType
  dimension: ReportDimension
  dimension_value?: string | null
  since?: string | null
  until?: string | null
}

export function reportQueryString(q: ReportQuery): string {
  const p = new URLSearchParams()
  p.set('scope', q.scope)
  p.set('period_type', q.period_type)
  p.set('dimension', q.dimension)
  if (q.dimension_value) p.set('dimension_value', q.dimension_value)
  if (q.since) p.set('since', q.since)
  if (q.until) p.set('until', q.until)
  return p.toString()
}

export function fetchReportSeries(q: ReportQuery, signal?: AbortSignal): Promise<ReportSeriesResponse> {
  return apiFetch<ReportSeriesResponse>(`${REPORT_BASE}/series?${reportQueryString(q)}`, signal)
}

export function fetchReportValues(q: ReportQuery, signal?: AbortSignal): Promise<ReportValuesResponse> {
  return apiFetch<ReportValuesResponse>(`${REPORT_BASE}/values?${reportQueryString(q)}`, signal)
}

export function reportCsvUrl(q: ReportQuery): string {
  return `${REPORT_BASE}/export.csv?${reportQueryString(q)}`
}

/** A 503 from the report routes carries the locked detail string; surface it verbatim. */
export async function readApiDetail(url: string, signal?: AbortSignal): Promise<{ status: number; detail: string }> {
  const res = await fetch(url, { credentials: 'same-origin', signal })
  let detail = `API ${res.status}`
  try {
    const j = (await res.json()) as { detail?: unknown }
    if (typeof j.detail === 'string') detail = j.detail
    else if (j.detail && typeof j.detail === 'object' && 'message' in j.detail) detail = String((j.detail as { message: unknown }).message)
  } catch {
    /* non-JSON body: keep the status text */
  }
  return { status: res.status, detail }
}
