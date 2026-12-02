/**
 * V2-specialist C5b — four-series VPP trend with intervention + DV markers on one axis.
 * Implements section 2 of specs/217-specialist-360-v2/design/V2-specialist.html (vendored pack).
 * design-gate: ignore — implements the vendored pack in specs/217-specialist-360-v2/design/.
 *
 * Rules (R14/R15/R17/R20): series order pediatric · geriatric · difficult_vein · normal;
 * a null rate is a GAP in the line, never 0; a series below floor is "n too low — no line";
 * DV while GAP-2 is dark stays wire-state; latest period shaded provisional.
 */
import { useEffect, useMemo, useState } from 'react'
import { getTrend, type TrendResponse, type TrendSeries } from '../../api/specialistRecord'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
import { DV_CLINICAL_REFUSAL, dash, fmtDay, markerX } from './recordHelpers'

const SERIES_COLOR: Record<string, string> = {
  pediatric: 'var(--chart-1)',
  geriatric: 'var(--chart-2)',
  difficult_vein: 'var(--chart-3)',
  normal: 'var(--chart-5)',
}
const SERIES_LABEL: Record<string, string> = {
  pediatric: 'Pediatric', geriatric: 'Geriatric', difficult_vein: 'Difficult vein', normal: 'Normal',
}

function hasLine(s: TrendSeries): boolean {
  return !s.needs_live_wire && s.points.some(p => p.rate !== null)
}

/** Split a series into polyline segments — a null rate is a gap, never a 0 (C5b STOP). */
function segments(s: TrendSeries, maxRate: number): string[] {
  const segs: string[] = []
  let cur: string[] = []
  const n = s.points.length
  s.points.forEach((p, i) => {
    if (p.rate === null) {
      if (cur.length > 1) segs.push(cur.join(' '))
      cur = []
      return
    }
    const x = n === 1 ? 50 : (i / (n - 1)) * 100
    const y = 95 - (p.rate / maxRate) * 85
    cur.push(`${x.toFixed(2)},${y.toFixed(2)}`)
  })
  if (cur.length > 1) segs.push(cur.join(' '))
  return segs
}

