/**
 * Raw-rows API client — typed wrappers over /specialist-360/v1/rows (spec 217 V2-RAW,
 * slice lld §1–§2). Wire shape = snake_case, field names VERBATIM from lld §2;
 * do not rename here or in screens.
 *
 * PII on this wire: `patient_number_masked` only. No unmasked patient contact
 * field exists in these types, on purpose (GOV-2).
 */
import { useEffect, useState } from 'react'
import { apiFetch, apiPost } from './client'
import type { DrillContext } from '../lib/drill'

/** Same-origin base. Prod nginx routes /specialist-360/* → specialist_360_api (:8006). */
export const SPECIALIST_360_BASE = '/specialist-360'
export const ROWS_BASE = `${SPECIALIST_360_BASE}/v1/rows`

export type Side = 'numerator' | 'denominator'
export type ExportPurpose = 'capacity review' | 'grievance' | 'audit'
export const EXPORT_PURPOSES: readonly ExportPurpose[] = ['capacity review', 'grievance', 'audit']

export interface RowContext {
  metric_id: string
  metric_label: string
  definition_url: string
  side: Side
  scope: string
  scope_label: string
  period_type: string
  period_start: string
  period_end: string | null
  period_label: string
  filters_applied: Record<string, string>
  saved_filter: string | null
  is_provisional: boolean
  as_of: string | null
  test_excluded: { specialist: number; hubs: number }
  sentence_slots: Record<string, unknown>
  numerator_n: number
  denominator_n: number
}

export interface EnrichedRow {
  request_id: string
  alnum_request_id: string | null
  created_at: string
  completed_at: string | null
  e_date: string
  specialist_id: number
  emp_id: string | null
  name: string
  tenure_months: number | null
  doj: string | null
  hub_id: number | null
  hub_name: string | null
  city: string | null
  channel: string | null
  collection_type: string | null
  hmo_name: string | null
  hmo_emp_id: string | null
  area_manager_name: string | null
  area_manager_emp_id: string | null
  nps: number | null
  needle_prick_experience: string | null
  prick_count: string | null
  is_painful: boolean
  is_mpp: boolean
  nps_lte3: boolean
  is_hematoma: boolean | null
  feedback_comment: string | null
  patient_age: number | null
  patient_age_min: number | null
  patient_age_max: number | null
  age_segment: string | null
  is_paediatric: boolean | null
  is_geriatric: boolean | null
  grooming_violation_count: number
  penalty_issue_type: string | null
  voc_case_id: number | null
  case_status: string | null
  cohort_name: string | null
  wave: string | null
  trained_at: string | null
  in_cohort_at_event_time: boolean | null
  patient_number_masked: string | null
  row_state_code: number
  row_state_alias: string
}

export interface SavedFilter {
  key: string
  label: string
  wire_state: 'live' | 'needs_live_wire'
  reason: string | null
}

export interface DegradedInfo {
  state_code: number
  state_alias: string
  message: string
  partitions: string[]
}

export interface RowsResponse {
  context: RowContext
  rows: EnrichedRow[]
  total_rows: number
  page: number
  page_size: number
  saved_filters: SavedFilter[]
  degraded: DegradedInfo | null
  superseded_note: string | null
  inactive_note: string | null
}

/** GET /v1/draw/{request_id} — existing endpoint (routes/draw.py), consumed by the row expansion. */
export interface DrawDrillDown {
  request_id: string
  specialist_id: number | null
  patient_name: string | null
  /** Masked server-side by mask_pii_for_tier; never unmasked on this wire. */
  patient_number: string | null
  scheduled_at: string | null
  arrived_time: string | null
  vpp_pain_flag: boolean | null
  vpp_scale_value: number | null
  nps_score: number | null
  nps_comment: string | null
  voc_complaint_count: number
  specialist_name: string | null
  specialist_hub: string | null
}

export interface RowsQuery extends DrillContext {
  q?: string
  sort?: string
  page?: number
  page_size?: number
  include_superseded?: boolean
}

function baseParams(ctx: RowsQuery): URLSearchParams {
  const p = new URLSearchParams()
  p.set('metric_id', ctx.metric_id)
  p.set('side', ctx.side)
  p.set('scope', ctx.scope)
  p.set('period_type', ctx.period_type)
  p.set('period_start', ctx.period_start)
  if (ctx.period_end) p.set('period_end', ctx.period_end)
  if (ctx.period_days) p.set('period_days', String(ctx.period_days))
  if (ctx.rate) p.set('rate', ctx.rate)
  if (ctx.saved_filter) p.set('saved_filter', ctx.saved_filter)
  const filters = Object.entries(ctx.filters)
    .filter(([, v]) => v !== '')
    .map(([k, v]) => `${k}=${v}`)
    .join(';')
  if (filters) p.set('filters', filters)
  if (ctx.q) p.set('q', ctx.q)
  if (ctx.sort) p.set('sort', ctx.sort)
  if (ctx.include_superseded) p.set('include_superseded', '1')
  return p
}

