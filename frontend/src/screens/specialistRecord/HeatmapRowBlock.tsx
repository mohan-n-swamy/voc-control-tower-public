/**
 * V2-specialist C4 — this FieldSpecialist's heat-map row (five cells, same filters as the grid).
 * Implements section 1 of specs/217-specialist-360-v2/design/V2-specialist.html (vendored pack).
 * design-gate: ignore — implements the vendored pack in specs/217-specialist-360-v2/design/.
 *
 * The shared V2-HEATMAP HeatmapCell does not exist yet (that pack is unbuilt); band and
 * floor state are computed SERVER-side and this block only renders the wire shape — it
 * re-implements no band math (C4 STOP). Swap the cell markup for the shared component
 * when V2-HEATMAP lands. DV cells stay dashed NEEDS_LIVE_WIRE (GAP-2 / MEA-5).
 */
import { useEffect, useState } from 'react'
import { getHeatmapRow, type HeatmapCellWire, type HeatmapRowResponse } from '../../api/specialistRecord'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
import { dash, rate, rawRowsHash } from './recordHelpers'

const CELL_TITLE: Record<string, string> = {
  vpp: "VPP: vein puncture pain reported on a completed order, as a share of this FieldSpecialist's completed orders in the window.",
  mpp: 'MPP: more than one puncture attempt on a completed order, as a share of completed orders.',
  hematoma: 'Hematoma: bruise reported against a completed order. Source: Customer VOC sheet, Request ID mapped to MAX(SPECIALIST_ID).',
  dv_vpp: 'DV VPP: vein puncture pain on orders flagged difficult vein. Floor: 20 DV completed orders before a rate renders.',
  dv_reschedules: 'DV reschedules: difficult-vein orders rescheduled rather than drawn. Review floor: 5 DV events.',
}
const CELL_LABEL: Record<string, string> = {
  vpp: 'VPP', mpp: 'MPP', hematoma: 'Hematoma', dv_vpp: 'DV VPP', dv_reschedules: 'DV reschedules',
}
const BAND_BADGE: Record<string, { label: string; cls: string }> = {
  needs_action: { label: 'Needs action', cls: 'er-badge-danger' },
  watch: { label: 'Watch', cls: 'er-badge-watch' },
  ok: { label: 'OK', cls: 'er-badge-ok' },
}

function badgeStyle(band: string): React.CSSProperties {
  if (band === 'needs_action') return { color: 'light-dark(var(--red-700), var(--text-danger))', background: 'var(--surface-danger-soft)' }
  if (band === 'watch') return { color: 'light-dark(var(--neutral-150), var(--text-body))', background: 'var(--surface-accent-soft)' }
  return { color: 'light-dark(var(--neutral-150), var(--text-body))', background: 'var(--surface-success-soft)' }
}

function Cell({ cell, specialistId, windowDays }: { cell: HeatmapCellWire; specialistId: number; windowDays: number }) {
  const wire = cell.needs_live_wire ? 'needs_live_wire' : 'live'
  const metric = cell.metric_id === 'vpp' ? 'painful' : cell.metric_id === 'hematoma' ? 'hematoma' : 'completed'
  return (
    <div className="er-cell" data-metric={cell.metric_id} data-band={cell.band ?? undefined} data-wire={wire} data-floor={cell.floor_state}>
      <span className="er-cell-label">
        <span className="er-cell-def" title={CELL_TITLE[cell.metric_id]}>{CELL_LABEL[cell.metric_id]}</span>
        {cell.multi_specialist ? (
          <span className="ui-badge" style={{ color: 'light-dark(var(--blue-700), var(--chart-3))', background: 'var(--surface-info-soft)' }}>Multi-FieldSpecialist</span>
        ) : null}
        {cell.band && BAND_BADGE[cell.band] ? (
          <span className="ui-badge" style={badgeStyle(cell.band)}>{BAND_BADGE[cell.band].label}</span>
        ) : null}
      </span>
      <span className="er-cell-val">
        {cell.needs_live_wire ? (
          <>
            {/* The reason must match the cell's own state. This said "n too low" for
                EVERY unwired cell, so hematoma read "n too low" at n=378 against a
                floor of 100 — contradicting the definitions block below the fold.
                An unwired cell has no n to be too low: its feed has not landed. */}
            <span className="er-cell-n">{cell.metric_id === 'dv_reschedules' ? `${dash(cell.n)} events` : 'Value unknown'}</span>
            <span className="er-wire" title="Missing source data means the value is unknown, not zero.">{NEEDS_LIVE_WIRE}</span>
          </>
        ) : cell.floor_state === 'n_too_low' ? (
          <>
            <span className="er-cell-num">n too low</span>
            <span className="er-cell-n">n {dash(cell.n)} · floor is {cell.floor}</span>
          </>
        ) : (
          <>
            <span className="er-cell-num">{rate(cell.rate)}</span>
            <span className="er-cell-n">
              n {dash(cell.n)} · <a href={`#${rawRowsHash(specialistId, metric as 'completed' | 'painful' | 'hematoma', windowDays)}`}>→ {dash(cell.numerator)} rows</a>
            </span>
          </>
        )}
      </span>
    </div>
  )
}

