/**
 * V2-specialist C6 — exposure bars: this FieldSpecialist's segment share of draws vs the hub's.
 * Implements section 3 of specs/217-specialist-360-v2/design/V2-specialist.html (vendored pack).
 * design-gate: ignore — implements the vendored pack in specs/217-specialist-360-v2/design/.
 * A null share renders as an em dash and an EMPTY meter track, never 0%.
 */
import { useEffect, useState } from 'react'
import { getExposure, type ExposureResponse, type ExposureSlice } from '../../api/specialistRecord'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
import { dash, pct } from './recordHelpers'

function Bar({ title, slice }: { title: string; slice: ExposureSlice }) {
  const width = slice.share === null ? 0 : Math.min(100, Math.round(slice.share * 100))
  return (
    <div>
      <div className="er-exp-row">
        <span className="er-exp-title">{title}</span>
        <span className="er-tab">
          {pct(slice.share)} ({dash(slice.numerator)} of {dash(slice.denominator || null)})
          {slice.needs_live_wire ? ` · ${NEEDS_LIVE_WIRE}` : ''}
        </span>
      </div>
      <div className="ui-meter" style={{ marginTop: 6 }} role="img" aria-label={`${title}: ${pct(slice.share)}`}>
        {slice.share !== null ? <div className="ui-meter__fill" style={{ width: `${width}%`, background: 'var(--accent)' }} /> : null}
      </div>
      <div className="er-exp-hub"><span>Hub share</span><span className="er-tab">{pct(slice.hub_share)}</span></div>
    </div>
  )
}

export function ExposureBars({ specialistId }: { specialistId: number }) {
  const [data, setData] = useState<ExposureResponse | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const ac = new AbortController()
    setData(null)
    setError(null)
    getExposure(specialistId, ac.signal)
      .then(setData)
      .catch(e => { if (!ac.signal.aborted) setError(String((e as Error)?.message ?? e)) })
    return () => ac.abort()
  }, [specialistId])

  return (
    <section className="ui-card er-card" aria-label="Exposure">
      <div className="er-card-head">
        <h2>3 · Exposure, this FieldSpecialist against the hub</h2>
        <span className="er-cap">Exposure explains a rate, it does not excuse it.</span>
      </div>
      {error ? <div className="er-error">{error}</div> : null}
      {!data && !error ? <div className="er-state">Loading exposure…</div> : null}
      {data ? (
        <div className="er-exposure">
          <Bar title="Pediatric share of draws" slice={data.pediatric} />
          <Bar title="Geriatric share" slice={data.geriatric} />
          <Bar title="Difficult-vein share" slice={data.dv} />
        </div>
      ) : null}
    </section>
  )
}
