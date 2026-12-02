import type { HeatmapCellDetail, HeatmapParams } from '../../api/heatmap'
import { drillToRows, type DrillSide } from '../../lib/drill'

export function hrefDvVppRows(detail: HeatmapCellDetail, params: HeatmapParams, side: DrillSide): string {
  const filters: Record<string, string> = { specialist_id: String(detail.specialist_id) }
  const channel = params.scope.startsWith('hmo:') ? 'At-Home' : params.channel
  if (channel !== 'all') filters.channel = channel
  if (params.segment !== 'all') filters.age_segment = params.segment
  // Heatmap SQL has an exclusive end; Raw's custom-period input is inclusive.
  const inclusiveEnd = new Date(`${detail.period_end}T00:00:00Z`)
  inclusiveEnd.setUTCDate(inclusiveEnd.getUTCDate() - 1)
  return drillToRows('vpp-per-1000-difficult-vein', side, {
    scope: params.scope,
    period_type: 'custom',
    period_start: detail.period_start,
    period_end: inclusiveEnd.toISOString().slice(0, 10), // ist-lint-exempt: non-display (API calendar-date token)
    rate: detail.cell.rate_per_1000 === null ? undefined : String(detail.cell.rate_per_1000),
    filters,
  })
}

export type HeatmapSelection = {
  specialist_id: number
  column: string
  persistence_tier?: string
  scope: string
  period_label: string
  channel: string
  segment: string
}

export function buildHeatmapReason(s: HeatmapSelection): string {
  const tier = s.persistence_tier?.trim() || 'unranked'
  const col = s.column.replace(/_/g, ' ').toUpperCase()
  return `${tier}, ${col}, ${s.period_label}, ${s.scope} scope`
}

export function hrefOpenRecord(s: HeatmapSelection): string {
  const q = new URLSearchParams({
    period: s.period_label,
    channel: s.channel,
    segment: s.segment,
    from: 'heatmap',
  })
  return `#specialist:${s.specialist_id}?${q.toString()}`
}

export function hrefSendToVisit(s: HeatmapSelection): string {
  const q = new URLSearchParams({
    specialist: String(s.specialist_id),
    reason: buildHeatmapReason(s),
    source: 'heatmap',
  })
  return `#visit?${q.toString()}`
}

export function hrefAddToCandidates(s: HeatmapSelection): string {
  const q = new URLSearchParams({
    specialist: String(s.specialist_id),
    reason: buildHeatmapReason(s),
    source: 'heatmap',
    column: s.column,
  })
  return `#waves?${q.toString()}`
}

export function hrefLogIntervention(specialistId: number): string {
  return `#log?specialist=${specialistId}&prefill=1`
}
