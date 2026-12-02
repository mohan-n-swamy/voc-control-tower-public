/**
 * V2-GOV API client — typed wrappers over /v1/governance/* (specialist_360_api,
 * nginx prefix /specialist-360/) and the scope writes on auth_gate /admin/rbac/*.
 *
 * Wire shape = snake_case, field names VERBATIM from
 * specs/217-specialist-360-v2/pack/V2-GOV/lld.md §3. Every count is a live value or
 * null — the sentence template lives in screens/governance/govHelpers.ts, never here.
 *
 * Two homes behind one screen (hld §6 choice B): reads + review + rebuild go to
 * specialist_360_api; grant-scope / revoke-scope go to auth_gate, the sole rbac.* writer.
 */
import { apiFetch, apiPost } from './client'

export const GOV_BASE = '/specialist-360/v1/governance'
export const RBAC_ADMIN_BASE = '/admin/rbac'

export type GovAction = 'exit-evidence view' | 'exit-evidence download' | 'joiner-list export' | 'PII reveal' | 'CSV export'
export type GovPurpose = 'capacity review' | 'grievance' | 'audit'
export type ReviewMark = 'legitimate' | 'needs a conversation' | 'breach'
export type JobState = 'green' | 'known baseline' | 'new failure' | 'blind'
export type FeedState = 'fresh' | 'stale' | 'failed' | 'not wired'
export type PartitionState = 'built' | 'degraded' | 'suspended'
export type ScopeType = 'national' | 'city' | 'hubs'

export interface SentenceSlotsWire {
  exit_view_count: number | null
  exit_download_count: number | null
  exit_people_count: number | null
  all_with_purpose: boolean | null
  joiner_export_count: number | null
  pii_reveal_count: number | null
  pending_scope_changes: number | null
}

export interface SummaryResponse {
  sentence_slots: SentenceSlotsWire
  window_days: number
  as_of: string
}

export interface LogReview {
  review_id: number
  mark: ReviewMark
  reviewer: string
  reviewed_at: string
}

export interface LogRow {
  access_id: number
  accessed_at: string
  viewer: string
  resolved_tier: string | null
  action: string
  subject_or_export: string | null
  purpose: GovPurpose | null
  scope: string | null
  status_code: number | null
  export_state: number | null
  denied: boolean
  review: LogReview | null
}

export interface LogResponse {
  rows: LogRow[]
  n: number
  window_days: number
}

export interface LogFilters {
  action?: GovAction | null
  person?: string | null
  purpose?: GovPurpose | null
  subject?: number | null
  days?: number
}

export interface JobRow {
  job: 'fact build' | 'sheet render' | 'reconciliation'
  state: JobState
  last_run_at: string | null
  as_of: string | null
  run_status: string | null
  one_line_result?: {
    orders: number | null
    surveys: number | null
    attribution_pct: number | null
    test_excluded: { specialist: number | null; hubs: number | null }
    active_30d: number | null
  } | null
  orphan_scripts?: string[]
}

export interface FeedRow {
  feed: string
  state: FeedState
  last_success_at: string | null
  as_of: string | null
  source_status: string | null
}

export interface FreshnessResponse {
  jobs: JobRow[]
  feeds: FeedRow[]
  as_of: string
  blocked_on: string[]
}

export interface PartitionRow {
  partition_month: string
  state: PartitionState
  state_code: number | null
  fact_rows: number | null
  last_built: string | null
  pending_correction_periods: string[]
}

export interface BuildStatusResponse {
  partitions: PartitionRow[]
  open_rebuild_requests: number
}

export interface AuditRow {
  kind: 'intervention' | 'cohort' | 'attribution'
  id: number
  occurred_on: string | null
  actor: string | null
  subject: string | null
  summary: string
  superseded_by: number | null
  corrected_on: string | null
  corrected_by: string | null
  correction_note: string | null
}

export interface AuditResponse {
  rows: AuditRow[]
  n: number
  blocked_on?: string[]
}

