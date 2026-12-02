import type { SentenceSlots } from '../../api/heatmap'

const DASH = '—'

function slot(v: number | string | null | undefined): string {
  if (v === null || v === undefined || v === '') return DASH
  return String(v)
}

/** R43 locked template. Null slot -> em dash; never coerce unknown to 0. */
export function composeHeatmapPoints(slots: SentenceSlots): string[] {
  return [
    `Painful pricks are concentrated: ${slot(slots.concentrated_specialist_count)} FieldSpecialist ` +
    `(${slot(slots.fleet_share_pct)}% of the ${slot(slots.drew_in_window_base)} who drew in the last ${slot(slots.period_label)}) ` +
    `produced ${slot(slots.painful_share_pct)}% of the painful pricks;`,
    `${slot(slots.above_floor_count)} are above the 100-order floor and ${slot(slots.persisted_count)} were here last quarter too.`,
    `Difficult-vein VPP and DV reschedules are not the same people — ${slot(slots.avoidance_risk_count)} show avoidance risk, ` +
    `${slot(slots.dv_pain_count)} show DV pain.`,
    `${slot(slots.suppressed_cell_count)} cells are suppressed under the current filters (n too low);`,
    `${slot(slots.rostered_idle_count)} rostered FieldSpecialist drew nothing and are shown greyed.`,
    `Test entities excluded: ${slot(slots.test_excluded_specialists)} FieldSpecialist, ${slot(slots.test_excluded_hubs)} hubs.`,
  ]
}

export function composeHeatmapSentence(slots: SentenceSlots): string {
  return composeHeatmapPoints(slots).join(' ')
}