export function HeatmapRowBlock({ specialistId }: { specialistId: number }) {
  const [data, setData] = useState<HeatmapRowResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [channel, setChannel] = useState<string>('')
  const [segment, setSegment] = useState<string>('')

  useEffect(() => {
    const ac = new AbortController()
    setData(null)
    setError(null)
    getHeatmapRow(specialistId, { channel: channel || null, segment: segment || null, window_days: 90 }, ac.signal)
      .then(setData)
      .catch(e => { if (!ac.signal.aborted) setError(String((e as Error)?.message ?? e)) })
    return () => ac.abort()
  }, [specialistId, channel, segment])

  const hematoma = data?.cells.find(c => c.metric_id === 'hematoma')
  return (
    <section className="ui-card er-card" aria-label="Heat-map row">
      <div className="er-card-head">
        <h2>1 · This FieldSpecialist&rsquo;s heat-map row</h2>
        <div className="er-filters">
          <span className="er-cap">Filters</span>
          <select className="ui-input" aria-label="Channel" value={channel} onChange={e => setChannel(e.target.value)}>
            <option value="">Channel · all</option>
            <option value="At-Home">At-Home</option>
            <option value="ServiceHub">ServiceHub</option>
          </select>
          <select className="ui-input" aria-label="Segment" value={segment} onChange={e => setSegment(e.target.value)}>
            <option value="">Segment · all</option>
            <option value="paediatric">Pediatric</option>
            <option value="geriatric">Geriatric</option>
            <option value="neither">Neither pediatric nor geriatric</option>
          </select>
        </div>
      </div>
      {error ? <div className="er-error">{error}</div> : null}
      {!data && !error ? <div className="er-state">Loading cells…</div> : null}
      {data ? (
        <>
          <div className="er-cells">
            {data.cells.map(c => <Cell key={c.metric_id} cell={c} specialistId={specialistId} windowDays={data.window_days} />)}
          </div>
          <div className="er-popover">
            <div className="er-popover-head">
              <span>Hematoma · definition and source</span>
              <span className="er-cap">Definition popover, drawn open</span>
            </div>
            <p>
              Counted from the Customer VOC sheet: Request ID → MAX(SPECIALIST_ID). When a request was served by two FieldSpecialist,
              that rule attributes the event to one of them by id order, not by who drew the sample. The multi-FieldSpecialist flag
              marks rows where this applies. Failure mode: the wrong operator carries the event.
            </p>
            <p style={{ marginTop: 'var(--space-sm)' }}>
              Flagged requests in this window: {dash(hematoma?.multi_specialist_n ?? null)}.{' '}
              <a href={`#${rawRowsHash(specialistId, 'hematoma', data.window_days)}`}>→ {dash(hematoma?.multi_specialist_n ?? null)} rows</a>
            </p>
          </div>
          <div className="er-caps">
            <span className="er-cap">Red is needs action, amber is watch, green is at or better than the same-hub comparator. Colour is a state, never a rank.</span>
            <span className="er-cap">Hatched cells mean n too low. Dashed cells mean source data is unavailable and the value is unknown, not zero.</span>
          </div>
        </>
      ) : null}
    </section>
  )
}
