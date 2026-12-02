import { apiDownload, apiFetch, apiPost } from './client'

export const HEATMAP_BASE = '/specialist-360/v1/heatmap'

export type HeatmapColumnId = 'vpp' | 'mpp' | 'hematoma' | 'dv_vpp' | 'dv_reschedules' | 'orders_total'
export type HeatmapMode = 'per_1000' | 'absolute' | 'share'
export type HeatmapFloorState = 'ok' | 'n_too_low' | 'below_review_floor' | 'needs_live_wire' | 'no_draws'

export interface HeatmapParams {
  scope: string
  period_type: 'rolling' | 'week' | 'month'
  period_days?: number | null
  period_start?: string | null
  period_end?: string | null
  channel: 'all' | 'ServiceHub' | 'At-Home' | 'e-Clinic'
  segment: 'all' | 'pediatric' | 'geriatric' | 'normal'
  mode: HeatmapMode
  sort?: string
}

export interface SentenceSlots {
  concentrated_specialist_count: number | null
  fleet_share_pct: number | null
  drew_in_window_base: number | null
  painful_share_pct: number | null
  above_floor_count: number | null
  persisted_count: number | null
  avoidance_risk_count: number | null
  dv_pain_count: number | null
  suppressed_cell_count: number | null
  rostered_idle_count: number | null
  test_excluded_specialists: number | null
  test_excluded_hubs: number | null
  period_label: string
  scope_label: string
}

export interface CellWire {
  column: HeatmapColumnId
  rate_per_1000: number | null
  numerator: number | null
  denominator: number | null
  band: 'h0' | 'h1' | 'h2' | 'h3' | 'h4' | 'h5' | null
  floor_state: HeatmapFloorState
  suppressed: boolean
  multi_specialist: boolean
  ci_low: number | null
  ci_high: number | null
  wire_state: 'live' | 'needs_live_wire'
}

export interface SpecialistRow {
  specialist_id: number
  emp_id: string
  name: string
  is_hmo: boolean
  drew: boolean
  cells: CellWire[]
  remarks: string[]
  cohort_badges: string[]
}

export interface HubGroup {
  hub_id: number | null
  hub_name: string
  channel_chip: 'ServiceHub' | 'At-Home' | 'e-Clinic' | 'mixed'
  hmo_name: string | null
  specialist_count: number
  rows: SpecialistRow[]
}

export interface CityGroup {
  city_code: string
  city_name: string
  hub_count: number
  specialist_count: number
  hubs: HubGroup[]
}

export interface HeatmapGridResponse {
  scope: string
  scope_label: string
  period_type: string
  period_days: number | null
  period_start: string
  period_end: string
  period_label: string
  channel: string
  segment: string
  mode: HeatmapMode
  is_provisional: boolean
  as_of: string
  test_excluded: { specialist: number; hubs: number }
  sentence_slots: SentenceSlots
  cities: CityGroup[]
  footer: Record<string, unknown>
  reschedule_group: { state: string; label: string }
  legend: { pending_registry_columns: string[]; floors: Record<string, number>; bands: Record<string, unknown> }
  degraded: null | Record<string, unknown>
}

export interface HeatmapCellDetail {
  specialist_id: number
  name: string
  column: HeatmapColumnId
  cell: CellWire
  numerator_n: number | null
  denominator_n: number | null
  persistence: Record<string, unknown>
  last_intervention: Record<string, unknown> | null
  dv_sentence: string | null
  wire_state: 'live' | 'needs_live_wire'
  drill: { numerator: string; denominator: string }
  period_start: string
  period_end: string
}

export interface HeatmapRowStrip {
  specialist_id: number
  training: Record<string, unknown>[]
  certification: Record<string, unknown>[]
  ladder_level: number | null
  cohort_badges: string[]
  last_intervention: Record<string, unknown> | null
  series: Record<string, unknown>[]
  exposure: Record<string, number | null>
}

export interface HeatmapAuditResponse {
  column: HeatmapColumnId
  curve: { rank: number; cumulative_share_pct: number; specialist_id: number }[]
  low_n_exclusions: { specialist_id: number; name: string; denominator: number; floor: number }[]
  low_n_count: number
}

function qs(params: object): string {
  const q = new URLSearchParams()
  Object.entries(params as Record<string, unknown>).forEach(([k, v]) => {
    if (v !== null && v !== undefined && v !== '') q.set(k, String(v))
  })
  return q.toString()
}

export const heatmapApi = {
  grid: (params: HeatmapParams, signal?: AbortSignal) =>
    apiFetch<HeatmapGridResponse>(`${HEATMAP_BASE}/grid?${qs(params)}`, signal),
  cell: (params: HeatmapParams, specialistId: number, column: HeatmapColumnId, signal?: AbortSignal) =>
    apiFetch<HeatmapCellDetail>(`${HEATMAP_BASE}/cell?${qs({ ...params, specialist_id: specialistId, column })}`, signal),
  rowStrip: (params: HeatmapParams, specialistId: number, signal?: AbortSignal) =>
    apiFetch<HeatmapRowStrip>(`${HEATMAP_BASE}/row/${specialistId}/strip?${qs(params)}`, signal),
  audit: (params: HeatmapParams, column: HeatmapColumnId, signal?: AbortSignal) =>
    apiFetch<HeatmapAuditResponse>(`${HEATMAP_BASE}/audit?${qs({ ...params, column })}`, signal),
  csv: (params: HeatmapParams) =>
    apiDownload(`${HEATMAP_BASE}/export.csv?${qs(params)}`, `hotspots_${params.scope}_${params.period_days ?? 'period'}_${params.channel}_${params.segment}.csv`),
  logExport: (body: { kind: 'png'; scope: string; periodLabel: string; channel: string; segment: string }) =>
    apiPost<typeof body, { ok: boolean }>(`${HEATMAP_BASE}/export-log`, body),
}
