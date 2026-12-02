/**
 * VPP Concentration analysis types.
 *
 * Response shape from GET /specialist-360/v2/vpp/concentration?window=30d|60d|90d
 */

export interface VppConcentrationMeta {
  window: '30d' | '60d' | '90d'
  low_n_threshold_draws: number
  specialists_with_draws: number
  test_rows_excluded: number
  note?: string
}

export interface VppDistribution {
  zero_vpp_count: number
  zero_vpp_pct: number
  nonzero_vpp_count: number
  network_vpp_per_1k: number
  total_painful_events: number
  total_draws: number
}

export interface VppConcentration {
  top_10_pct_count: number
  top_10_pct_painful_events: number
  top_10_pct_share_pct: number
  top_20_pct_count: number
  top_20_pct_painful_events: number
  top_20_pct_share_pct: number
}

export interface IsolationScenario {
  baseline_rate: number
  remove_top_10_pct_rate: number
  remove_top_20_pct_rate: number
  note?: string
}

export interface CityGeo {
  city: string
  specialist_count: number
  vpp_events: number
  draws: number
  rate_per_1k: number
  pct_of_network_vpp: number
}

export interface HubHotspot {
  city: string
  hub: string
  specialist_count: number
  with_vpp: number
  vpp_events: number
  draws: number
  rate_per_1k: number
  pct_with_vpp: number
}

export interface VppGeography {
  by_city: CityGeo[]
  hub_hotspots: HubHotspot[]
}

export interface SpecialistInTier {
  specialist_id: number
  name: string
  city: string
  hub: string
  draws_90d: number
  vpp_absolute: number
  rate_90d: number
  rate_60d: number
  rate_30d: number
}

export interface SpecialistInLowN {
  specialist_id: number
  name: string
  city: string
  hub: string
  draws_90d: number
  vpp_absolute: number
  rate_90d: number
  ci_lower_95: number
  ci_upper_95: number
}

export interface WorsencingTier {
  count: number
  specialist: SpecialistInTier[]
}

export interface ImprovingCohort {
  count: number
  specialist: SpecialistInTier[]
}

export interface LowNExclusions {
  count: number
  specialist: SpecialistInLowN[]
}

export interface VppConcentrationResponse {
  meta: VppConcentrationMeta
  distribution: VppDistribution
  concentration: VppConcentration
  isolation_scenarios: IsolationScenario
  geography: VppGeography
  worsening: {
    total: number
    tier_1_critical: WorsencingTier
    tier_2_high_risk: WorsencingTier
    tier_3_watch: WorsencingTier
  }
  improving: ImprovingCohort
  low_n_exclusions: LowNExclusions
}
