import { createContext, useContext } from 'react'
import { apiFetch } from '../api/client'

export type ScopeValue = 'national' | 'city' | 'hubs'

export interface ScopeOption {
  value: ScopeValue
  label: string
  state: 3210 | 3220 | 3230 | 3240 | 3250 | 3260 | 3270
  hub_count?: number | null
  disabled_reason: string | null
}

export interface ShellContext {
  identity: { email: string; name: string | null; role_label: string | null; specialist_id: number | null; tier?: string | null } | null
  scope: { options: ScopeOption[]; resolution: 'national' | 'city' | 'hubs' | 'none'; default: ScopeValue | null; city: string | null }
  landing: { route: string; scope: ScopeValue | null }
  no_scope_message: string | null
}

export interface AsOf {
  as_of: string | null
  build_run_state: 3110 | 3120 | 3130 | 3140
  run_id: string | null
  degraded: boolean
  unavailable?: boolean
  blocked_on?: string[]
}

export async function loadShellContext(): Promise<ShellContext> {
  return apiFetch<ShellContext>('/v1/people/shell/context')
}

export async function loadAsOf(): Promise<AsOf> {
  try {
    return await apiFetch<AsOf>('/v1/people/shell/as-of')
  } catch {
    return {
      as_of: null,
      build_run_state: 3120,
      run_id: null,
      degraded: false,
      unavailable: true,
      blocked_on: ['specialist_wbr.build_run'],
    }
  }
}

export function readScopeHash(fallback: ScopeValue | null): ScopeValue | null {
  const match = location.hash.match(/[?&]scope=(national|city|hubs)\b/)
  return (match ? match[1] : fallback) as ScopeValue | null
}

/** Personal scopes are optional filters; missing assignments fall back to nationwide reads. */
export function resolveShellScope(shell: ShellContext | null): ScopeValue {
  const requested = readScopeHash('national')
  if (requested === 'national') return 'national'
  const option = shell?.scope.options.find(item => item.value === requested)
  if (!option || option.disabled_reason || option.state !== 3220) return 'national'
  if (requested === 'city' && !shell?.scope.city) return 'national'
  if (requested === 'hubs' && (!shell?.identity?.specialist_id || !option.hub_count)) return 'national'
  return requested ?? 'national'
}

/**
 * Shell scope value → the API/drill scope grammar (`national` | `{city_code}` |
 * `hmo:{specialist_id}`), which the v2 endpoints parse identically (routes/rows.py
 * _parse_params, routes/heatmap.py _where_sql, routes/effect.py _scope). Returns
 * null when the chosen scope has no value yet — the caller states that rather than
 * silently falling back to national.
 */
export function apiScopeValue(scope: ScopeValue | null, city: string | null, specialistId: number | null): string | null {
  if (scope === 'city') return city ?? null
  if (scope === 'hubs') return specialistId != null ? `hmo:${specialistId}` : null
  if (scope === 'national') return 'national'
  return null
}

export function writeScopeHash(scope: ScopeValue): void {
  const cleaned = location.hash.replace(/^#/, '')
  const separator = cleaned.indexOf('?')
  const head = separator < 0 ? cleaned : cleaned.slice(0, separator)
  const params = new URLSearchParams(separator < 0 ? '' : cleaned.slice(separator + 1))
  params.set('scope', scope)
  location.hash = `#${head || 'visit'}?${params}`
}

export const V2ShellCtx = createContext<{ shell: ShellContext | null; asOf: AsOf | null; scope: ScopeValue | null }>({
  shell: null,
  asOf: null,
  scope: null,
})

export const useV2Shell = () => useContext(V2ShellCtx)

/** G-9 ladder (decisions-G9-R6-R49-LOCKED.md). Mirrors src/shared/auth_gate.py TIER_ORDER. */
export const TIER_RANK: Record<string, number> = {
  org_viewer: 0,
  trainer: 5,
  voc_agent: 10,
  stakeholder: 10,
  hmo: 12,
  logistic_manager: 14,
  city_head: 16,
  training_team: 18,
  rbac_admin: 20,
}
export const rankOf = (tier: string | null | undefined): number => TIER_RANK[tier ?? ''] ?? 0
