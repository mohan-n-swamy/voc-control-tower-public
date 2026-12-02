/**
 * V2-specialist C7 — interventions and outcomes table (read), newest first.
 * Implements section 4 of specs/217-specialist-360-v2/design/V2-specialist.html (vendored pack).
 * design-gate: ignore — implements the vendored pack in specs/217-specialist-360-v2/design/.
 *
 * R65: "Log intervention" is a HAND-OFF to V2-LOG (#log/new?specialist={id}); there is no
 * in-place emit sheet on this screen. Row actions open the append-only sheets (C8/C9).
 * enough_data=false renders "not enough data" hatched — never an invented after-rate.
 */
import type { InterventionRow, InterventionsResponse } from '../../api/specialistRecord'
import { ITV_NOT_INTERVENTION, ITV_SUPERSEDED, SOURCE_LABEL, dash, fmtDate, fmtDay, logHandoffHash, rate } from './recordHelpers'

function BeforeAfter({ r, floor }: { r: InterventionRow; floor: number }) {
  if (!r.enough_data) {
    return <td className="er-capcell er-hatch">not enough data · {r.after_n} of {floor} completed orders since</td>
  }
  return (
    <td className="er-tab">
      {rate(r.before_rate)} → {rate(r.after_rate)} (n {dash(r.before_n)}, n {dash(r.after_n)})
    </td>
  )
}

export function InterventionsTable({
  data,
  specialistId,
  canWrite,
  onCorrect,
  onMarkNotIntervention,
  loading,
  error,
}: {
  data: InterventionsResponse | null
  specialistId: number
  canWrite: boolean
  onCorrect: (row: InterventionRow) => void
  onMarkNotIntervention: (row: InterventionRow) => void
  loading: boolean
  error: string | null
}) {
  return (
    <section className="ui-card er-card" aria-label="Interventions and outcomes">
      <div className="er-card-head">
        <h2>4 · Interventions and outcomes</h2>
        <div className="er-filters">
          <span className="er-cap">Opens the offline training record with this person pre-ticked. There is no sheet here.</span>
          <a className="ui-btn ui-btn--primary" href={`#${logHandoffHash(specialistId)}`}>Log intervention</a>
        </div>
      </div>
      {error ? <div className="er-error">{error}</div> : null}
      {loading ? <div className="er-state">Loading interventions…</div> : null}
      {data && data.rows.length === 0 ? <div className="er-state">No interventions logged for this FieldSpecialist.</div> : null}
      {data && data.rows.length > 0 ? (
        <div className="er-table-wrap">
          <table className="er-table">
            <thead>
              <tr>
                <th>Date</th>
                <th>Course / type</th>
                <th>Remark</th>
                <th>Source</th>
                <th>Trainer</th>
                <th>Before → after (n)</th>
                <th className="er-r">Row</th>
              </tr>
            </thead>
            <tbody>
              {data.rows.map(r => {
                if (r.state_code === ITV_SUPERSEDED) {
                  return (
                    <tr key={r.intervention_id} data-state="2360">
                      <td className="er-struck">{fmtDay(r.occurred_on)}</td>
                      <td className="er-struck">{r.type}</td>
                      <td colSpan={4} className="er-capcell">
                        corrected on {fmtDate(r.corrected_on)} · superseded by the row above
                        {r.reattributed_to ? ` · re-attributed to FieldSpecialist ${r.reattributed_to}` : ''}
                        {r.void_reason ? ` · ${r.void_reason}` : ''}
                      </td>
                      <td className="er-r er-capcell">—</td>
                    </tr>
                  )
                }
                if (r.state_code === ITV_NOT_INTERVENTION) {
                  return (
                    <tr key={r.intervention_id} data-state="2330">
                      <td>{fmtDay(r.occurred_on)}</td>
                      <td>{r.type}</td>
                      <td colSpan={4} className="er-capcell" title={r.void_reason ?? undefined}>
                        Marked not an intervention on {fmtDate(r.logged_at)}. The row stays and leaves the verdict.
                      </td>
                      <td className="er-r er-capcell">—</td>
                    </tr>
                  )
                }
                return (
                  <tr key={r.intervention_id} data-state="2320">
                    <td>{fmtDay(r.occurred_on)}</td>
                    <td className="er-strong">
                      {r.type}
                      {r.reattributed_from ? <span className="er-cap"> · re-attributed from FieldSpecialist {r.reattributed_from}</span> : null}
                    </td>
                    <td>{dash(r.remark)}</td>
                    <td>
                      <span className="ui-badge" style={{ color: 'var(--neutral-150)', background: r.source === 'in_person' ? 'var(--surface-accent-soft)' : 'var(--surface-inset)' }}>
                        {SOURCE_LABEL[r.source] ?? r.source}
                      </span>
                    </td>
                    <td>
                      {dash(r.trainer_name)} <span className="er-mono-inline er-cap">EMP {dash(r.trainer_emp_id)}</span>
                    </td>
                    <BeforeAfter r={r} floor={data.floor} />
                    <td className="er-r er-capcell">
                      {canWrite ? (
                        <span className="er-row-actions">
                          <button type="button" className="er-link" onClick={() => onCorrect(r)}>Correct</button>
                          <button type="button" className="er-link" onClick={() => onMarkNotIntervention(r)}>Not an intervention</button>
                        </span>
                      ) : (
                        '—'
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      ) : null}
      {data ? (
        <div className="er-caps">
          <span className="er-cap">Suppressed means the denominator is short, not that the rate is zero and not that the intervention failed.</span>
        </div>
      ) : null}
    </section>
  )
}
