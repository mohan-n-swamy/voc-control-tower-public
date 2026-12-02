import { apiFetch } from './client'

const SCORECARD_BASE = '/specialist-360/v1/scorecard'

export type ScopeKind = 'national' | 'city' | 'hubs'
export type Grain = 'hmo' | 'city' | 'national'
export type Duty = 'performance' | 'discipline' | 'learning'

export interface ScopeResponse {
  resolution: ScopeKind | 'none'
  scope_value: string | null
  scope_label: string
  city: string | null
  city_name: string | null
  hub_count: number | null
  hub_ids: number[]
  caller_specialist_id: number | null
  role_label: string | null
  coverage: Record<string, number | null>
  no_scope_message: string | null
}

export interface NamedFlag {
  hub: string | null
  hmo: string | null
  duty: Duty
  weeks_below: number | null
  ontime_unit: number | null
  ontime_city: number | null
}

export interface SentenceSlots {
  learning_state?: 'live' | 'blocked_pending_probe' | 'partial'
  variant: 'hmo_all_clear' | 'hmo_not_clear' | 'city' | 'national' | 'unresolved'
  period_type?: string | null
  hub_count?: number | null
  specialist_count?: number | null
  hematoma_count?: number | null
  painful_prick_count?: number | null
  painful_prick_people?: number | null
  painful_prick_repeated?: number | null
  violation_count?: number | null
  overdue_course_count?: number | null
  own_below_floor?: boolean | null
  own_vpp?: number | null
  own_orders?: number | null
  own_response_pct?: number | null
  team_vpp?: number | null
  team_orders?: number | null
  team_response_pct?: number | null
  flagged_specialist_name?: string | null
  flagged_hub?: string | null
  flagged_pricks_this_week?: number | null
  flagged_pricks_prior_week?: number | null
  flagged_segment?: string | null
  intervention_logged?: boolean | null
  duty_flagged?: string | null
  ontime_unit?: number | null
  ontime_city?: number | null
  city_name?: string | null
  hmo_team_count?: number | null
  teams_needing_action?: number | null
  named_flags?: NamedFlag[] | null
  occ_hub_count?: number | null
  occ_below_duties?: string[] | null
  no_hmo_athome_count?: number | null
  cities_total?: number | null
  cities_flagged?: number | null
  consecutive_weeks?: number | null
  flagged_team_total?: number | null
  city_share_city?: string | null
  city_share_of_flagged?: number | null
  data_to?: string | null
  is_provisional: boolean
  as_of: string | null
}

export type CellState =
  | 'ok'
  | 'needs_action'
  | 'watch'
  | 'zero'
  | 'low_n'
  | 'no_draws'
  | 'not_attributable'
  | 'blocked'
  | 'needs_live_wire'

export interface LegCell {
  metric_id: string
  value: number | null
  n_num: number | null
  n_den: number | null
  state: CellState
  peer_avg: number | null
  gap: number | null
  stream: string | null
}

export type RowKind =
  | 'you'
  | 'team'
  | 'city_avg'
  | 'gap'
  | 'lm_group'
  | 'hub'
  | 'occ_group'
  | 'no_hmo_empty'
  | 'city'
  | 'specialist'

export interface TableRow {
  row_kind: RowKind
  label: string
  definition_key: string
  unit_id: string | null
  legs: Record<string, LegCell>
  rank_in_city: string | null
  expandable: boolean
  children: TableRow[] | null
  actions: Array<'log_intervention' | 'request_trainer_visit'>
  meta: Record<string, unknown>
}

export interface PeriodEnvelope {
  grain: string
  since: string
  until: string
}

export interface InterventionItem {
  intervention_id: number
  specialist_id: number
  specialist_name: string | null
  occurred_on: string
  type: string
  remark: string | null
  logged_by: string
  source: string
}

export interface InterventionsBlock {
  state: 'live' | 'blocked'
  blocked_reason: string | null
  items: InterventionItem[]
}

export interface SummaryResponse {
  scope: ScopeResponse
  slots: SentenceSlots
  learning_state: 'live' | 'blocked_pending_probe' | 'partial'
  test_excluded: Record<string, number | null>
  duties_header: string[]
  interventions: InterventionsBlock | null
  as_of: string | null
  is_provisional: boolean
  period: PeriodEnvelope | null
}

export interface TableResponse {
  grain: Grain
  rows: TableRow[]
  rank_by: string | null
  learning_header_tag: string | null
  dv_columns_tag: string
  as_of: string | null
  is_provisional: boolean
  test_excluded: Record<string, number | null>
  period: PeriodEnvelope | null
}

export interface ScorecardQuery {
  scope: ScopeKind
  scope_value?: string | null
  period_type: 'week' | 'month' | 'custom'
  period_start: string
  period_end?: string | null
}

export interface TableQuery extends ScorecardQuery {
  grain: Grain
  rank_by?: Duty | null
  expand?: string | null
}

function qs(params: Record<string, string | number | null | undefined>): string {
  const out = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') out.set(key, String(value))
  })
  return out.toString()
}

export const scorecard = {
  scope: (signal?: AbortSignal) => apiFetch<ScopeResponse>(`${SCORECARD_BASE}/scope`, signal),
  summary: (q: ScorecardQuery, signal?: AbortSignal) =>
    apiFetch<SummaryResponse>(`${SCORECARD_BASE}/summary?${qs({ ...q })}`, signal),
  table: (q: TableQuery, signal?: AbortSignal) => apiFetch<TableResponse>(`${SCORECARD_BASE}/table?${qs({ ...q })}`, signal),
  exportUrl: (q: TableQuery) => `${SCORECARD_BASE}/export.csv?${qs({ ...q })}`,
}
