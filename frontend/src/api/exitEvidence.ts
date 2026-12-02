/**
 * Exit evidence API client — V2-EXIT (spec 217), typed wrappers over
 * /specialist-360/v1/specialist/{id}/exit-evidence/* (pack/V2-EXIT/lld.md §3).
 *
 * Auth / redirect / DEV_KEY: delegated to frontend/src/api/client.ts
 * (apiFetch · apiPost · apiDownload · ApiPostError · AuthExpiredError).
 *
 * Wire shape = snake_case, field names VERBATIM from lld.md §3 — do not rename
 * here or in screens. Every rate carries its n; a rate below its floor is null
 * (the screen says "n too low", never 0); an unwired feed is NEEDS_LIVE_WIRE.
 *
 * R49 (LOCKED): until HR signs off, every route answers 423 with the gate's
 * sentence. The screen renders that sentence and nothing else.
 */
import { apiFetch, apiPost, apiDownload } from './client'

export const EXIT_BASE = '/specialist-360/v1/specialist'

export type Purpose = 'capacity review' | 'grievance' | 'audit'
export type TriedState = 'supported' | 'not_tried' | 'too_early'
export type Outcome = 'retained' | 'reassigned' | 'review_closed'
export type ReassignSegment = 'pediatric' | 'geriatric' | 'difficult_vein'
export type PeerSegment = ReassignSegment | 'normal'
export type Verdict = 'improved' | 'unchanged' | 'worsened' | 'not_enough_data'

export interface OpenResponse {
  access_id: number
  purpose: Purpose
  subject_specialist_id: number
  viewer_email: string
  viewer_tier: string
  opened_at: string
}

export interface Tried {
  state: TriedState
  decision_supported_from: string | null
  intervention_count: number
  completed_orders_since: number | null
  weeks_since: number | null
  last_intervention_on: string | null
}

export interface SentenceSlots {
  name: string | null
  hub: string | null
  tenure_months: number | null
  intervention_count: number | null
  completed_orders_since: number | null
  weeks_since: number | null
  last_intervention_on: string | null
  decision_supported_from: string | null
}

export interface InterventionRow {
  intervention_id: number
  occurred_on: string | null
  type: string
  remark: string | null
  source: 'cohort' | 'in_person' | 'mple' | string
  metric: string
  before_rate: number | null
  before_n: number
  after_rate: number | null
  after_n: number
  verdict: Verdict
  state_code: number
}

export interface TrendPoint { d: string; v: number | null; n: number }
export interface TrendSeries { metric: string; wire_state: 'live' | 'NEEDS_LIVE_WIRE'; points: TrendPoint[] }
export interface Trend {
  windows: string[]
  window: '8w' | '6m'
  since: string
  series: TrendSeries[]
  markers: { intervention: { on: string; intervention_id: number }[]; dv: { on: string }[] }
}

export interface DvPair {
  dv_vpp_per_1000: number | null
  dv_vpp_n: number
  dv_reschedules: number | null
  dv_events_n: number
  caveat: string
  status: 'ok' | 'n_too_low' | 'NEEDS_LIVE_WIRE'
  window_days: number
}

export interface PeerRow {
  segment: PeerSegment
  this_rate: number | null
  this_n: number
  peer_rate: number | null
  peer_n: number
  peer_specialists: number
  gap: number | null
}

export interface BelowFold {
  violations_n: number
  complaints_n: number
  exposure: {
    pediatric_share: number | null
    geriatric_share: number | null
    dv_share: number | null
    completed_orders: number
  }
  raw_row_count: number
}

export interface OutcomeRow {
  outcome_id: number
  outcome: Outcome
  review_date: string | null
  reassign_segments: ReassignSegment[]
  reason: string
  decided_by: string
  decided_at: string
  access_id: number
  supersedes_id: number | null
  superseded_by_id: number | null
  void_reason: string | null
  state_code: number
}

export interface ExitEvidenceResponse {
  specialist: { specialist_id: number; name: string | null; hub: string | null; hub_id: number | null; city: string | null; tenure_months: number | null }
  tried: Tried
  sentence_slots: SentenceSlots
  interventions: InterventionRow[]
  trend: Trend
  dv_pair: DvPair
  peers: PeerRow[]
  below_fold: BelowFold
  outcomes: OutcomeRow[]
  access_id: number
  viewer_email: string
  period: { grain: string; days: number; since: string; until: string }
  provisional: boolean
  as_of: string | null
  test_excluded: { specialist: number | null; hubs: number | null }
  blocked_on: string[]
}

export interface OutcomeBody {
  access_id: number
  outcome: Outcome
  review_date?: string
  reassign_segments?: ReassignSegment[]
  reason: string
}

export interface OutcomeResponse { outcome_id: number; decided_at: string; state_code: number }

export function openExit(specialistId: number, purpose: Purpose): Promise<OpenResponse> {
  return apiPost<{ purpose: Purpose }, OpenResponse>(`${EXIT_BASE}/${specialistId}/exit-evidence/open`, { purpose })
}

export function fetchExitEvidence(specialistId: number, accessId: number, window: '8w' | '6m', signal?: AbortSignal): Promise<ExitEvidenceResponse> {
  return apiFetch<ExitEvidenceResponse>(`${EXIT_BASE}/${specialistId}/exit-evidence?access_id=${accessId}&window=${window}`, signal)
}

export function fetchExitTrend(specialistId: number, accessId: number, window: '8w' | '6m', signal?: AbortSignal): Promise<{ trend: Trend }> {
  return apiFetch<{ trend: Trend }>(`${EXIT_BASE}/${specialistId}/exit-evidence/trend?access_id=${accessId}&window=${window}`, signal)
}

export function recordOutcome(specialistId: number, body: OutcomeBody): Promise<OutcomeResponse> {
  return apiPost<OutcomeBody, OutcomeResponse>(`${EXIT_BASE}/${specialistId}/exit-evidence/outcome`, body)
}

export function exitCsvUrl(specialistId: number, accessId: number, purpose: Purpose): string {
  return `${EXIT_BASE}/${specialistId}/exit-evidence/export.csv?access_id=${accessId}&purpose=${encodeURIComponent(purpose)}`
}

/** Server-side CSV only — never assembled in the browser (C9a). */
export function downloadExitCsv(specialistId: number, accessId: number, purpose: Purpose, date: string): Promise<void> {
  return apiDownload(exitCsvUrl(specialistId, accessId, purpose), `exit-evidence_${specialistId}_${date}.csv`)
}
