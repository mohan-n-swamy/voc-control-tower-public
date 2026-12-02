// C2a/C3 — the effectiveness screen's drill-context builder, layered on lib/drill.ts
// (INV-1: drill.ts is the ONE `#rows/{token}` producer).
//
// design-gate: ignore — logic only, no markup and no CSS. It wires the "→ N rows"
// affordance drawn in specs/217-specialist-360-v2/design/V2-EFFECT.html; the vendored pack
// is a sibling of frontend/, never up-tree.
//
// What can and cannot be drilled, and why:
//   · The `overall` population is the fact rows in the window at this scope — exactly
//     what /v1/rows serves, so it drills.
//   · `cohort`, `not_in_cohort` and `never_trained` are defined by
//     `in_cohort_at_event_time` / comparator / intervention joins against
//     specialist_wbr.cohort_member and .intervention (routes/effect.py `_facts_cte`).
//     The closed DRILL_KEYS vocabulary has no key for any of those — `cohort_id` is a
//     plain `order_fact.cohort_id` column with a different meaning — so those rows stay
//     disabled and say so, rather than opening a list that is not the population shown.
import { drillLink, type DrillLink, type DrillSide } from '../../lib/drill'
import type { CohortTypeCode } from '../../api/effect'

export const POPULATION_NOT_A_ROWS_FILTER =
  'cohort membership at event time is not a raw-rows filter key — DRILL_KEYS carries no wave or membership column'
export const NO_WAVE_WINDOW = 'no closed wave with an elapsed outcome window yet, so there is no before/after window to open'
export const SCOPE_UNRESOLVED = 'scope is not resolved yet — pick a scope in the rail'
export const INDUCTION_NOT_A_ROWS_FILTER =
  'joining month × months-since-joining is not a raw-rows filter key, and induction-cohort-curve has no fact-row predicate in the registry'
export const DV_NOT_WIRED = 'the difficult-vein reschedule feed is not on the fact table yet (GAP-3), so it has no rows to open'

/** Cohort types whose metric has no fact-row predicate in the registry. */
const METRIC_WITHOUT_ROWS: Partial<Record<CohortTypeCode, string>> = {
  difficult_vein: DV_NOT_WIRED,
  dv_watchlist_automation: DV_NOT_WIRED,
}

/**
 * The paediatric and geriatric cohorts restrict BOTH sides to that age segment
 * (routes/effect.py `_DEFECT_SQL`), which the closed vocabulary expresses as an
 * `age_segment` filter (routes/rows.py `_AGE_SEGMENT_SQL`).
 */
const COHORT_AGE_SEGMENT: Partial<Record<CohortTypeCode, string>> = {
  paediatric: 'paediatric',
  geriatric: 'geriatric',
}

function addDays(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`)
  if (Number.isNaN(d.getTime())) return iso
  d.setUTCDate(d.getUTCDate() + days)
  return d.toISOString().slice(0, 10) // ist-lint-exempt: non-display — serialize date-only drill window boundaries.
}

/**
 * The before / after windows, byte-identical to routes/effect.py `_facts_cte`:
 * before is `[trained_on - window_weeks, trained_on)`, after is
 * `[trained_on, trained_on + window_weeks)`, both on `f.e_date`. The rows API's
 * `custom` period type takes an INCLUSIVE `period_end`, so each end loses a day.
 */
export function effectDrill(
  window: 'before' | 'after',
  side: DrillSide,
  opts: {
    scope: string | null
    metricId: string | null | undefined
    cohortType: CohortTypeCode
    trainedOn: string | null | undefined
    windowWeeks: number
  },
): DrillLink {
  const blockedMetric = METRIC_WITHOUT_ROWS[opts.cohortType]
  if (blockedMetric) return { blocked: blockedMetric }
  if (!opts.scope) return { blocked: SCOPE_UNRESOLVED }
  if (!opts.trainedOn || !opts.metricId) return { blocked: NO_WAVE_WINDOW }
  const span = opts.windowWeeks * 7
  const start = window === 'before' ? addDays(opts.trainedOn, -span) : opts.trainedOn
  const endExclusive = window === 'before' ? opts.trainedOn : addDays(opts.trainedOn, span)
  const filters: Record<string, string> = {}
  const seg = COHORT_AGE_SEGMENT[opts.cohortType]
  if (seg) filters.age_segment = seg
  return drillLink(opts.metricId, side, {
    scope: opts.scope,
    period_type: 'custom',
    period_start: start,
    period_end: addDays(endExclusive, -1),
    filters,
  })
}
