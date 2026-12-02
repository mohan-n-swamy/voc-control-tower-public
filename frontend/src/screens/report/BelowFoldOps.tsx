// C7a — below the fold: Hematoma/1000 by city (from the same series, dimension=city)
// and "DV reschedules received" — dashed NEEDS_LIVE_WIRE until the entity 25 feed
// lands (GAP-3). Translation of design/V2-REPORT.html (vendored auteur pack, sibling
// tree — design-gate: ignore). DV counts are never invented and never zeroed.
import type { ReportPeriodType, ReportSeriesResponse } from '../../api/report'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
import { definitionHref } from '../../lib/definitionsLink'
import { CELL_NOT_WIRED, type ReportDrill } from './reportDrill'
import { cellText, fmtInt } from './reportHelpers'

interface HematomaProps {
  citySeries: ReportSeriesResponse | null
  /** Bound to the city series (dimension=city), so a row drills on its own city. */
  drill: ReportDrill
}

export function HematomaByCity({ citySeries, drill }: HematomaProps) {
  const latest = citySeries?.periods[0] ?? null
  const rows = latest?.rows ?? []
  return (
    <div className="rpt-card">
      <p className="rpt-card-h">
        <a href={definitionHref('hematoma-per-1000')} title="definition: hematoma-per-1000" style={{ color: 'inherit' }}>
          Hematoma / 1000 by city
        </a>
      </p>
      <p className="rpt-card-sub">
        Completed orders per city in the latest period{latest ? ` (${latest.period_label})` : ''}; suppressed below 30 orders.
        {citySeries && citySeries.wire_state.hematoma !== 'live'
          ? ` Hematoma: ${NEEDS_LIVE_WIRE} (Customer VOC ingest, MEA-4). The rate is unknown, not zero.`
          : ''}
      </p>
      <table className="rpt-mini">
        <thead>
          <tr>
            <th className="l">City</th>
            <th>Hematoma / 1000</th>
            <th>n (orders)</th>
            <th className="l">Rows</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr>
              <td className="l" colSpan={4}>
                <span className="dash">{citySeries ? 'No completed orders in this window at this scope.' : '—'}</span>
              </td>
            </tr>
          ) : (
            rows.map((r) => {
              const hem = r.cells.find((c) => c.metric_id === 'hematoma-per-1000')
              const orders = r.cells.find((c) => c.metric_id === 'orders-completed')
              const t = hem ? cellText(hem) : { text: '—', kind: 'dash' as const }
              return (
                <tr key={r.dim_value ?? 'total'}>
                  <td className="name">{r.dim_value ?? '—'}</td>
                  <td>{t.kind === 'value' ? t.text : <span className={t.kind}>{t.text}</span>}</td>
                  <td>{orders && orders.value !== null ? fmtInt(orders.value) : <span className="dash">—</span>}</td>
                  <td className="l">{renderRowsLink(hem && hem.wire_state === 'live' && latest ? drill(latest, r.dim_value, 'hematoma-per-1000', 'numerator') : { blocked: CELL_NOT_WIRED })}</td>
                </tr>
              )
            })
          )}
        </tbody>
      </table>
    </div>
  )
}

/** A real `#rows/{token}` anchor, or the same affordance disabled with its reason. */
function renderRowsLink(link: { href: string } | { blocked: string }) {
  if ('href' in link) {
    return (
      <a className="rpt-drill" href={link.href} title="open the underlying rows">
        → rows
      </a>
    )
  }
  return (
    <span className="rpt-drill" aria-disabled="true" title={`${NEEDS_LIVE_WIRE}: ${link.blocked}`}>
      → rows
    </span>
  )
}

export function DvReschedules({ periodType }: { periodType: ReportPeriodType }) {
  const cadence = periodType === 'iso_week' ? 'weekly' : periodType === 'incentive' ? 'per incentive period' : 'monthly'
  return (
    <div className="rpt-card dashed">
      <div className="rpt-inline-h">
        <p className="rpt-card-h">DV reschedules received, {cadence}</p>
        <span className="rpt-tag-nlw">{NEEDS_LIVE_WIRE}</span>
      </div>
      <p className="rpt-dv-p">
        Scheduler tasks cancelled with the exact reason "Senior FieldSpecialist/Difficult Vein", attributed to the original FieldSpecialist from the
        cancelled Scheduler task, not to the senior FieldSpecialist who received the reassignment. The Scheduler feed is not connected to
        this report yet. Dashed cells mean the count is unknown, not zero. Owner: data platform.
      </p>
      <div className="rpt-dv-box">{NEEDS_LIVE_WIRE}: difficult-vein feed (GAP-3, owner S1/S6)</div>
    </div>
  )
}
