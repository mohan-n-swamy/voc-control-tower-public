import { describe, expect, it } from 'vitest'
import type { SentenceSlots } from '../../api/heatmap'
import { composeHeatmapSentence } from './composeHeatmapSentence'

const PROMPT_SLOTS: SentenceSlots = {
  concentrated_specialist_count: 27,
  fleet_share_pct: 3,
  drew_in_window_base: 942,
  painful_share_pct: 38,
  above_floor_count: 18,
  persisted_count: 9,
  avoidance_risk_count: 6,
  dv_pain_count: 11,
  suppressed_cell_count: 44,
  rostered_idle_count: 602,
  test_excluded_specialists: 2,
  test_excluded_hubs: 1,
  period_label: '90 days',
  scope_label: 'national',
}

const ALL_NULL: SentenceSlots = { ...PROMPT_SLOTS, concentrated_specialist_count: null, fleet_share_pct: null, drew_in_window_base: null, painful_share_pct: null, above_floor_count: null, persisted_count: null, avoidance_risk_count: null, dv_pain_count: null, suppressed_cell_count: null, rostered_idle_count: null, test_excluded_specialists: null, test_excluded_hubs: null }

describe('composeHeatmapSentence', () => {
  it('pins the R43 template', () => {
    expect(composeHeatmapSentence(PROMPT_SLOTS)).toBe('Painful pricks are concentrated: 27 FieldSpecialist (3% of the 942 who drew in the last 90 days) produced 38% of the painful pricks; 18 are above the 100-order floor and 9 were here last quarter too. Difficult-vein VPP and DV reschedules are not the same people — 6 show avoidance risk, 11 show DV pain. 44 cells are suppressed under the current filters (n too low); 602 rostered FieldSpecialist drew nothing and are shown greyed. Test entities excluded: 2 FieldSpecialist, 1 hubs.')
  })

  it('renders unknown values as em dashes, not zeroes', () => {
    const text = composeHeatmapSentence(ALL_NULL)
    expect(text).toMatch(/—/)
    expect(text).not.toMatch(/\b0 FieldSpecialist\b/)
  })
})
