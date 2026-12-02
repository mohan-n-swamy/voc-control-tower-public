/**
 * V2-DEFS API client — typed wrappers over /v1/definitions/* (spec 217,
 * pack/V2-DEFS/lld.md §1–§2). Wire shape = snake_case, field names VERBATIM
 * from lld §2 — do not rename here or in screens/defs.
 *
 * The registry (src/lib/wbr_metrics/registry.py, MEA-8) is absent today: the
 * list / entry / export routes answer 503 with a `detail` string the screen
 * renders as-is. Reconciliation still serves.
 */
import { AuthExpiredError, apiPost } from './client'

/** A non-2xx read whose `detail` the screen must render verbatim — the 503
 *  "registry not built — …" STOP (lld §6) is the load-bearing case. apiFetch
 *  drops the body on non-ok, so reads here go through readJson instead. */
export class DefinitionsApiError extends Error {
  status: number
  detail: string
  constructor(status: number, detail: string, url: string) {
    super(`${status}: ${detail} (${url})`)
    this.name = 'DefinitionsApiError'
    this.status = status
    this.detail = detail
  }
}

const DEV_KEY = import.meta.env.VITE_INTERNAL_KEY as string | undefined

async function readJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (import.meta.env.DEV && DEV_KEY) headers['X-Internal-Key'] = DEV_KEY
  const res = await fetch(url, { headers, signal, redirect: 'manual', credentials: 'same-origin' })
  if (res.type === 'opaqueredirect' || res.status === 401) throw new AuthExpiredError(url)
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const body = (await res.json()) as { detail?: unknown }
      if (typeof body?.detail === 'string') detail = body.detail
      else if (body?.detail != null) detail = JSON.stringify(body.detail)
    } catch { /* non-JSON error body: keep the HTTP status line */ }
    throw new DefinitionsApiError(res.status, detail, url)
  }
  return res.json() as Promise<T>
}

export const DEFINITIONS_BASE = '/specialist-360/v1/definitions'

export interface DefinitionEntry {
  metric_id: string
  display_name: string
  family: string
  display_order: number
  rule: string
  numerator: string
  denominator: string
  exclusions: string
  sql_literal: string
  source_tables: string[]
  grains: string[]
  dimensions: string[]
  divergences: string[]
  unit: string
  precision: number
  state_code: number
  issue_count_open: number
}

/** hld §6 slot ids; values only, null → em dash (R43). */
export type SentenceSlotId =
  | 'metric-count' | 'diff-week' | 'diff-metric' | 'diff-dimension' | 'app-value' | 'sheet-value'
  | 'open-issue-ref' | 'test-excluded-specialist' | 'test-excluded-hubs' | 'restatement-date' | 'restatement-rule'

export type SentenceSlots = Partial<Record<SentenceSlotId, string | number | null>>

export interface DefinitionsResponse {
  entries: DefinitionEntry[]
  sentence_slots: SentenceSlots
  as_of: string
  test_excluded: { specialist?: number; hubs?: number }
}

export type ReconStatus = 'agree' | 'differs' | 'not-computed'
export type GuardStateValue = 'green' | 'red' | 'not-computed'

export interface ReconciliationRow {
  iso_week: string
  metric_id: string
  dimension: string
  app_value: number | null
  sheet_value: number | null
  golden_flow_value: number | null
  live_vs_bucketed: ReconStatus
  status: ReconStatus
  open_issue_ids: number[]
}

export interface GuardState {
  guard: 'test-entity' | 'active-definition'
  label: string
  state: GuardStateValue
  last_run_at: string | null
  detail: string | null
}

export interface RestatementEntry {
  restated_on: string
  rule_ref: string
  per_tab: Record<string, { before?: number | null; after?: number | null; rows_affected?: number | string | null }>
}

export interface OpenIssueRow {
  issue_id: number
  metric_id: string
  description: string
  opened_by: string
  opened_at: string
  guard_state: GuardStateValue
}

export interface ReconciliationResponse {
  rows: ReconciliationRow[]
  guards: GuardState[]
  restatements: RestatementEntry[]
  as_of: string
  open_issues: OpenIssueRow[]
  blocked_on: string[]
}

export interface OpenIssueResponse {
  issue_id: number
  metric_id: string
  opened_at: string
  opened_by: string
}

export interface CloseIssueResponse {
  issue_id: number
  closed_at: string
  closed_by: string
  guard_state: 'green'
}

function withParams(base: string, params: Record<string, string | number | undefined>): string {
  const qs = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== '') qs.set(k, String(v))
  }
  const s = qs.toString()
  return s ? `${base}?${s}` : base
}

export function listDefinitions(params: { q?: string; family?: string } = {}, signal?: AbortSignal): Promise<DefinitionsResponse> {
  return readJson<DefinitionsResponse>(withParams(DEFINITIONS_BASE, params), signal)
}

export function getDefinition(metricId: string, signal?: AbortSignal): Promise<DefinitionEntry> {
  return readJson<DefinitionEntry>(`${DEFINITIONS_BASE}/${encodeURIComponent(metricId)}`, signal)
}

export function getReconciliation(weeks = 8, signal?: AbortSignal): Promise<ReconciliationResponse> {
  return readJson<ReconciliationResponse>(withParams(`${DEFINITIONS_BASE}/reconciliation`, { weeks }), signal)
}

/** Server-side CSV URL (R2 / PUB-1) — the screen never assembles rows client-side. */
export function exportCsvUrl(params: { q?: string; family?: string } = {}): string {
  return withParams(`${DEFINITIONS_BASE}/export.csv`, params)
}

export function openIssue(metricId: string, description: string): Promise<OpenIssueResponse> {
  return apiPost<{ description: string }, OpenIssueResponse>(
    `${DEFINITIONS_BASE}/${encodeURIComponent(metricId)}/issues`,
    { description },
  )
}

/** 200 | 409 detail="guard is red — fix the owning system first" | 409 "issue already closed" */
export function closeIssue(issueId: number): Promise<CloseIssueResponse> {
  return apiPost<Record<string, never>, CloseIssueResponse>(`${DEFINITIONS_BASE}/issues/${issueId}/close`, {})
}
