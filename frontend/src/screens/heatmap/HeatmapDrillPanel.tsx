import type { HeatmapCellDetail, HeatmapParams } from '../../api/heatmap'
import { HeatmapCell } from './HeatmapCell'
import { HeatmapHandoffs } from './HeatmapHandoffs'
import { hrefDvVppRows } from './heatmapLinks'

type Props = {
  detail: HeatmapCellDetail | null
  params: HeatmapParams
}

export function HeatmapDrillPanel({ detail, params }: Props) {
  if (!detail) return <aside className="hm-panel"><h2>Cell drill</h2><p>Select a cell.</p></aside>
  const periodLabel = params.period_type === 'rolling' ? `${params.period_days ?? 90}d` : detail.drill.denominator
  const numeratorHref = detail.column === 'dv_vpp'
    ? hrefDvVppRows(detail, params, 'numerator')
    : `#rows?drill=${encodeURIComponent(detail.drill.numerator)}`
  const denominatorHref = detail.column === 'dv_vpp'
    ? hrefDvVppRows(detail, params, 'denominator')
    : `#rows?drill=${encodeURIComponent(detail.drill.denominator)}`
  return (
    <aside className="hm-panel">
      <h2>{detail.name}</h2>
      <HeatmapCell cell={detail.cell} mode={params.mode} />
      {detail.wire_state === 'needs_live_wire' && <p className="hm-tagline">Source coverage is unavailable for this scope and period.</p>}
      {detail.dv_sentence && <p>{detail.dv_sentence}</p>}
      <div className="hm-drill-links">
        <a href={numeratorHref}>→ {detail.numerator_n ?? '—'} rows</a>
        <a href={denominatorHref}>→ {detail.denominator_n ?? '—'} rows</a>
      </div>
      <HeatmapHandoffs sel={{
        specialist_id: detail.specialist_id,
        column: detail.column,
        scope: params.scope,
        period_label: periodLabel,
        channel: params.channel,
        segment: params.segment,
      }} />
    </aside>
  )
}
