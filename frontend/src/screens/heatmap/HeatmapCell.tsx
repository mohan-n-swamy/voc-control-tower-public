import type { CellWire, HeatmapMode } from '../../api/heatmap'

type Props = {
  cell: CellWire
  mode: HeatmapMode
  onClick?: () => void
}

function shownValue(cell: CellWire, mode: HeatmapMode): string | number {
  if (mode === 'absolute') return cell.numerator ?? '—'
  if (mode === 'share') return cell.numerator === null || cell.denominator === null || !cell.denominator
    ? '—'
    : `${Math.round((cell.numerator / cell.denominator) * 100)}%`
  return cell.rate_per_1000 ?? '—'
}

export function HeatmapCell({ cell, mode, onClick }: Props) {
  if (cell.floor_state === 'needs_live_wire' || cell.wire_state === 'needs_live_wire') {
    return (
      <button type="button" className="hm-cell hm-cell--wire" onClick={onClick} data-col={cell.column} title="Source data is unavailable for this measure and period. This is not a zero result.">
        <span className="hm-cell__dash">—</span>
        <span className="hm-cell__tag">Source unavailable</span>
      </button>
    )
  }
  if (cell.floor_state === 'no_draws') {
    return <span className="hm-cell hm-cell--idle" data-col={cell.column}>no draws</span>
  }
  if (cell.floor_state === 'n_too_low' || cell.floor_state === 'below_review_floor' || cell.suppressed) {
    return (
      <button type="button" className="hm-cell hm-cell--floor" onClick={onClick} data-col={cell.column}>
        <span>n too low</span>
        <span className="hm-cell__n">n={cell.denominator ?? '—'}</span>
      </button>
    )
  }
  const bandClass = cell.column === 'vpp' && cell.band ? `hm-band-${cell.band}` : 'hm-band-none'
  return (
    <button
      type="button"
      className={`hm-cell ${bandClass}`}
      onClick={onClick}
      data-col={cell.column}
      data-multi={cell.multi_specialist || undefined}
      title={cell.multi_specialist ? 'multi-FieldSpecialist request (R55)' : undefined}
    >
      <span className="hm-cell__rate">{shownValue(cell, mode)}</span>
      <span className="hm-cell__n">n={cell.denominator}</span>
    </button>
  )
}
