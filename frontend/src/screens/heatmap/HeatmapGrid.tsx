import type { CityGroup, SpecialistRow, HeatmapColumnId, HeatmapMode } from '../../api/heatmap'
import { HeatmapCell } from './HeatmapCell'

const COLUMNS: { id: HeatmapColumnId; label: string; definition: string }[] = [
  { id: 'vpp', label: 'VPP', definition: 'Painful pricks per 1000 completed orders; 100-order floor.' },
  { id: 'mpp', label: 'MPP', definition: 'MPP per 1000 completed orders; thresholds pending registry.' },
  { id: 'hematoma', label: 'Hematoma', definition: 'VOC-sheet hematoma signal; multi-FieldSpecialist attribution flagged.' },
  { id: 'dv_vpp', label: 'DV VPP', definition: 'Painful pricks per 1000 completed difficult-vein orders with source coverage; at least 20 DV orders are needed for a rate.' },
  { id: 'dv_reschedules', label: 'DV reschedules', definition: 'Operational cancellation reason; at least 5 events before review.' },
  { id: 'orders_total', label: 'Total', definition: 'Completed-order denominator.' },
]

type Props = {
  cities: CityGroup[]
  mode: HeatmapMode
  expandedId: number | null
  onCell: (row: SpecialistRow, column: HeatmapColumnId) => void
  onExpandRow: (row: SpecialistRow) => void
}

export function HeatmapGrid({ cities, mode, expandedId, onCell, onExpandRow }: Props) {
  return (
    <div className="hm-grid" role="table" aria-label="FieldSpecialist hotspot heat map">
      <div className="hm-grid__head" role="row">
        <span role="columnheader">FieldSpecialist</span>
        {COLUMNS.map(col => (
          <span role="columnheader" key={col.id} title={col.definition}>{col.label}</span>
        ))}
        <span role="columnheader">Remarks</span>
      </div>
      {cities.map(city => (
        <section className="hm-city" key={city.city_code}>
          <div className="hm-city__bar">{city.city_name} · {city.hub_count} hubs · {city.specialist_count} FieldSpecialist</div>
          {city.hubs.map(hub => (
            <div className="hm-hub" key={`${city.city_code}-${hub.hub_id ?? hub.hub_name}`}>
              <div className="hm-hub__bar">
                <strong>{hub.hub_name}</strong>
                <span>{hub.channel_chip}</span>
                <span>{hub.hmo_name ?? 'no HMO'}</span>
              </div>
              {hub.rows.map(row => (
                <div className={`hm-row${row.drew ? '' : ' hm-row--idle'}`} role="row" key={row.specialist_id}>
                  <button type="button" className="hm-row__person" onClick={() => onExpandRow(row)} aria-expanded={expandedId === row.specialist_id}>
                    <span>{row.name}</span>
                    <small>{row.emp_id}{row.is_hmo ? ' · HMO' : ''}</small>
                  </button>
                  {COLUMNS.map(col => {
                    const cell = row.cells.find(c => c.column === col.id)
                    return cell ? <HeatmapCell key={col.id} cell={cell} mode={mode} onClick={() => onCell(row, col.id)} /> : <span key={col.id}>—</span>
                  })}
                  <div className="hm-remarks">{row.remarks.join(' · ') || '—'}</div>
                </div>
              ))}
            </div>
          ))}
        </section>
      ))}
    </div>
  )
}
