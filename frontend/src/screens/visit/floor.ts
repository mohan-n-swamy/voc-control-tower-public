// floor.ts — the R2/R3/R20 floor for V2-VISIT (pack C12): PNG twin, CSV twin
// link, "→ N rows" drill into V2-RAW, and column definitions into V2-DEFS.
//
// Routes follow lld.md §5.1 (`#rows`, `#definitions/{metric_id}`) — the pack's
// C12 draft used `#raw?` / `#defs?`, which lld §5.1 corrects (R-3). Every drill
// goes through rawRowsHref so lib/drill.ts can replace it in one place when it lands.
import { ApiPostError } from '../../api/client'
import { downloadElementAsPng } from '../../lib/export-utils'
import type { Scope } from '../../api/visit'

export type VisitTab = 'due' | 'bottom' | 'requests'

export const TAB_LABEL: Record<VisitTab, string> = { due: 'Due', bottom: 'Bottom 10%', requests: 'Requests' }

// Metric ids locked in the lld header. Due-sentence slots drill by slot id until
// the R43 registry lands — no invented registry keys.
export type VisitMetricId =
  | 'hub-rank-position' | 'hub-bottom-x-pct' | 'hub-specialist-contribution'
  | 'vpp-per-1000' | 'mpp-per-1000' | 'hematoma-per-1000'
  | 'places-needing-visit' | 'recerts-due' | 'never-certified'
  | 'hubs-no-session-6mo' | 'pending-requests' | 'nearest-place' | 'nearest-due-count'
  | 'last-in-person-session' | 'trainer-request'

export interface RawFilter {
  metric: VisitMetricId | string
  side: 'num' | 'den'
  scope: string
  since?: string
  until?: string
  place_id?: number | string
  specialist_id?: number | string
  course?: string
  due_state?: string
  state_code?: number | string
}

export function scopeLabel(scope: Scope | string): string {
  if (typeof scope === 'string') return scope
  if (scope.kind === 'city') return scope.city_code ?? 'city'
  return scope.kind
}

export function visitPngFilename(tab: VisitTab, scope: Scope | string, asOf: string | null): string {
  const stamp = (asOf ?? 'no-build').slice(0, 19).replace(/:/g, '')
  return `visit-${tab}-${scopeLabel(scope)}-${stamp}.png`
}

/** Footer text the PNG carries (R2): scope · as-of · provisional · tab name. */
export function pngFooterText(tab: VisitTab, scope: Scope | string, asOf: string | null, provisional: boolean): string {
  return `scope ${scopeLabel(scope)} · as of ${asOf ?? '—'} · ${provisional ? 'provisional' : 'settled'} · ${TAB_LABEL[tab]}`
}

/** Snapshot the tab root. The footer strip is a child of `el` marked
 *  `data-png-footer`; it is shown for the capture and hidden again after, so the
 *  footer rides inside the one PNG path (downloadElementAsPng) — no fork. */
export async function exportVisitPng(
  el: HTMLElement, tab: VisitTab, scope: Scope | string, asOf: string | null, provisional: boolean,
): Promise<void> {
  const footer = el.querySelector<HTMLElement>('[data-png-footer]')
  if (footer) {
    footer.textContent = pngFooterText(tab, scope, asOf, provisional)
    footer.hidden = false
  }
  try {
    await downloadElementAsPng(el, visitPngFilename(tab, scope, asOf), { asOf, footer: false })
  } finally {
    if (footer) footer.hidden = true
  }
}

/** INV-1: every "→ N rows" opens V2-RAW with the filter set carried verbatim. */
export function rawRowsHref(filter: RawFilter): string {
  const sp = new URLSearchParams()
  for (const [k, v] of Object.entries(filter)) if (v !== undefined && v !== null && v !== '') sp.set(k, String(v))
  return `#rows?${sp.toString()}`
}

export function defHref(metricId: VisitMetricId | string): string {
  return `#definitions/${encodeURIComponent(metricId)}`
}

/** Hand-offs to V2-LOG (R65): links only, V2-LOG owns the write. */
export const startSessionHref = (placeId: number) => `#log?place=${placeId}&mode=field`
export const logInterventionHref = (specialistId: number) => `#log?specialist=${specialistId}&prefill=1`

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'Asia/Kolkata' }).format(d)
}

export function fmtAsOfIst(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata' }).format(d)
}

export const fmtNum = (v: number | null | undefined, digits = 1): string =>
  v === null || v === undefined ? '—' : v.toFixed(digits)
export const fmtPct = (v: number | null | undefined): string =>
  v === null || v === undefined ? '—' : `${Math.round(v * 100)}%`

/** Mutation errors surface verbatim with their status (403 / 409 / 422). */
export function errorText(e: unknown): string {
  if (e instanceof ApiPostError) return `${e.status}: ${e.message}`
  return String((e as Error)?.message ?? e)
}
