// C7b — Cohorts by city (R45): two tabs of equal standing. Translation of
// design/V2-REPORT.html (vendored auteur pack, sibling tree — design-gate: ignore).
// Tenure cohorts read the fact table (series dimension=city_tenure); Training cohorts
// read V2-WAVES / V2-EFFECT — never recomputed here, never TrainingAcademy.* as SoT, never a
// pass mark. Until the cohort tables (migration 200) and those endpoints are
// populated, every Training cell is an em dash with the locked caption — a designed
// state, not an error.
import { useState } from 'react'
import type { ReportSeriesResponse } from '../../api/report'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
import { CELL_NOT_WIRED, type ReportDrill } from './reportDrill'
import { cellText, fmtInt } from './reportHelpers'

export const TRAINING_NOT_WIRED = `${NEEDS_LIVE_WIRE}: cohort tables (S1). Missing counts are unknown, not zero.`

interface Props {
  tenureSeries: ReportSeriesResponse | null
  tenureError: string | null
  /** Bound to the tenure series (dimension=city_tenure). That dimension has no key in
   *  the closed DRILL_KEYS vocabulary, so every link here states that reason. */
  drill: ReportDrill
}

const TRAINING_COLS = ['Cohort', 'Wave', 'Members', 'Certified (MPLE)', 'Certified (in-person)', 'Pooled VPP before', 'Pooled VPP after']

export function CohortsByCity({ tenureSeries, tenureError, drill }: Props) {
  const [tab, setTab] = useState<'tenure' | 'training'>('tenure')
  const latest = tenureSeries?.periods[0] ?? null
  const rows = latest?.rows ?? []

  return (
    <div className="rpt-card">
      <p className="rpt-card-h" style={{ marginBottom: 12.9 }}>Cohorts by city, at the active scope</p>
      <div className="rpt-tabs" role="tablist">
        <button type="button" role="tab" aria-selected={tab === 'tenure'} className={tab === 'tenure' ? 'on' : undefined} onClick={() => setTab('tenure')}>
          Tenure cohorts
        </button>
        <button type="button" role="tab" aria-selected={tab === 'training'} className={tab === 'training' ? 'on' : undefined} onClick={() => setTab('training')}>
          Training cohorts
        </button>
        <span>two tabs of equal standing</span>
      </div>
      {tab === 'tenure' ? (
        <>
          <table className="rpt-mini">
            <thead>
              <tr>
                <th className="l">Tenure bucket</th>
                <th>VPP / 1000</th>
                <th>MPP / 1000</th>
                <th>Hematoma / 1000</th>
                <th>n (orders)</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr>
                  <td className="l" colSpan={5}>
                    <span className="dash">{tenureError ?? (tenureSeries ? 'No completed orders in this window at this scope.' : '—')}</span>
                  </td>
                </tr>
              ) : (
                rows.map((r) => {
                  const get = (id: string) => r.cells.find((c) => c.metric_id === id)
                  const orders = get('orders-completed')
                  return (
                    <tr key={r.dim_value ?? 'total'}>
                      <td className="name">{r.dim_value ?? '—'}</td>
                      {['vpp-per-1000', 'mpp-per-1000', 'hematoma-per-1000'].map((id) => {
                        const c = get(id)
                        const t = c ? cellText(c) : { text: '—', kind: 'dash' as const }
                        return <td key={id}>{t.kind === 'value' ? t.text : <span className={t.kind}>{t.text}</span>}</td>
                      })}
                      <td>
                        {orders && orders.value !== null ? fmtInt(orders.value) : <span className="dash">—</span>}{' '}
                        {(() => {
                          const link = latest && orders && orders.wire_state === 'live' ? drill(latest, r.dim_value, 'orders-completed', 'numerator') : { blocked: CELL_NOT_WIRED }
                          return 'href' in link ? (
                            <a className="rpt-drill" href={link.href} title="open the underlying rows">
                              → rows
                            </a>
                          ) : (
                            <span className="rpt-drill" aria-disabled="true" title={`${NEEDS_LIVE_WIRE}: ${link.blocked}`}>
                              → rows
                            </span>
                          )
                        })()}
                      </td>
                    </tr>
                  )
                })
              )}
            </tbody>
          </table>
          <p className="rpt-card-foot">
            The 8 metrics by tenure bucket × city, weekly and monthly — latest period shown{latest ? ` (${latest.period_label})` : ''}; the
            CSV carries every period.
          </p>
        </>
      ) : (
        <>
          <table className="rpt-mini">
            <thead>
              <tr>
                {TRAINING_COLS.map((c, i) => (
                  <th key={c} className={i < 2 ? 'l' : undefined}>
                    {c}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {[0, 1, 2, 3].map((i) => (
                <tr key={i}>
                  {TRAINING_COLS.map((c, j) => (
                    <td key={c} className={j < 2 ? 'l' : undefined}>
                      <span className="dash">—</span>
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          <p className="rpt-card-foot wide">
            Certified (MPLE) and certified (in-person) are separate columns and are never blended: the two streams do not mix at
            source and meet only per person. {TRAINING_NOT_WIRED} — read from V2-WAVES / V2-EFFECT once populated, never
            recomputed here.
          </p>
        </>
      )}
    </div>
  )
}
