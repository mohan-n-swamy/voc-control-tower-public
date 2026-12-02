/**
 * V2-specialist typed client (spec 217, pack/V2-specialist lld §4/§5).
 *
 * Every function binds a live specialist-360-api endpoint under
 * `/specialist-360/v1/specialist/{id}/…`. No fixtures, no fallbacks: an absence on the wire
 * (null rate, needs_live_wire, empty rows) is rendered as an absence by the screen.
 */
import { apiDownload, apiFetch, apiPost } from './client'

export type SentenceTemplateId = 'supported' | 'not_enough_data'
export type TrendSeriesKey = 'pediatric' | 'geriatric' | 'difficult_vein' | 'normal'
export type InterventionSource = 'cohort' | 'in_person' | 'mple'
export type TrainingStream = 'mple' | 'in_person'
export type CourseDueState = 'never' | 'valid' | 'due' | 'failed'
export type CorrectMode = 'void' | 're_attribute'
export type AccessPurpose = 'capacity review' | 'grievance' | 'audit'
export const ACCESS_PURPOSES: readonly AccessPurpose[] = ['capacity review', 'grievance', 'audit']

const BASE = '/specialist-360/v1/specialist'

export interface SentenceSlots {
  name: string | null
  hub: string | null
  tenure_months: number | null
  cohort_label: string | null
  wave_no: number | null
  intervention_count: number
  pivot_type: string | null
  pivot_on: string | null
  pediatric_share: number | null
  pediatric_hub_share: number | null
  before_n: number | null
  after_n: number | null
  enough_data: boolean
  painful_before: number | null
  painful_after: number | null
  hematoma_before: number | null
  hematoma_after: number | null
  hematoma_wire_state: 'live' | 'needs_live_wire'
}

export interface RecordResponse {
  identity: {
    name: string
    emp_id: string | null
    specialist_id: number
    hub: string | null
    hub_id: number | null
    city: string | null
    channel: string | null
    tenure_months: number | null
    is_hmo: boolean
    status: string | null
  }
  badges: Array<{ cohort_type: string; label: string; colour: string; wave_no: number | null }>
  sentence: { template_id: SentenceTemplateId; slots: SentenceSlots }
  viewer: { tier: string; rank: number; email: string }
  as_of: string
  is_provisional: boolean
  blocked_on: string[]
}

export interface HeatmapCellWire {
  metric_id: 'vpp' | 'mpp' | 'hematoma' | 'dv_vpp' | 'dv_reschedules'
  rate: number | null
  n: number | null
  floor: number
  floor_state: 'ok' | 'n_too_low' | 'needs_live_wire'
  band: 'needs_action' | 'watch' | 'ok' | null
  needs_live_wire: boolean
  multi_specialist?: boolean | null
  multi_specialist_n?: number | null
  numerator: number | null
}

export interface HeatmapRowResponse {
  cells: HeatmapCellWire[]
  window_days: number
  channel: string | null
  segment: string | null
  blocked_on: string[]
}

export interface TrendPoint { period: string; n: number | null; rate: number | null; is_provisional: boolean }
export interface TrendSeries { key: TrendSeriesKey; floor: number; needs_live_wire: boolean; n: number | null; points: TrendPoint[] }
export interface TrendMarker {
  kind: 'intervention' | 'dv'
  id: number
  at: string
  type: string
  state_code: number
  label: string
}
export interface TrendResponse { window: '8w' | '6m'; series: TrendSeries[]; markers: TrendMarker[]; blocked_on: string[] }

export interface ExposureSlice {
  share: number | null
  hub_share: number | null
  numerator: number | null
  denominator: number
  needs_live_wire?: boolean
}
export interface ExposureResponse {
  window_days: number
  pediatric: ExposureSlice
  geriatric: ExposureSlice
  dv: ExposureSlice
  blocked_on: string[]
}

export interface InterventionRow {
  intervention_id: number
  occurred_on: string
  type: string
  remark: string | null
  source: InterventionSource
  trainer_name: string | null
  trainer_emp_id: string | null
  cohort_label: string | null
  wave_no: number | null
  before_rate: number | null
  after_rate: number | null
  before_n: number
  after_n: number
  enough_data: boolean
  hematoma_before: number | null
  hematoma_after: number | null
  state_code: number
  supersedes_id: number | null
  superseded_by_id: number | null
  void_reason: string | null
  corrected_on: string | null
  reattributed_to: number | null
  reattributed_from: number | null
  logged_by: string
  logged_at: string | null
}
export interface InterventionsResponse { rows: InterventionRow[]; floor: number }

export interface TrainingRecordResponse {
  course_states: Array<{ course: string; state: CourseDueState; valid_until: string | null; stream: TrainingStream | null }>
  attempts: Array<{
    occurred_on: string | null
    place: string | null
    course: string
    stream: TrainingStream
    trainer_name: string | null
    trainer_emp_id: string | null
    result: string | null
    score: number | null
    valid_until: string | null
    struck: boolean
    corrected_on: string | null
  }>
}

export interface LinkedCasesResponse {
  cases: Array<{ voc_case_id: number; case_status: string | null; e_date: string | null; orders: number }>
  raw_rows: {
    window_days: number
    completed_orders: number
    painful_pricks: number
    hematomas: number | null
    hematoma_wire_state: 'live' | 'needs_live_wire'
  }
  reschedules: { wire_state: 'needs_live_wire' | 'live'; reason: string; owner: string }
  blocked_on: string[]
}

