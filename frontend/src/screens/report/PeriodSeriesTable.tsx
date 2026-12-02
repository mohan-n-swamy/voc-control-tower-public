// C5a — period-series table. Translation of specs/217-specialist-360-v2/design/V2-REPORT.html
// (vendored auteur pack, sibling tree — design-gate: ignore).
// Columns iterate the server's metric_order (R19_ORDER / registry) — never a
// hand-ordered array here. Every header carries its definition affordance (F3);
// every count and rate its "→ N rows" affordance, numerator and denominator
// separately (F4). Latest period carries the provisional chip (F6).
import type { MetricCell, PeriodRow, ReportDimension, ReportPeriodType, ReportSeriesResponse, ReportValue } from '../../api/report'
import type { DrillLink } from '../../lib/drill'
import { definitionHref } from '../../lib/definitionsLink'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
import { CELL_NOT_WIRED, type ReportDrill } from './reportDrill'
import { cellText, dimensionLabel, FOLDED_INTO_SURVEYS, fmtInt, fmtRate, METRIC_LABELS, RATE_IDS, shortPeriodLabel } from './reportHelpers'

export const ECLINIC_NOT_SPLIT = 'channel not yet split'

interface Props {
  data: ReportSeriesResponse
  periodType: ReportPeriodType
  dimension: ReportDimension
  channelValues: ReportValue[] | null
  selectedMetric: string
  onSelectMetric: (metricId: string) => void
  /** Builds the `#rows/{token}` href for one cell, or states why it cannot be built. */
  drill: ReportDrill
}

function Drill({ n, unit, link }: { n: number | null; unit: string; link: DrillLink }) {
  if (n === null || n === undefined) return null
  const label = (
    <>
      → {fmtInt(n)} {unit}
    </>
  )
  if ('href' in link) {
    return (
      <a className="rpt-drill" href={link.href} title="open the underlying rows">
        {label}
      </a>
    )
  }
  return (
    <span className="rpt-drill" aria-disabled="true" title={`${NEEDS_LIVE_WIRE}: ${link.blocked}`}>
      {label}
    </span>
  )
}

/** One cell's two sides. A cell the fact table does not carry yet has no rows to open. */
function cellDrill(c: MetricCell, drillCell: (metricId: string, side: 'numerator' | 'denominator') => DrillLink, side: 'numerator' | 'denominator'): DrillLink {
  if (c.wire_state !== 'live') return { blocked: CELL_NOT_WIRED }
  return drillCell(c.metric_id, side)
}

function MetricTd({ c, drillCell, rule, folded }: { c: MetricCell; drillCell: (metricId: string, side: 'numerator' | 'denominator') => DrillLink; rule: boolean; folded?: MetricCell }) {
  const t = cellText(c)
  return (
    <td className={rule ? 'rule' : undefined}>
      {t.kind === 'value' ? (
        <>
          {t.text}
          {folded && folded.value !== null ? <span className="sub">{fmtRate(folded.value)}% response</span> : null}
          <span className="sub">
            <Drill n={c.numerator} unit="rows" link={cellDrill(c, drillCell, 'numerator')} />
            {RATE_IDS.has(c.metric_id) && c.denominator !== null ? (
              <Drill n={c.denominator} unit="orders" link={cellDrill(c, drillCell, 'denominator')} />
            ) : null}
          </span>
        </>
      ) : (
        <>
          <span className={t.kind} title={t.kind === 'not-wired' ? 'Missing source data means the value is unknown, not zero.' : undefined}>{t.text}</span>
          {t.kind === 'too-low' && c.denominator !== null ? (
            <span className="sub">
              <Drill n={c.numerator} unit="rows" link={cellDrill(c, drillCell, 'numerator')} />
              <Drill n={c.denominator} unit="orders" link={cellDrill(c, drillCell, 'denominator')} />
            </span>
          ) : null}
        </>
      )}
    </td>
  )
}

function rowClass(p: PeriodRow, idx: number): string {
  if (p.degraded) return 'degraded'
  if (p.provisional) return 'provisional'
  return idx % 2 ? 'alt' : ''
}

function PeriodCell({ p, periodType }: { p: PeriodRow; periodType: ReportPeriodType }) {
  return (
    <>
      {shortPeriodLabel(p, periodType)}
      {p.provisional ? <span className="rpt-state-chip">· provisional</span> : null}
      {p.partial ? <span className="rpt-state-chip partial">· partial</span> : null}
      {p.degraded ? <span className="rpt-state-chip degraded">· degraded</span> : null}
    </>
  )
}