export interface GrantRow {
  scope_id: number
  user_role_id: number
  email: string
  tier: string
  scope_type: ScopeType
  scope_value: string
  granted_at: string | null
  last_used: string | null
  dormant: boolean
}

export interface PendingRow {
  kind: 'join' | 'move' | 'leaver'
  email: string
  suggested_tier: string | null
  suggested_scope: { scope_type: ScopeType; scope_value: string | null } | null
  scope_id: number | null
  current_scope: string | null
}

export interface UnresolvedHmo {
  hmo_specialist_id: number
  hub_id: number
  hub_name: string
  city: string
}

export interface ScopesResponse {
  grants: GrantRow[]
  pending_from_darwinbox: PendingRow[]
  pending_blocked: string | null
  unresolved_hmos: UnresolvedHmo[]
  unresolved_hmos_note_count: number | null
  unresolved_hmos_note_total: number | null
  unresolved_blocked: string | null
}

function qs(params: Record<string, string | number | null | undefined>): string {
  const parts: string[] = []
  for (const [k, v] of Object.entries(params)) {
    if (v === null || v === undefined || v === '') continue
    parts.push(`${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
  }
  return parts.length ? `?${parts.join('&')}` : ''
}

export function logQuery(f: LogFilters): string {
  return qs({ action: f.action, person: f.person, purpose: f.purpose, subject: f.subject, days: f.days ?? 30 })
}

export const getSummary = (days = 30) => apiFetch<SummaryResponse>(`${GOV_BASE}/summary${qs({ days })}`)
export const getLog = (f: LogFilters) => apiFetch<LogResponse>(`${GOV_BASE}/log${logQuery(f)}`)
export const logCsvUrl = (f: LogFilters) => `${GOV_BASE}/log/export.csv${logQuery(f)}`
export const getFreshness = () => apiFetch<FreshnessResponse>(`${GOV_BASE}/freshness`)
export const getBuildStatus = () => apiFetch<BuildStatusResponse>(`${GOV_BASE}/build-status`)
export const getAuditTrail = (days = 90) => apiFetch<AuditResponse>(`${GOV_BASE}/audit-trail${qs({ days })}`)
export const getScopes = () => apiFetch<ScopesResponse>(`${GOV_BASE}/scopes`)

export interface ReviewWrite { mark: ReviewMark; note?: string | null }
export interface ReviewResult { review_id: number; reviewed_at: string; reviewer: string; supersedes_id: number | null; mark: ReviewMark }
export const postReview = (accessId: number, body: ReviewWrite) =>
  apiPost<ReviewWrite, ReviewResult>(`${GOV_BASE}/log/${accessId}/review`, body)

export interface RebuildWrite { partition_month: string; affected_periods: string[]; reason: string }
export interface RebuildResult { request_id: number; requested_at: string }
export const postRebuildRequest = (body: RebuildWrite) =>
  apiPost<RebuildWrite, RebuildResult>(`${GOV_BASE}/rebuild-request`, body)

export interface GrantScopeWrite {
  email: string
  scope_type: ScopeType
  scope_value?: string | string[] | null
  reason: string
  tier?: string | null
}
export interface GrantScopeResult {
  scope_id: number
  user_role_id: number
  email: string
  tier: string
  scope_type: ScopeType
  scope_value: string
  granted_at: string
  granted_by: string
}
export const grantScope = (body: GrantScopeWrite) =>
  apiPost<GrantScopeWrite, GrantScopeResult>(`${RBAC_ADMIN_BASE}/grant-scope`, body)

export interface RevokeScopeWrite { scope_id: number; reason?: string | null }
export interface RevokeScopeResult { scope_id: number; email: string; scope_type: ScopeType; scope_value: string; revoked_by: string }
export const revokeScope = (body: RevokeScopeWrite) =>
  apiPost<RevokeScopeWrite, RevokeScopeResult>(`${RBAC_ADMIN_BASE}/revoke-scope`, body)
