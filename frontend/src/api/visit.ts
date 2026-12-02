// visit.ts — data module for V2-VISIT (spec 217, pack C9).
//
// Wire shapes mirror src/services/specialist_360_api/routes/visit.py verbatim
// (snake_case, lld.md §3). Nothing is renamed on the way in; the tabs render
// the wire. Base path follows E1Search's `/specialist-360/...` proxy prefix.
import { apiDownload, apiFetch, apiFetchMemo, apiPost } from './client'

const BASE = '/specialist-360/v1/visit'
const TAB_TTL_MS = 60_000

export type ScopeKind = 'national' | 'city' | 'hmo'
export interface Scope { kind: ScopeKind; city_code?: string; hub_ids?: number[] }
export interface TestExcluded { specialist: number; hubs: number }
export interface Envelope {
  as_of: string | null
  provisional: boolean
  scope: Scope
  test_excluded: TestExcluded
}

export type SentenceSlotId =
  | 'places-needing-visit' | 'recerts-due' | 'never-certified'
  | 'hubs-no-session-6mo' | 'pending-requests' | 'nearest-place' | 'nearest-due-count'
export type SentenceSlots = Record<SentenceSlotId, number | string | null>

export type PlaceKind = 'hub' | 'occ'
export interface PlaceDue {
  place_id: number
  place_name: string
  place_kind: PlaceKind
  city_code: string
  channel: string
  recerts_due: number
  never_certified: number
  last_in_person_session_on: string | null
  pending_requests: number
  why: string
  due_total: number
}
export interface DueResponse extends Envelope { sentence_slots: SentenceSlots; places: PlaceDue[] }

export type DueState = 'never' | 'valid' | 'due' | 'failed'
export type Stream = 'mple' | 'in_person' | null
export interface CourseChip {
  course_name: string
  stream: Stream
  due_state: DueState
  expires_on: string | null
  failed_on: string | null
  num_rows: number
  den_rows: number
}
export interface PlaceSpecialist { specialist_id: number; emp_id: string | null; name: string; courses: CourseChip[] }
export interface PlaceDueDetail extends Envelope {
  place: { place_id: number; place_name: string; place_kind: PlaceKind; city_code: string; channel: string }
  specialist: PlaceSpecialist[]
}

export type Grain = 'iso_week' | 'calendar_month' | 'custom'
export type RankMode = 'bottom' | 'top'
export interface PeriodQuery { since: string; until: string }
export interface RankingQuery extends PeriodQuery { scope: string; rank_mode: RankMode; grain: Grain }
export interface RankedPlace {
  rank: number
  place_id: number
  place_name: string
  place_kind: PlaceKind
  city_code: string
  channel: string
  hmo_name: string | null
  draws: number
  vpp_per_1000: number | null
  mpp_per_1000: number | null
  hematoma_per_1000: number | null
  vpp_n: number
  mpp_n: number
  hematoma_n: number | null
  vpp_response_rate: number | null
  mpp_response_rate: number | null
  hematoma_response_rate: number | null
  vpp_ci_lo: number | null
  mpp_ci_lo: number | null
  hematoma_ci_lo: number | null
  persistence: string | null
  contributors: { name: string; share_pct: number; count: number }[]
  rows_num: number
  rows_den: number
  in_city_bottom_10: boolean
  city_rank: number | null
  city_eligible: number | null
}
export interface RankingResponse extends Envelope {
  policy_line: string
  policy_label: string
  period: { grain: Grain; since: string; until: string }
  hmo_none_sentence: string | null
  places: RankedPlace[]
  low_n_excluded: { place_id: number; place_name: string; draws: number }[]
}

export interface Member {
  specialist_id: number
  emp_id: string | null
  name: string
  draws: number
  vpp_per_1000: number | null
  mpp_per_1000: number | null
  hematoma_per_1000: number | null
  dv_vpp_per_1000: number | null
  dv_reschedules_per_1000: number | null
  dv_status: 'NEEDS_LIVE_WIRE' | 'live'
  last_intervention_on: string | null
  last_intervention_course: string | null
  rows_num: number
  rows_den: number
  share_pct: number | null
  contribution_count: number
}
export interface MembersResponse extends Envelope {
  hub: { hub_id: number; hub_name: string; city_code: string; channel: string; hmo_name: string | null; hmo_specialist_id: number | null }
  members: Member[]
}

// E1a — entity 40 state codes on the wire (integers, never strings).
export const REQ_PENDING = 4020
export const REQ_WITHDRAWN = 4030
export const REQ_DECLINED = 4040
export const REQ_CLOSED_BY_INTERVENTION = 4050
export type RequestStateFilter = '4020' | 'all'
export interface TrainerRequest {
  request_id: number
  requested_on: string
  specialist_id: number
  specialist_name: string | null
  hub_id: number | null
  hub_name: string | null
  city_code: string | null
  reason: string
  requested_by: string
  due_on: string | null
  routed_to_specialist_id: number | null
  routed_to_name: string | null
  state_code: number
  state_alias: string
  terminal_reason: string | null
  closed_by_intervention_id: number | null
  can_decline: boolean
  can_withdraw: boolean
}
export interface RequestsResponse extends Envelope {
  requests: TrainerRequest[]
  write_gate: { trainer_tier_present: boolean }
}
export interface TransitionResponse { request_id: number; state_code: number; terminal_reason: string; updated_at: string }

export function visitUrl(path: string, q: Record<string, string | undefined>): string {
  const sp = new URLSearchParams()
  for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== '') sp.set(k, v)
  const qs = sp.toString()
  return `${BASE}${path}${qs ? `?${qs}` : ''}`
}

export const fetchVisitDue = (scope: string) =>
  apiFetchMemo<DueResponse>(visitUrl('/due', { scope }), TAB_TTL_MS)
export const fetchPlaceDue = (placeId: number, scope: string) =>
  apiFetch<PlaceDueDetail>(visitUrl(`/due/places/${placeId}`, { scope }))
export const fetchRanking = (q: RankingQuery) =>
  apiFetchMemo<RankingResponse>(visitUrl('/ranking', { ...q }), TAB_TTL_MS)
export const fetchMembers = (hubId: number, q: PeriodQuery) =>
  apiFetch<MembersResponse>(visitUrl(`/ranking/${hubId}/members`, { ...q }))
export const fetchRequests = (scope: string, state: RequestStateFilter) =>
  apiFetch<RequestsResponse>(visitUrl('/requests', { scope, state }))
export const declineRequest = (id: number, reason: string) =>
  apiPost<{ reason: string }, TransitionResponse>(`${BASE}/requests/${id}/decline`, { reason })
export const withdrawRequest = (id: number, reason?: string) =>
  apiPost<{ reason?: string }, TransitionResponse>(`${BASE}/requests/${id}/withdraw`, reason ? { reason } : {})

/** CSV twin (C7): server-side, same query as the tab. Download carries the auth wiring. */
export const downloadVisitCsv = (tab: 'due' | 'ranking' | 'requests', q: Record<string, string | undefined>) =>
  apiDownload(visitUrl('/export.csv', { tab, ...q }), `visit-${tab}.csv`)
