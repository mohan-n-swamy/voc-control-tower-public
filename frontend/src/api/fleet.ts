/**
 * V2-FLEET API client — typed wrappers over /specialist-360/v1/fleet/* (spec 217,
 * pack/V2-FLEET lld.md §1 + shared lld.md §3 envelope).
 *
 * Field names are VERBATIM from the pack; the screen never renames them.
 * Rules baked in here (C2):
 *   - a 503 is a typed NotBuilt state carrying the server's detail string; the client
 *     NEVER substitutes zero, a roster count or a cached value (R41)
 *   - a 403 is a typed Denied state carrying the server's detail string (scope not
 *     granted, or the joiner-list State-2 sentence) — rendered inline, never as empty data
 *   - null numeric fields pass through as null; nothing here coerces to 0
 *   - scope + period travel on every call (R34)
 */
import { AuthExpiredError } from './client'
import type { ScopeValue } from '../lib/v2shell'

export const FLEET_BASE = '/specialist-360/v1/fleet'

export type FleetChannel = 'at_home' | 'occ' | 'e_clinic' | 'not_yet_split'
export type SplitState = 'channel_not_yet_split' | null

export interface FleetPeriod {
  type: 'iso_week' | 'calendar_month'
  label: string
  window_start: string
  window_end: string
  provisional: boolean
}

export interface FleetEnvelope {
  as_of: string | null
  provisional: boolean
  scope: { kind: 'national' | 'city' | 'hubs'; city_code?: string; hub_ids?: number[] }
  scope_label: string
  period: FleetPeriod
  test_excluded: { specialist: number | null; hubs: number | null }
}

export interface FleetActiveRow {
  channel: FleetChannel
  active_n: number | null
  split_state: SplitState
}

export interface FleetSeriesPoint {
  period_label: string
  period: string
  at_home_n: number
  occ_n: number
  e_clinic_n: number | null
  not_yet_split_n: number
  total_n: number
}

export interface FleetActiveResponse extends FleetEnvelope {
  rows: FleetActiveRow[]
  total_active_n: number
  rostered_idle_n: number
  rostered_idle_note: string
  series: FleetSeriesPoint[]
  denominator_definition: string
}

export interface FleetJoinersRow {
  channel: FleetChannel
  joiners_n: number | null
  split_state: SplitState
}

export interface FleetJoinersResponse extends FleetEnvelope {
  total_n: number
  rows: FleetJoinersRow[]
  certified_before_first_draw: { n: number | null; of: number | null }
  rule_note: string
}

export type CoverageLineCode = 'post_induction_refresher' | 'paediatric' | 'difficult_vein' | 'geriatric' | 'refresher'

export interface CoverageLine {
  line_code: CoverageLineCode
  grain: 'calendar_month' | 'iso_week'
  collection_mode: 'at_home' | 'occ' | null
  cohort_type: string | null
  certified_mple_pct: number | null
  certified_mple_num: number | null
  certified_mple_den: number | null
  certified_offline_pct: number | null
  certified_offline_num: number | null
  certified_offline_den: number | null
  in_one_stream_only_n: number | null
  drew_in_period_n: number
  rostered_idle_n: number
  wire_note: string | null
}

export interface FleetCoverageResponse extends FleetEnvelope {
  lines: CoverageLine[]
  denominator_definition: string
  not_wired_note: string
  validity_note: string
}

export interface JoinerListRow {
  specialist_id: number
  emp_id: string | null
  name: string | null
  hub: string | null
  city: string | null
  channel: FleetChannel
  hr_doaj: string | null
  first_draw_on: string | null
  certified: 'yes' | 'no'
  certified_on: string | null
  stream: 'mple' | 'offline' | null
}

export interface JoinerListResponse extends FleetEnvelope {
  rows: JoinerListRow[]
  n: number
  source_note: string
}

