/**
 * V2-EFFECT API client — typed wrappers over /v1/effect/* (specs/217-specialist-360-v2/
 * pack/V2-EFFECT/lld.md §1–§2). Wire shape = snake_case, field names VERBATIM.
 *
 * Auth / DEV key / redirects: delegated to frontend/src/api/client.ts (apiFetch,
 * apiPost, apiDownload). Prod nginx routes /specialist-360/* → specialist_360_api (:8006).
 *
 * Read + export only. The only POST is the GOV-1 audit row for a client-side PNG.
 */
import { apiPost } from './client'

export const EFFECT_BASE = '/specialist-360/v1/effect'

// --------------------------------------------------------------------------- #
// Vocabularies (E1a codes are integers on the wire; labels are display aliases)
// --------------------------------------------------------------------------- #

export type CohortTypeCode =
  | 'hematoma'
  | 'painful_prick_vpp'
  | 'paediatric'
  | 'difficult_vein'
  | 'geriatric'
  | 'post_induction_refresher'
  | 'dv_watchlist_automation'

export type PopulationId = 'overall' | 'cohort' | 'not_in_cohort'

/** Tab order from design/V2-EFFECT.html (tabList). */
export const COHORT_TABS: ReadonlyArray<{ code: CohortTypeCode; label: string }> = [
  { code: 'hematoma', label: 'Hematoma' },
  { code: 'painful_prick_vpp', label: 'Painful prick' },
  { code: 'paediatric', label: 'Pediatric' },
  { code: 'difficult_vein', label: 'Difficult vein' },
  { code: 'geriatric', label: 'Geriatric' },
  { code: 'post_induction_refresher', label: 'Refresher' },
  { code: 'dv_watchlist_automation', label: 'DV watchlist automation' },
]

// --------------------------------------------------------------------------- #
// Shared envelope (shared lld §3)
// --------------------------------------------------------------------------- #

export interface ScopeInfo {
  kind: 'national' | 'city' | 'hmo'
  city_code: string | null
  hub_ids: number[] | null
  hmo_specialist_id: number | null
}

export interface TestExcluded {
  specialist: number | null
  hubs: number | null
}

export interface Envelope {
  as_of: string | null
  provisional: boolean
  scope: ScopeInfo
  test_excluded: TestExcluded
  period?: { grain: string; since: string; until: string } | null
  wire_state?: Record<string, string> | null
}

// --------------------------------------------------------------------------- #
// GET /verdict (lld §2)
// --------------------------------------------------------------------------- #

export interface SentenceSlots {
  scope_label: string
  cohort_type_label: string
  wave_no: number | null
  cohort_n: number | null
  cohort_before_rate: number | null
  cohort_after_rate: number | null
  recurrence_k: number | null
  recurrence_n: number | null
  overall_before_rate: number | null
  overall_after_rate: number | null
  never_trained_n: number | null
  never_trained_before_rate: number | null
  never_trained_after_rate: number | null
  comparator_n: number | null
  comparator_before_rate: number | null
  comparator_after_rate: number | null
  floor_state: 'ok' | 'n_too_low' | 'awaiting_outcome' | 'no_wave'
  city_member_n: number | null
  window_weeks: number
  period_label: string
}

export interface PopulationRow {
  population: PopulationId
  label: string
  n_specialists: number | null
  before_rate_per_1000: number | null
  after_rate_per_1000: number | null
  change_pct: number | null
  before_numerator: number | null
  before_denominator: number | null
  after_numerator: number | null
  after_denominator: number | null
  floor_state: 'ok' | 'n_too_low' | 'awaiting_outcome' | 'no_comparator'
  change_band: 'improved' | 'worsened' | 'flat' | 'suppressed'
  drill_before: string | null
  drill_after: string | null
}

export interface RecurrenceStat {
  k: number | null
  n: number | null
  pct: number | null
  floor_state: 'ok' | 'n_too_low' | 'awaiting_outcome'
}

export interface ComparatorMeta {
  kind: 'natural' | 'none'
  rule: string
  note: string
}

export interface SiblingWave {
  wave_id: number
  wave_no: number
  state_code: number
  trained_on: string | null
}

export interface EffectVerdictResponse extends Envelope {
  cohort_type: CohortTypeCode
  wave_id: number | null
  wave_no: number | null
  wave_state_code: number | null
  trained_on: string | null
  window_weeks: number
  window_label: string
  attribution_line: string
  limitation_line: string
  sentence_slots: SentenceSlots
  populations: PopulationRow[]
  recurrence: RecurrenceStat
  comparator: ComparatorMeta
  metric_id: string
  sibling_wave_ids: number[]
  sibling_waves: SiblingWave[]
  /** R-6 LOCKED — late joiners stay in the cohort, leave the measurement; count stated. */
  late_joiners_excluded_n: number | null
  degraded: { reason: string } | null
}

// --------------------------------------------------------------------------- #
// GET /population/rows
// --------------------------------------------------------------------------- #

export interface EffectMemberRow {
  specialist_id: number
  emp_id: string | null
  name: string | null
  hub_name: string | null
  city_code: string | null
  member_state_code: number | null
  baseline_rate: number | null
  baseline_n: number | null
  outcome_rate: number | null
  outcome_n: number | null
  recurred: boolean | null
  had_any_intervention_in_window: boolean
  nomination_source: string | null
  late_joiner_excluded: boolean
}

