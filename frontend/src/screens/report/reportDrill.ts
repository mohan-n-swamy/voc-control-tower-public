// C5a/C7a — the report's drill-context builder. One producer for every "→ N rows"
// affordance on #report, layered on lib/drill.ts (INV-1: drill.ts is the ONE token
// builder; nothing here hand-builds a `#rows?…` href the way the legacy floor.ts does).
//
// design-gate: ignore — logic only, no markup and no CSS. It implements the affordance
// specs/217-specialist-360-v2/design/V2-REPORT.html already promises in the series subtitle
// ("every cell links to its rows"); the vendored pack is a sibling of frontend/, never up-tree.
import { drillLink, type DrillLink, type DrillSide } from '../../lib/drill'
import type { ReportDimension, ReportPeriodType } from '../../api/report'

/** #report period type → the rows API vocabulary (routes/rows.py `_PERIOD_TYPES`). */
const ROWS_PERIOD_TYPE: Record<ReportPeriodType, 'week' | 'month' | 'trainer_incentive'> = {
  iso_week: 'week',
  calendar_month: 'month',
  incentive: 'trainer_incentive',
}

/**
 * Report dimension → the closed DRILL_KEYS filter key (lib/drill.ts DRILL_KEYS,
 * routes/rows.py DRILL_KEYS — the same list). A dimension with no key in that
 * vocabulary cannot be expressed as a raw-rows filter at all: it stays disabled and
 * says why, rather than opening a list that silently ignores the dimension.
 */
const DIMENSION_FILTER: Record<ReportDimension, { key: 'city' | 'channel' | 'age_segment' | null; blocked?: string }> = {
  total: { key: null },
  city: { key: 'city' },
  channel: { key: 'channel' },
  age_segment: { key: 'age_segment' },
  tenure_cohort: { key: null, blocked: 'tenure bucket is not a raw-rows filter key — DRILL_KEYS carries no tenure column' },
  city_tenure: { key: null, blocked: 'city × tenure is not a raw-rows filter key — DRILL_KEYS carries no tenure column' },
}

/**
 * The report's age-segment dim_value labels (routes/report.py `_AGE_SEG_LATERAL`)
 * → the rows filter vocabulary (routes/rows.py `_AGE_SEGMENT_SQL` + aliases, which
 * lowercases first). "Pediatric" and "Geriatric" already alias through; the third
 * label is a sentence and has to be mapped here.
 */
const AGE_SEGMENT_VALUE: Record<string, string> = {
  'neither pediatric nor geriatric': 'neither',
}

export const SCOPE_UNRESOLVED = 'scope is not resolved yet — pick a scope in the rail'
export const CELL_NOT_WIRED = 'this metric has no source data on the fact table yet, so its count is unknown and no rows can be opened'

export type ReportDrill = (
  period: { period_start: string; period_end: string },
  dimValue: string | null,
  metricId: string,
  side: DrillSide,
) => DrillLink

export function makeReportDrill(
  scope: string | null,
  periodType: ReportPeriodType,
  dimension: ReportDimension,
): ReportDrill {
  const dim = DIMENSION_FILTER[dimension]
  const rowsPeriodType = ROWS_PERIOD_TYPE[periodType]
  return (period, dimValue, metricId, side) => {
    if (!scope) return { blocked: SCOPE_UNRESOLVED }
    if (dim.blocked) return { blocked: dim.blocked }
    const filters: Record<string, string> = {}
    if (dim.key) {
      if (!dimValue) return { blocked: `this row carries no ${dim.key} value to filter the rows by` }
      filters[dim.key] = dim.key === 'age_segment' ? (AGE_SEGMENT_VALUE[dimValue.toLowerCase()] ?? dimValue) : dimValue
    }
    return drillLink(metricId, side, {
      scope,
      period_type: rowsPeriodType,
      period_start: period.period_start,
      // week and month windows are derived from period_start server-side; the
      // incentive period (21st → 20th) is not, so it carries its inclusive end
      // (routes/rows.py `_period_window` adds the +1 day).
      period_end: rowsPeriodType === 'trainer_incentive' ? period.period_end : undefined,
      filters,
    })
  }
}