export function TrendBlock({
  specialistId,
  onMarkDvRefusal,
  canJudge,
  onCsv,
  onPng,
}: {
  specialistId: number
  onMarkDvRefusal: (eventId: number) => void
  canJudge: boolean
  onCsv: () => void
  onPng: () => void
}) {
  const [window_, setWindow] = useState<'8w' | '6m'>('8w')
  const [data, setData] = useState<TrendResponse | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const ac = new AbortController()
    setData(null)
    setError(null)
    getTrend(specialistId, window_, ac.signal)
      .then(setData)
      .catch(e => { if (!ac.signal.aborted) setError(String((e as Error)?.message ?? e)) })
    return () => ac.abort()
  }, [specialistId, window_])

  const drawn = useMemo(() => (data ? data.series.filter(hasLine) : []), [data])
  const maxRate = useMemo(() => {
    const rates = drawn.flatMap(s => s.points.map(p => p.rate)).filter((r): r is number => r !== null)
    return rates.length ? Math.max(...rates, 1) : 1
  }, [drawn])
  const periods = useMemo(() => data?.series[0]?.points.map(p => p.period) ?? [], [data])
  const start = periods[0]
  const endExclusive = useMemo(() => {
    if (!periods.length) return undefined
    const last = new Date(periods[periods.length - 1])
    last.setUTCDate(last.getUTCDate() + (window_ === '8w' ? 7 : 30))
    return last.toISOString() // ist-lint-exempt: non-display — exclusive trend range boundary for chart positioning.
  }, [periods, window_])
  const provisionalPct = periods.length > 1 ? 100 / periods.length : 0

  return (
    <section className="ui-card er-card" aria-label="VPP trend">
      <div className="er-card-head">
        <h2>2 · VPP trend by segment</h2>
        <div className="er-toggle" role="group" aria-label="Trend window">
          <button type="button" aria-pressed={window_ === '8w'} onClick={() => setWindow('8w')}>8 weeks · weekly</button>
          <button type="button" aria-pressed={window_ === '6m'} onClick={() => setWindow('6m')}>6 months · monthly</button>
        </div>
      </div>
      {error ? <div className="er-error">{error}</div> : null}
      {!data && !error ? <div className="er-state">Loading trend…</div> : null}
      {data ? (
        <>
          <div className="ui-legend" style={{ marginBottom: 'var(--space-md)' }}>
            {data.series.map(s => (
              <span className="ui-legend__item" key={s.key}>
                <span className="ui-legend__swatch" style={{ background: SERIES_COLOR[s.key] }} />
                {SERIES_LABEL[s.key]} · n {dash(s.n)}
                {s.needs_live_wire ? ` · ${NEEDS_LIVE_WIRE}` : hasLine(s) ? '' : ' · n too low, no line'}
                {!s.needs_live_wire ? ` · floor ${s.floor}` : ''}
              </span>
            ))}
            <span className="ui-legend__item"><span style={{ color: 'var(--text-heading)' }}>▲</span>Intervention</span>
            <span className="ui-legend__item"><span style={{ color: 'var(--magenta-500)' }}>◆</span>Difficult-vein order</span>
          </div>
          <div className="er-chart">
            <div className="er-yaxis" aria-hidden="true">
              {[4, 3, 2, 1, 0].map(i => (
                <span key={i}>{drawn.length ? ((maxRate * i) / 4).toFixed(1) : '—'}</span>
              ))}
            </div>
            <div className="er-plot">
              {drawn.length === 0 ? (
                <div className="er-plot-empty"><span>No series has enough data to draw. n too low is not zero.</span></div>
              ) : (
                <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="VPP per 1000 by period">
                  {drawn.map(s =>
                    segments(s, maxRate).map((pts, i) => (
                      <polyline
                        key={`${s.key}-${i}`}
                        points={pts}
                        fill="none"
                        stroke={SERIES_COLOR[s.key]}
                        strokeWidth="1.5"
                        vectorEffect="non-scaling-stroke"
                      />
                    )),
                  )}
                </svg>
              )}
              {periods.length ? <div className="er-provisional" style={{ width: `${provisionalPct}%` }} title="Latest period · provisional (R20)" /> : null}
              {start && endExclusive
                ? data.markers.map(m => {
                    const x = markerX(m.at, start, endExclusive)
                    if (x === null) return null
                    if (m.kind === 'dv') {
                      return (
                        <button
                          key={`dv-${m.id}`}
                          type="button"
                          className="er-marker-dv"
                          style={{ left: `${x}%` }}
                          data-classified={m.state_code === DV_CLINICAL_REFUSAL}
                          title={m.state_code === DV_CLINICAL_REFUSAL ? 'Difficult-vein order · legitimate clinical refusal' : m.label}
                          onClick={() => { if (canJudge && m.state_code !== DV_CLINICAL_REFUSAL) onMarkDvRefusal(m.id) }}
                        >◆</button>
                      )
                    }
                    return (
                      <span key={`itv-${m.id}`}>
                        <span className="er-marker-line" data-muted={m.state_code !== 2320} style={{ left: `${x}%` }} />
                        <span className="er-marker-glyph" data-muted={m.state_code !== 2320} style={{ left: `${x}%` }} title={`${m.label} · ${fmtDay(m.at)}`}>▲</span>
                      </span>
                    )
                  })
                : null}
            </div>
          </div>
          <div className="er-xaxis">
            {periods.map((p, i) => (
              <span key={p}>{fmtDay(p)}{i === periods.length - 1 ? ' provisional' : ''}</span>
            ))}
            {!periods.length ? <span>—</span> : null}
          </div>
          <div className="er-trend-foot">
            <span className="er-cap">
              Four VPP series on one axis with intervention and difficult-vein markers. A gap is a below-floor bucket, never zero.
              {data.blocked_on.length ? ` ${NEEDS_LIVE_WIRE}: ${data.blocked_on.join(', ')}. Missing values are unknown, not zero.` : ''}
            </span>
            <span className="er-links">
              <button type="button" className="er-link" onClick={onCsv}>CSV</button>
              <span aria-hidden="true">·</span>
              <button type="button" className="er-link" onClick={onPng}>PNG</button>
            </span>
          </div>
        </>
      ) : null}
    </section>
  )
}