/** NOM-1 hand-off to V2-WAVES. Keys are exactly these four (R36 — nothing else). */
export interface Nom1Payload {
  cohort_type: string
  source_wave_id: number | null
  specialist_ids: number[]
  selection_rule: string
}

export interface EffectPopulationRows extends Envelope {
  population: PopulationId
  total: number
  rows: EffectMemberRow[]
  next_cursor: string | null
  nom1_payload: Nom1Payload | null
}

// --------------------------------------------------------------------------- #
// GET /waterfall · /induction · /dv-automation · /hmo-ranked
// --------------------------------------------------------------------------- #

export interface WaterfallSegment {
  population: PopulationId
  contribution_to_overall_delta: number | null
  before_share_pct: number | null
  after_share_pct: number | null
  floor_state: 'ok' | 'n_too_low' | 'suppressed'
}

export interface EffectWaterfallResponse extends Envelope {
  segments: WaterfallSegment[]
  caption: string
}

export interface InductionCell {
  joining_month: string
  months_since_joining: 1 | 2 | 3
  rate_per_1000: number | null
  n: number | null
  provisional: boolean
  floor_state: 'ok' | 'n_too_low' | 'provisional_empty'
}

export interface EffectInductionResponse extends Envelope {
  certified_filter: 'all' | 'yes' | 'no'
  stream_note: string
  cells: InductionCell[]
  joining_months: string[]
  metric_id: 'induction-cohort-curve'
}

export interface DvWindowRates {
  pre_30d: number | null
  post_30d: number | null
  post_31_60d: number | null
}

export interface DvRow {
  population: 'known' | 'new' | 'overall'
  counts: DvWindowRates
}

export interface EffectDvAutomationResponse extends Envelope {
  rows: DvRow[]
  sentence_slots: Partial<DvSentenceSlots>
  locked_mock_ok: false
  blocked_on: string[]
}

export interface DvSentenceSlots {
  known_pre: number | null
  known_post30: number | null
  known_post60: number | null
  new_pre: number | null
  new_post30: number | null
  new_post60: number | null
  overall_pre: number | null
  overall_post30: number | null
  overall_post60: number | null
}

export interface HmoRankedRow {
  city: string | null
  hmo_specialist_id: number | null
  hmo_name: string | null
  completed_orders: number
  performance: number | null
  performance_ci_lower: number | null
  discipline: number | null
  learning: number | null
  gap: number | null
  floor_state: 'ok' | 'n_too_low'
}

export interface EffectHmoRankedResponse extends Envelope {
  duty_columns: string[]
  rows: HmoRankedRow[]
  learning_state: 'live' | 'blocked_pending_probe' | 'not_attributable'
  sort_note: string
  blocked_on: string[]
}

// --------------------------------------------------------------------------- #
// URL builders (useApi takes a URL) + the one POST
// --------------------------------------------------------------------------- #

export interface EffectFilters {
  scope: string
  cohort_type: CohortTypeCode
  wave_id: number | null
  window_weeks: number
}

function qs(params: Record<string, string | number | null | undefined>): string {
  const u = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v === null || v === undefined || v === '') continue
    u.set(k, String(v))
  }
  return u.toString()
}

export function verdictUrl(f: EffectFilters): string {
  return `${EFFECT_BASE}/verdict?${qs({ scope: f.scope, cohort_type: f.cohort_type, wave_id: f.wave_id, window_weeks: f.window_weeks })}`
}

export function populationRowsUrl(f: EffectFilters, population: PopulationId, limit = 500): string {
  return `${EFFECT_BASE}/population/rows?${qs({ scope: f.scope, cohort_type: f.cohort_type, wave_id: f.wave_id, window_weeks: f.window_weeks, population, limit })}`
}

export function waterfallUrl(f: EffectFilters): string {
  return `${EFFECT_BASE}/waterfall?${qs({ scope: f.scope, cohort_type: f.cohort_type, wave_id: f.wave_id, window_weeks: f.window_weeks })}`
}

export function inductionUrl(scope: string, certified_filter: 'all' | 'yes' | 'no'): string {
  return `${EFFECT_BASE}/induction?${qs({ scope, certified_filter })}`
}

export function dvAutomationUrl(scope: string): string {
  return `${EFFECT_BASE}/dv-automation?${qs({ scope })}`
}

export function hmoRankedUrl(scope: string, period_type: 'week' | 'month' = 'week'): string {
  return `${EFFECT_BASE}/hmo-ranked?${qs({ scope, period_type })}`
}

export type ExportView = 'verdict' | 'population' | 'induction' | 'dv_automation' | 'hmo_ranked'

export function exportCsvUrl(view: ExportView, params: Record<string, string | number | null | undefined>): string {
  return `${EFFECT_BASE}/export.csv?${qs({ view, ...params })}`
}

/** GOV-1: a PNG is client-side, which is not an excuse to skip the access log (C8b). */
export function logPngExport(body: {
  view: ExportView
  scope: string
  cohort_type: string | null
  wave_id: number | null
  window_weeks: number | null
}): Promise<{ logged: boolean; access_id: number | null }> {
  return apiPost(`${EFFECT_BASE}/export-log`, { kind: 'png', ...body })
}
