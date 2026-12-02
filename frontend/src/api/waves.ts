// V2-WAVES API client (spec 217, pack/V2-WAVES/lld.md §3). Wire shape is the
// server's snake_case, verbatim. The specialist-360 service is reached through the
// same-origin /specialist-360 prefix (nginx in prod, vite proxy in dev).
import { apiDownload, apiFetch, apiPatch, apiPost } from './client'
import type { WaveSentenceSlots } from '../screens/waves/wavesHelpers'

export const WAVES_BASE = '/specialist-360/v1/waves'

export interface TestExcluded {
  specialist: number | null
  hubs: number | null
}

/** Shared envelope (lld.md §3): every scoped read carries these. */
export interface WavesEnvelope {
  as_of: string | null
  provisional?: boolean | null
  test_excluded: TestExcluded
  can_write: boolean
  blocked_on: string[]
}

export type DeliveryMode = 'online' | 'in_person'
export type CohortType =
  | 'hematoma' | 'painful_prick_vpp' | 'paediatric' | 'difficult_vein' | 'geriatric' | 'post_induction_refresher'

export interface WaveRow {
  wave_id: number
  cohort_id: number
  cohort_name: string
  cohort_type: CohortType | string
  badge_color: string
  badge_label: string
  wave_no: number
  scope: string
  state_code: number
  state_label: string
  delivery_mode: DeliveryMode
  course_name: string | null
  selection_window_start: string
  selection_window_end: string
  selection_rule: string
  trained_on: string | null
  trained_on_planned: string | null
  member_count: number
  baseline_window: string | null
  outcome_window: string | null
  created_at: string
  created_by: string
  closed_at: string | null
  closed_by: string | null
  supersedes_wave_id: number | null
  superseded_by_wave_id: number | null
  backfilled: boolean
  completion_mple_pct?: number | null
  completion_offline_pct?: number | null
}

export interface WaveListResponse extends WavesEnvelope {
  waves: WaveRow[]
  hmo_scope_hub_ids: number[] | null
  hmo_empty_message: string | null
}

export interface MpleCompletion {
  status: 'completed' | 'outstanding'
  completed_on: string | null
}

export interface OfflineAttendance {
  attended: boolean
  attended_on: string | null
  score: number | null
  max_score: number | null
  result: string | null
}

export interface WaveMember {
  member_id: number
  specialist_id: number
  emp_id: string | null
  name: string | null
  hub_id: number | null
  hub: string | null
  city: string | null
  draws_n: number | null
  baseline_rate: number | null
  baseline_events: number | null
  n_too_low: boolean
  reason: string | null
  previously_in_cohort: boolean
  mple_completion: MpleCompletion | null
  mple_due_date: string | null
  offline_attendance: OfflineAttendance | null
  state_code: number
  nomination_source: string | null
  joined_at: string | null
  left_at: string | null
  confirmed_by: string | null
  confirmed_at: string | null
  not_selected_reason_code: string | null
  not_selected_reason_text: string | null
  late_joiner: boolean
}

export interface WaveDetailResponse extends WavesEnvelope {
  wave: WaveRow
  course_editable: boolean
  sentence_slots: WaveSentenceSlots
  members: WaveMember[]
  comparator_note: string
  late_joiners: { n: number; reason: string; specialist_ids: number[] }
  hmo_scope_hub_ids: number[] | null
  hmo_empty_message: string | null
}

export interface CoverageLine {
  line_code: string
  display_name: string
  cadence: string
  is_cohort_type: boolean
  collection_mode: 'at_home' | 'occ'
  course_name: string | null
  certified_mple_pct: number | null
  certified_mple_num: number | null
  certified_mple_den: number | null
  certified_offline_pct: number | null
  certified_offline_num: number | null
  certified_offline_den: number | null
  at_home_in_person_count: number | null
  rostered_idle_n: number | null
  in_one_stream_only_n: number | null
  mple_applicable: boolean
  offline_applicable: boolean
}

export interface CoverageResponse extends WavesEnvelope {
  lines: CoverageLine[]
  denominator_definition: string
  period: { grain: string; since: string; until: string }
  scope: { kind: string; city_code: string | null }
}

export interface CoverageRowsQuery {
  line: string
  collection_mode: string
  stream: 'mple' | 'offline'
  side: 'numerator' | 'denominator'
  scope: string
  period: string
}

export interface CoverageRowsResponse {
  rows: Array<Record<string, string | number | null>>
  side: 'numerator' | 'denominator'
  stream: 'mple' | 'offline'
  line: string
  collection_mode: string
  n: number
  definition: string
}

export interface ArchiveIntervention {
  intervention_id: number
  specialist_id: number
  name: string | null
  emp_id: string | null
  occurred_on: string
  type: string
  remark: string | null
  source: string
  state_code: number
  superseded_by_id: number | null
  logged_by: string
  logged_at: string
}

export interface ArchiveResponse {
  closed: boolean
  wave: WaveRow
  interventions: ArchiveIntervention[]
  note: string | null
  remark?: string
}

export interface CoursesResponse {
  courses: Array<{ course_name: string; delivery_mode: DeliveryMode | null }>
  delivery_mode_source: string | null
  blocked_on: string[]
}

export interface CreateWaveBody {
  cohort_name?: string
  cohort_type: CohortType
  scope: string
  delivery_mode: DeliveryMode
  course_name?: string | null
  selection_window_start: string
  selection_window_end: string
  selection_rule: string
  trained_on_planned?: string | null
  candidate_specialist_ids?: number[]
}