export type AgeSegment = 'paediatric' | 'adult' | 'geriatric' | 'not_recorded'

export interface AgeCohortRow {
  cohort: AgeSegment
  active_n: number
  orders_n: number
  share_pct: number | null
}

export interface FleetAgeCohortResponse extends FleetEnvelope {
  rows: AgeCohortRow[]
  total_active_n: number
  segment_note: string
}

/** 503 — the fact table (or its build run) is not there. Render the detail, never a number. */
export class NotBuiltError extends Error {
  constructor(public readonly detail: string) {
    super(detail)
    this.name = 'NotBuiltError'
  }
}

/** 403 — tier or scope refused. Render the detail inline; the rest of the screen stays. */
export class DeniedError extends Error {
  constructor(public readonly detail: string) {
    super(detail)
    this.name = 'DeniedError'
  }
}

export interface FleetQuery {
  scope: ScopeValue
  scopeValue: string | null
  period: string
}

export function fleetParams(q: FleetQuery): string {
  const p = new URLSearchParams({ scope: q.scope, period: q.period })
  if (q.scope === 'city' && q.scopeValue) p.set('scope_value', q.scopeValue)
  return p.toString()
}

async function detailOf(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown }
    if (typeof body.detail === 'string') return body.detail
    if (body.detail && typeof body.detail === 'object' && 'message' in body.detail) {
      return String((body.detail as { message: unknown }).message)
    }
    return JSON.stringify(body.detail ?? body)
  } catch {
    return `HTTP ${res.status}`
  }
}

/** Same auth contract as api/client.ts apiFetchOnce, plus typed 503/403 so the
 *  screen can show the server's own sentence instead of a generic error. */
async function fleetFetch<T>(path: string, signal?: AbortSignal): Promise<T> {
  const url = `${FLEET_BASE}${path}`
  const headers: Record<string, string> = { Accept: 'application/json' }
  const devKey = import.meta.env.DEV ? (import.meta.env.VITE_INTERNAL_KEY as string | undefined) : undefined
  if (devKey) headers['X-Internal-Key'] = devKey
  const res = await fetch(url, { headers, signal, redirect: 'manual', credentials: 'same-origin' })
  if (res.type === 'opaqueredirect' || res.status === 401) throw new AuthExpiredError(url)
  if (res.status === 503) throw new NotBuiltError(await detailOf(res))
  if (res.status === 403) throw new DeniedError(await detailOf(res))
  if (!res.ok) throw new Error(`API ${res.status}: ${url} — ${await detailOf(res)}`)
  return (await res.json()) as T
}

export function fetchFleetActive(q: FleetQuery, signal?: AbortSignal): Promise<FleetActiveResponse> {
  return fleetFetch<FleetActiveResponse>(`/active?${fleetParams(q)}`, signal)
}

export interface FleetActiveRowsQuery extends FleetQuery {
  channel: FleetChannel | null
}

export interface FleetActiveRowsResponse extends FleetEnvelope {
  available: boolean
  channel: FleetChannel | null
  n: number
  rows: {
    specialist_id: number
    emp_id: string | null
    name: string | null
    hub: string | null
    city: string | null
    channel: FleetChannel
  }[]
}

function activeRowsParams(q: FleetActiveRowsQuery): string {
  const p = new URLSearchParams(fleetParams(q))
  if (q.channel) p.set('channel', q.channel)
  return p.toString()
}

export function fleetActiveRowsHref(q: FleetActiveRowsQuery): string {
  return `#rows/fleet-active/${encodeURIComponent(activeRowsParams(q))}`
}

export function fetchFleetActiveRows(q: FleetActiveRowsQuery, signal?: AbortSignal): Promise<FleetActiveRowsResponse> {
  return fleetFetch<FleetActiveRowsResponse>(`/active/rows?${activeRowsParams(q)}`, signal)
}