export function rowsListUrl(ctx: RowsQuery): string {
  const p = baseParams(ctx)
  p.set('page', String(ctx.page ?? 1))
  p.set('page_size', String(ctx.page_size ?? 50))
  return `${ROWS_BASE}?${p.toString()}`
}

export type SelectedRow = Pick<EnrichedRow, 'request_id' | 'specialist_id'>
export function rowKey(row: SelectedRow): string { return JSON.stringify([row.request_id, row.specialist_id]) }

/** Export only this page, or its selected rows; preserve purpose and filter context. */
export function rowsCsvUrl(ctx: RowsQuery, purpose: ExportPurpose, selected: SelectedRow[] = []): string {
  const p = baseParams(ctx)
  p.set('page', String(ctx.page ?? 1))
  p.set('page_size', String(ctx.page_size ?? 50))
  if (selected.length) p.set('selected_rows', JSON.stringify(selected))
  p.set('purpose', purpose)
  return `${ROWS_BASE}/export.csv?${p.toString()}`
}

export function drawUrl(requestId: string): string {
  return `${SPECIALIST_360_BASE}/v1/draw/${encodeURIComponent(requestId)}`
}

export interface PngExportLog {
  kind: 'png'
  purpose: ExportPurpose
  metric_id: string
  side: Side
  scope: string
  period_label: string
  filters: string
}

/** The client-rendered PNG has no server byte stream; it is logged here with purpose. */
export function logPngExport(body: PngExportLog): Promise<{ ok: boolean }> {
  return apiPost<PngExportLog, { ok: boolean }>(`${ROWS_BASE}/export-log`, body)
}

export interface RowsError {
  status: number | null
  message: string
  /** Server `detail` when readable: the STOP string, needs_live_wire reason, 422 field. */
  detail: string | null
  reason: string | null
}

async function readDetail(url: string): Promise<{ detail: string | null; reason: string | null }> {
  try {
    const res = await fetch(url, { headers: { Accept: 'application/json' }, redirect: 'manual', credentials: 'same-origin' })
    const body = (await res.json()) as { detail?: unknown }
    const d = body?.detail
    if (typeof d === 'string') return { detail: d, reason: null }
    if (d && typeof d === 'object') {
      const o = d as { message?: string; reason?: string; blocked_on?: string[] }
      const blocked = o.blocked_on?.length ? ` (blocked on ${o.blocked_on.join(', ')})` : ''
      return { detail: `${o.message ?? JSON.stringify(d)}${blocked}`, reason: o.reason ?? null }
    }
  } catch {
    /* status-only error below */
  }
  return { detail: null, reason: null }
}

export interface RowsState {
  data: RowsResponse | null
  loading: boolean
  error: RowsError | null
  savedFilters: SavedFilter[]
}

/** Fetch the rows payload; on a non-2xx read the server detail so the screen can
 *  render the STOP / needs_live_wire / 422 reason verbatim instead of a bare status. */
export function useRows(url: string | null): RowsState {
  const [state, setState] = useState<RowsState & { url: string | null }>({ url: null, data: null, loading: !!url, error: null, savedFilters: [] })
  useEffect(() => {
    if (!url) {
      setState(prev => ({ ...prev, url, data: null, loading: false, error: null }))
      return
    }
    let alive = true
    const ac = new AbortController()
    setState(prev => ({ ...prev, url, data: null, loading: true, error: null }))
    apiFetch<RowsResponse>(url, ac.signal)
      .then(data => {
        if (alive) setState({ url, data, loading: false, error: null, savedFilters: data.saved_filters })
      })
      .catch(async (err: unknown) => {
        if ((err as { name?: string })?.name === 'AbortError') return
        const message = String((err as Error)?.message ?? err)
        const m = /API (\d{3})/.exec(message)
        const status = m ? Number(m[1]) : null
        const extra = status ? await readDetail(url) : { detail: null, reason: null }
        if (alive) setState(prev => ({ ...prev, url, data: null, loading: false, error: { status, message, ...extra } }))
      })
    return () => {
      alive = false
      ac.abort()
    }
  }, [url])
  return state.url === url ? state : { data: null, loading: !!url, error: null, savedFilters: state.savedFilters }
}