export interface CreateWaveResponse {
  wave_id: number
  cohort_id: number
  wave_no: number
  members_added: number
  state_code: number
}

export type NotSelectReason = 'below_n_floor' | 'exited' | 'already_in_cohort' | 'other'

export interface NotSelectBody {
  reason_code: NotSelectReason
  reason_text?: string
}

export interface RosterResolveRow {
  row_no: number
  source_specialist_id?: string | null
  emp_id: string | null
  name: string | null
  hub: string | null
}

export interface RosterMatched extends RosterResolveRow {
  specialist_id: number
  resolved_emp_id: string | null
  resolved_name: string | null
  resolved_hub: string | null
  matched_on: string
}

export interface RosterResolveResponse {
  header: string[]
  row_count: number
  matched: RosterMatched[]
  unmatched: Array<RosterResolveRow & { cause: string }>
  already_member: Array<RosterResolveRow & { specialist_id: number }>
  error: string | null
}

export interface CloseBody {
  trained_on?: string
}

export interface CloseResponse {
  wave: { wave_id: number; state_code: number; closed_at: string | null; trained_on: string; closed_by: string }
  members_archived: number
  emitted: { interventions: number } | null
}

export function wavesListUrl(scope = 'national'): string {
  return `${WAVES_BASE}?scope=${encodeURIComponent(scope)}`
}

export function waveDetailUrl(waveId: number): string {
  return `${WAVES_BASE}/${waveId}`
}

export function coverageUrl(scope = 'national', period = '30d'): string {
  return `${WAVES_BASE}/coverage?scope=${encodeURIComponent(scope)}&period=${encodeURIComponent(period)}`
}

export function coverageRowsUrl(q: CoverageRowsQuery): string {
  const p = new URLSearchParams({ line: q.line, collection_mode: q.collection_mode, stream: q.stream, side: q.side, scope: q.scope, period: q.period })
  return `${WAVES_BASE}/coverage/rows?${p.toString()}`
}

export function waveArchiveUrl(waveId: number): string {
  return `${WAVES_BASE}/${waveId}/archive`
}

export const coursesUrl = `${WAVES_BASE}/courses`

export function getCoverageRows(q: CoverageRowsQuery, signal?: AbortSignal): Promise<CoverageRowsResponse> {
  return apiFetch<CoverageRowsResponse>(coverageRowsUrl(q), signal)
}

export function getArchive(waveId: number, signal?: AbortSignal): Promise<ArchiveResponse> {
  return apiFetch<ArchiveResponse>(waveArchiveUrl(waveId), signal)
}

export function createWave(body: CreateWaveBody): Promise<CreateWaveResponse> {
  return apiPost<CreateWaveBody, CreateWaveResponse>(WAVES_BASE, body)
}

export function configureWaveCourse(waveId: number, courseName: string): Promise<{ wave: WaveRow }> {
  return apiPatch(`${WAVES_BASE}/${waveId}/course`, { course_name: courseName })
}

export interface ConfirmResponse { state_code: number; confirmed_by: string; confirmed_at: string }

export function confirmMember(waveId: number, memberId: number): Promise<ConfirmResponse> {
  return apiPost<Record<string, never>, ConfirmResponse>(`${WAVES_BASE}/${waveId}/members/${memberId}/confirm`, {})
}

export interface NotSelectResponse { state_code: number; left_at: string; label: string }

export function notSelectMember(waveId: number, memberId: number, body: NotSelectBody): Promise<NotSelectResponse> {
  return apiPost<NotSelectBody, NotSelectResponse>(`${WAVES_BASE}/${waveId}/members/${memberId}/not-select`, body)
}

export interface RosterAppendResponse { appended: number; specialist_ids: number[]; already_member: number[] }

export function rosterAppend(waveId: number, specialistIds: number[], source: 'uploaded' | 'screen_nominated' = 'uploaded'): Promise<RosterAppendResponse> {
  return apiPost<{ specialist_ids: number[]; nomination_source: string }, RosterAppendResponse>(
    `${WAVES_BASE}/${waveId}/roster/append`, { specialist_ids: specialistIds, nomination_source: source },
  )
}

/** Multipart upload — resolve only; the server writes nothing on this call (C7 step 1). */
export async function rosterResolve(waveId: number, file: File, mapping: Record<string, string>): Promise<RosterResolveResponse> {
  const fd = new FormData()
  fd.append('file', file)
  fd.append('mapping', JSON.stringify(mapping))
  const res = await fetch(`${WAVES_BASE}/${waveId}/roster/resolve`, { method: 'POST', body: fd, credentials: 'same-origin' })
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const j = await res.json() as { detail?: unknown }
      detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
    } catch { /* keep the status text */ }
    throw new Error(detail)
  }
  return res.json() as Promise<RosterResolveResponse>
}

export function closeWave(waveId: number, body: CloseBody): Promise<CloseResponse> {
  return apiPost<CloseBody, CloseResponse>(`${WAVES_BASE}/${waveId}/close`, body)
}

export function downloadMembersCsv(waveId: number): Promise<void> {
  return apiDownload(`${WAVES_BASE}/export.csv?what=members&wave_id=${waveId}`, `waves-members-${waveId}.csv`)
}

export function downloadCoverageCsv(scope: string, period: string): Promise<void> {
  return apiDownload(`${WAVES_BASE}/export.csv?what=coverage&scope=${encodeURIComponent(scope)}&period=${encodeURIComponent(period)}`, `waves-coverage-${scope}-${period}.csv`)
}