export interface ViolationEvent {
  penalty_event_id: number
  specialist_id: number
  penalty_date: string
  category: string
  issue_type: 'FATAL' | 'NON_FATAL' | 'ATTITUDE' | 'INTEGRITY' | string
  reason: string
  points: number | null
  penalty_rs: number | null
  request_id: string | null
  is_active: boolean
}
export interface ViolationListResponse { specialist_id: number; total: number; page: number; page_size: number; results: ViolationEvent[] }

export interface TrainerRequestRow {
  request_id: number
  specialist_id: number
  hub_id: number | null
  city_code: string | null
  reason: string
  requested_by: string
  requested_on: string | null
  due_on: string | null
  routed_to_specialist_id: number | null
  closed_by_intervention_id: number | null
  terminal_reason: string | null
  state_code: number
  updated_at: string | null
}

// ── reads ───────────────────────────────────────────────────────────────────

export const getRecord = (id: number, purpose: AccessPurpose, signal?: AbortSignal) =>
  apiFetch<RecordResponse>(`${BASE}/${id}/record?purpose=${encodeURIComponent(purpose)}`, signal)

export const getHeatmapRow = (
  id: number,
  f: { channel?: string | null; segment?: string | null; window_days?: number } = {},
  signal?: AbortSignal,
) => {
  const q = new URLSearchParams()
  if (f.channel) q.set('channel', f.channel)
  if (f.segment) q.set('segment', f.segment)
  q.set('window_days', String(f.window_days ?? 90))
  return apiFetch<HeatmapRowResponse>(`${BASE}/${id}/heatmap-row?${q.toString()}`, signal)
}

export const getTrend = (id: number, window: '8w' | '6m', signal?: AbortSignal) =>
  apiFetch<TrendResponse>(`${BASE}/${id}/trend?window=${window}`, signal)

export const getExposure = (id: number, signal?: AbortSignal) =>
  apiFetch<ExposureResponse>(`${BASE}/${id}/exposure`, signal)

export const getInterventions = (id: number, signal?: AbortSignal) =>
  apiFetch<InterventionsResponse>(`${BASE}/${id}/interventions`, signal)

export const getTrainingRecord = (id: number, signal?: AbortSignal) =>
  apiFetch<TrainingRecordResponse>(`${BASE}/${id}/training-record`, signal)

export const getLinkedCases = (id: number, signal?: AbortSignal) =>
  apiFetch<LinkedCasesResponse>(`${BASE}/${id}/linked-cases`, signal)

/** v1 violations read (E2Profile.tsx:1121 pattern) — reused, not re-implemented (R69). */
export const getViolations = (id: number, signal?: AbortSignal) =>
  apiFetch<ViolationListResponse>(`${BASE}/${id}/violations?page_size=500`, signal)

export const getTrainerRequests = (id: number, signal?: AbortSignal) =>
  apiFetch<{ rows: TrainerRequestRow[] }>(`${BASE}/${id}/trainer-requests`, signal)

export const recordCsvUrl = (id: number) => `${BASE}/${id}/record.csv`
export const downloadRecordCsv = (id: number, asOfDay: string) =>
  apiDownload(recordCsvUrl(id), `specialist_record_${id}_${asOfDay}.csv`)

// ── writes (this screen's four owned writes; no intervention emit — R65) ────

export const correctIntervention = (
  id: number,
  interventionId: number,
  body: {
    mode: CorrectMode
    void_reason: string
    corrected_occurred_on?: string | null
    corrected_type?: string | null
    target_specialist_id?: number | null
  },
) =>
  apiPost<typeof body, { original_id: number; superseding_id: number; original_state: number; target_specialist_id: number | null }>(
    `${BASE}/${id}/interventions/${interventionId}/correct`,
    body,
  )

export const markNotIntervention = (id: number, interventionId: number, reason: string) =>
  apiPost<{ reason: string }, { intervention_id: number; state_code: number }>(
    `${BASE}/${id}/interventions/${interventionId}/mark-not-intervention`,
    { reason },
  )

export const markClinicalRefusal = (id: number, eventId: number, reason: string) =>
  apiPost<{ reason: string }, { event_id: number; state_code: number }>(
    `${BASE}/${id}/dv-events/${eventId}/mark-clinical-refusal`,
    { reason },
  )

export const acquireTrainerRequest = (id: number, reason: string) =>
  apiPost<{ reason: string }, TrainerRequestRow>(`${BASE}/${id}/trainer-requests`, { reason })

export const withdrawTrainerRequest = (id: number, requestId: number, terminal_reason: string) =>
  apiPost<{ terminal_reason: string }, { request_id: number; state_code: number }>(
    `${BASE}/${id}/trainer-requests/${requestId}/withdraw`,
    { terminal_reason },
  )

export const declineTrainerRequest = (id: number, requestId: number, terminal_reason: string) =>
  apiPost<{ terminal_reason: string }, { request_id: number; state_code: number }>(
    `${BASE}/${id}/trainer-requests/${requestId}/decline`,
    { terminal_reason },
  )
