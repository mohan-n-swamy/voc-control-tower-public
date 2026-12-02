// C5b — trend chart: 8 ISO weeks or 6 calendar months, latest on the right, latest
// period shaded provisional. Translation of design/V2-REPORT.html's trend card
// (vendored auteur pack, sibling tree — design-gate: ignore). Native SVG (no chart
// dependency in this repo). Null / "n too low" points are gaps, never zeros. No
// entrance animation (MOTION 0.05). Not mounted for the incentive period (C6 owns
// that view — Family E never shares a chart with survey VPP).
import type { PeriodRow, ReportPeriodType } from '../../api/report'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
import { cellText, fmtInt, METRIC_LABELS, RATE_IDS, shortPeriodLabel, trendWindow } from './reportHelpers'

interface Props {
  periods: PeriodRow[]
  periodType: ReportPeriodType
  metricId: string
  scopeLabel: string
}

const W = 640
const H = 180
const PAD = 10

export function TrendChart({ periods, periodType, metricId, scopeLabel }: Props) {
  if (periodType === 'incentive') return null
  const win = trendWindow(periods, periodType)
  const slots = periodType === 'calendar_month' ? 6 : 8
  const points = win.map((p) => {
    const total = p.rows.find((r) => r.dim_value === null) ?? p.rows[0]
    const cell = total?.cells.find((c) => c.metric_id === metricId)
    return { p, cell, value: cell && cell.wire_state === 'live' ? cell.value : null }
  })
  const values = points.map((x) => x.value).filter((v): v is number => v !== null)
  const max = values.length ? Math.max(...values) : 0
  const min = values.length ? Math.min(0, ...values) : 0
  const span = max - min || 1
  const colW = W / slots
  const offset = slots - win.length
  const x = (i: number) => PAD + (i + offset) * colW + colW / 2
  const y = (v: number) => H - PAD - ((v - min) / span) * (H - 2 * PAD)
  const isRate = RATE_IDS.has(metricId)
  const label = METRIC_LABELS[metricId] ?? metricId

  const segments: string[] = []
  let current: string[] = []
  points.forEach((pt, i) => {
    if (pt.value === null) {
      if (current.length) segments.push(current.join(' '))
      current = []
    } else {
      current.push(`${x(i).toFixed(1)},${y(pt.value).toFixed(1)}`)
    }
  })
  if (current.length) segments.push(current.join(' '))
  const latest = win[win.length - 1]
  const allNotWired = points.length > 0 && points.every((pt) => pt.cell && cellText(pt.cell).kind === 'not-wired')

  return (
    <div className="rpt-card">
      <p className="rpt-card-h">{label} trend, {periodType === 'calendar_month' ? 'last 6 months' : 'last 8 periods'}</p>
      <p className="rpt-card-sub">Selected metric at the active scope ({scopeLabel}). Latest period shaded provisional.</p>
      <div className="rpt-trend">
        <svg viewBox={`0 0 ${W + 2 * PAD} ${H}`} preserveAspectRatio="none" role="img" aria-label={`${label} trend`}>
          {latest && latest.provisional ? <rect x={PAD + (slots - 1) * colW} y={0} width={colW} height={H} fill="var(--surface-accent-soft)" /> : null}
          {Array.from({ length: slots }, (_, i) => (
            <line key={i} x1={PAD + i * colW} x2={PAD + i * colW} y1={0} y2={H} stroke="var(--border-subtle)" strokeWidth={1} />
          ))}
          {segments.map((d, i) => (
            <polyline key={i} points={d} fill="none" stroke="#F7941D" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
          ))}
          {points.map((pt, i) =>
            pt.value === null ? null : (
              <g key={pt.p.period_key}>
                <circle cx={x(i)} cy={y(pt.value)} r={3.5} fill="#F7941D" />
                <title>
                  {`${shortPeriodLabel(pt.p, periodType)}: ${isRate ? pt.value.toFixed(1) : fmtInt(pt.value)}` +
                    (pt.cell?.denominator !== null && pt.cell?.denominator !== undefined ? ` · n ${fmtInt(pt.cell.denominator)}` : '') +
                    (pt.p.provisional ? ' · provisional' : '')}
                </title>
              </g>
            ),
          )}
        </svg>
        {values.length === 0 ? (
          <div className="rpt-trend-empty">
            {points.length === 0 ? 'No periods in this window' : allNotWired ? `${label}: ${NEEDS_LIVE_WIRE}. Missing values are unknown, not zero.` : `${label}: no plottable value (n too low)`}
          </div>
        ) : null}
      </div>
      <div className="rpt-trend-ticks">
        {Array.from({ length: slots }, (_, i) => {
          const pt = points[i - offset]
          return <span key={i}>{pt ? shortPeriodLabel(pt.p, periodType) : '—'}</span>
        })}
      </div>
      <p className="rpt-card-foot">Source: specialist_wbr.order_fact, same computation as the table above. Latest period shaded provisional. No entrance animation.</p>
    </div>
  )
}