export function fetchFleetJoiners(q: FleetQuery, signal?: AbortSignal): Promise<FleetJoinersResponse> {
  return fleetFetch<FleetJoinersResponse>(`/joiners?${fleetParams(q)}`, signal)
}

export function fetchFleetCoverage(q: FleetQuery, signal?: AbortSignal): Promise<FleetCoverageResponse> {
  return fleetFetch<FleetCoverageResponse>(`/coverage?${fleetParams(q)}`, signal)
}

export function fetchJoinerList(q: FleetQuery, signal?: AbortSignal): Promise<JoinerListResponse> {
  return fleetFetch<JoinerListResponse>(`/joiner-list?${fleetParams(q)}`, signal)
}

export function fetchAgeCohort(q: FleetQuery, signal?: AbortSignal): Promise<FleetAgeCohortResponse> {
  return fleetFetch<FleetAgeCohortResponse>(`/age-cohort?${fleetParams(q)}`, signal)
}

export type BlockExport = 'active' | 'joiners' | 'coverage' | 'age_cohort'

export function blockCsvUrl(what: BlockExport, q: FleetQuery): string {
  return `${FLEET_BASE}/export.csv?what=${what}&${fleetParams(q)}`
}

export function joinerListCsvUrl(q: FleetQuery): string {
  return `${FLEET_BASE}/joiner-list/export.csv?${fleetParams(q)}`
}

/** The gated export: a HEAD-less GET so a 403 can be shown inline (State 2) instead of a
 *  browser error page. On 200 the CSV is handed to the browser as a download. */
export async function downloadJoinerListCsv(q: FleetQuery): Promise<void> {
  const url = joinerListCsvUrl(q)
  const res = await fetch(url, { credentials: 'same-origin', redirect: 'manual' })
  if (res.type === 'opaqueredirect' || res.status === 401) throw new AuthExpiredError(url)
  if (res.status === 403) throw new DeniedError(await detailOf(res))
  if (res.status === 503) throw new NotBuiltError(await detailOf(res))
  if (!res.ok) throw new Error(`API ${res.status}: ${url}`)
  const blob = await res.blob()
  const cd = res.headers.get('Content-Disposition') || ''
  const name = /filename="([^"]+)"/.exec(cd)?.[1] ?? 'joiner-list.csv'
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(a.href)
}


export interface FleetCoverageRowsQuery extends FleetQuery {
  line: CoverageLineCode
  collectionMode: 'at_home' | 'occ' | null
  stream: 'mple' | 'offline'
  side: 'numerator' | 'denominator'
}

export interface FleetCoverageRowsResponse {
  available: boolean
  line: CoverageLineCode
  collection_mode: 'at_home' | 'occ' | null
  stream: 'mple' | 'offline'
  side: 'numerator' | 'denominator'
  n: number
  rows: {
    specialist_id: number
    emp_id: string | null
    name: string | null
    hub: string | null
    city: string | null
    channel: string | null
    stream: 'mple' | 'offline'
    ladder_level: string | null
    result: string | null
    completed_at: string | null
    attended_on: string | null
    valid_until: string | null
  }[]
}

export function fleetCoverageRowsParams(q: FleetCoverageRowsQuery): string {
  const p = new URLSearchParams(fleetParams(q))
  p.set('line', q.line)
  p.set('stream', q.stream)
  p.set('side', q.side)
  if (q.collectionMode) p.set('collection_mode', q.collectionMode)
  return p.toString()
}

export function fleetCoverageRowsHref(q: FleetCoverageRowsQuery): string {
  return `#rows/fleet-coverage/${encodeURIComponent(fleetCoverageRowsParams(q))}`
}

export function fetchFleetCoverageRows(q: FleetCoverageRowsQuery, signal?: AbortSignal): Promise<FleetCoverageRowsResponse> {
  return fleetFetch<FleetCoverageRowsResponse>(`/coverage/rows?${fleetCoverageRowsParams(q)}`, signal)
}