export function PeriodSeriesTable({ data, periodType, dimension, channelValues, selectedMetric, onSelectMetric, drill }: Props) {
  const order = data.metric_order.filter((id) => id !== FOLDED_INTO_SURVEYS)
  const isChannel = dimension === 'channel'
  const channels = channelValues ?? []
  const dimLabel = dimensionLabel(dimension)
  const periodHeader = periodType === 'incentive' ? 'Incentive period (21st to 20th)' : periodType === 'iso_week' ? 'ISO week' : 'Calendar month'

  return (
    <div className="rpt-scroll" role="region" aria-label="Period series data" tabIndex={0}>
      <table className="rpt-table" data-report-capture>
        <thead>
          <tr>
            <th scope="col" className="l rpt-context">{periodHeader}</th>
            {!isChannel && dimension !== 'total' ? <th scope="col" className="l rule rpt-dimension">{dimLabel}</th> : null}
            {isChannel ? (
              <>
                {channels.map((ch, i) => (
                  <th scope="col" key={ch.value} className={i === 0 ? 'rule' : undefined}>
                    <a href={definitionHref(selectedMetric)} title={`definition: ${selectedMetric}`}>{ch.channel ?? ch.value}</a>
                  </th>
                ))}
                <th scope="col" className="rule">
                  <a href={definitionHref('orders-completed')}>Orders</a>
                </th>
              </>
            ) : (
              order.map((id, i) => (
                <th scope="col" key={id} className={i === 0 ? 'rule' : undefined}>
                  <span className="rpt-metric-heading">
                    <button
                      type="button"
                      className={`hdr${selectedMetric === id ? ' sel' : ''}`}
                      aria-pressed={selectedMetric === id}
                      onClick={() => onSelectMetric(id)}
                      title={`plot ${METRIC_LABELS[id] ?? id} in the trend chart`}
                    >
                      {METRIC_LABELS[id] ?? id}
                    </button>
                    <a className="rpt-definition-link" href={definitionHref(id)} title={`definition: ${id}`} aria-label={`definition of ${METRIC_LABELS[id] ?? id}`}>
                      ?
                    </a>
                  </span>
                </th>
              ))
            )}
          </tr>
        </thead>
        <tbody>
          {data.periods.map((p, pi) =>
            isChannel ? (
              <tr key={p.period_key} className={rowClass(p, pi)}>
                <td className="l period rpt-context">
                  <PeriodCell p={p} periodType={periodType} />
                </td>
                {channels.map((ch, i) => {
                  const row = p.rows.find((r) => r.dim_value === ch.value)
                  const cell = row?.cells.find((c) => c.metric_id === selectedMetric)
                  if (ch.wire_state !== 'live') {
                    return (
                      <td key={ch.value} className={i === 0 ? 'rule' : undefined}>
                        <span className="not-split">{ECLINIC_NOT_SPLIT}</span>
                      </td>
                    )
                  }
                  if (!cell) {
                    return (
                      <td key={ch.value} className={i === 0 ? 'rule' : undefined}>
                        <span className="dash">—</span>
                      </td>
                    )
                  }
                  return (
                    <MetricTd
                      key={ch.value}
                      c={cell}
                      drillCell={(metricId, side) => drill(p, ch.value, metricId, side)}
                      rule={i === 0}
                    />
                  )
                })}
                <td className="rule">
                  {p.rows.length ? (
                    fmtInt(p.rows.reduce((acc, r) => acc + (r.cells.find((c) => c.metric_id === 'orders-completed')?.value ?? 0), 0))
                  ) : (
                    <span className="dash">—</span>
                  )}
                </td>
              </tr>
            ) : (
              p.rows.map((r, ri) => (
                <tr key={`${p.period_key}:${r.dim_value ?? 'total'}`} className={rowClass(p, pi)}>
                  <td className="l period rpt-context">{ri === 0 ? <PeriodCell p={p} periodType={periodType} /> : ''}</td>
                  {dimension !== 'total' ? <td className="l rule rpt-dimension">{r.dim_value ?? '—'}</td> : null}
                  {order.map((id, i) => {
                    const c = r.cells.find((x) => x.metric_id === id)
                    if (!c) {
                      return (
                        <td key={id} className={i === 0 ? 'rule' : undefined}>
                          <span className="dash">—</span>
                        </td>
                      )
                    }
                    const folded = id === 'nps-surveys' ? r.cells.find((x) => x.metric_id === FOLDED_INTO_SURVEYS) : undefined
                    return (
                      <MetricTd
                        key={id}
                        c={c}
                        drillCell={(metricId, side) => drill(p, r.dim_value, metricId, side)}
                        rule={i === 0}
                        folded={folded}
                      />
                    )
                  })}
                </tr>
              ))
            ),
          )}
          {data.periods.length === 0 ? (
            <tr>
              <td className="l" colSpan={isChannel ? channels.length + 2 : order.length + (dimension === 'total' ? 1 : 2)}>
                <span className="dash">No completed orders in this window at this scope.</span>
              </td>
            </tr>
          ) : null}
        </tbody>
      </table>
    </div>
  )
}
