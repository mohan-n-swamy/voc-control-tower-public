/**
 * V2-specialist C11 — the R62 training record: per-course state header + one dual-stream
 * attempts table (MPLE / in-person), newest first, READ-ONLY. No edit affordance.
 * Implements section 5 of specs/217-specialist-360-v2/design/V2-specialist.html (vendored pack).
 * design-gate: ignore — implements the vendored pack in specs/217-specialist-360-v2/design/.
 * R61: result is the trainer's call / MPLE ladder level displayed as-is — nothing here
 * computes pass or fail from marks.
 */
import { useEffect, useState } from 'react'
import { getTrainingRecord, type TrainingRecordResponse } from '../../api/specialistRecord'
import { fmtISTDate } from '../../lib/time'
import { COURSE_STATE_LABEL, STREAM_LABEL, dash, fmtDate, fmtDay } from './recordHelpers'

function stateBadgeStyle(state: string): React.CSSProperties {
  if (state === 'valid') return { color: 'light-dark(var(--neutral-150), var(--text-body))', background: 'var(--surface-success-soft)' }
  if (state === 'due' || state === 'failed') return { color: 'light-dark(var(--red-700), var(--text-danger))', background: 'var(--surface-danger-soft)' }
  return { color: 'light-dark(var(--neutral-150), var(--text-body))', background: 'var(--surface-inset)' }
}

export function TrainingRecordBlock({ specialistId, heading = '5 · Training record' }: { specialistId: number; heading?: string }) {
  const [data, setData] = useState<TrainingRecordResponse | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const ac = new AbortController()
    setData(null)
    setError(null)
    getTrainingRecord(specialistId, ac.signal)
      .then(record => { if (!ac.signal.aborted) setData(record) })
      .catch(e => { if (!ac.signal.aborted) setError(String((e as Error)?.message ?? e)) })
    return () => ac.abort()
  }, [specialistId])

  const mpleCount = data?.attempts.filter(a => a.stream === 'mple').length ?? 0
  const inPersonCount = data?.attempts.filter(a => a.stream === 'in_person').length ?? 0

  return (
    <section className="ui-card er-card" aria-label="Training record">
      <div className="er-card-head">
        <h2>{heading}</h2>
        <span className="er-cap">Read-only. Written by the offline training record and by TrainingAcademy; never edited here.</span>
      </div>
      {error ? <div className="er-error">{error}</div> : null}
      {!data && !error ? <div className="er-state">Loading training record…</div> : null}
      {data ? (
        <>
          <div className="er-course-states">
            {data.course_states.length === 0 ? (
              <span className="er-cap">No mandatory course is mapped to this designation yet — the certification view has no row for this person.</span>
            ) : (
              data.course_states.map(cs => (
                <span className="er-course-state" key={cs.course}>
                  {cs.course}{' '}
                  <span className="ui-badge" style={stateBadgeStyle(cs.state)}>
                    {cs.state === 'valid' ? `Valid to ${fmtDate(cs.valid_until)}` : COURSE_STATE_LABEL[cs.state] ?? cs.state}
                  </span>
                </span>
              ))
            )}
            <span className="er-course-foot">Attempts (MPLE) {mpleCount} · attempts (in-person) {inPersonCount}. Includes corrected history.</span>
          </div>
          {data.attempts.length === 0 ? (
            <div className="er-state">No attempts on either stream yet. Empty is empty — nothing is invented here.</div>
          ) : (
            <div className="er-table-wrap">
              <table className="er-table">
                <thead>
                  <tr>
                    <th>Date</th><th>Place</th><th>Course</th><th>Stream</th><th>Trainer</th><th>Result</th>
                    <th className="er-r">Marks</th><th>Valid until</th>
                  </tr>
                </thead>
                <tbody>
                  {data.attempts.map((a, i) =>
                    a.struck ? (
                      <tr key={i} data-struck="true">
                        <td className="er-struck">{fmtDay(a.occurred_on)}</td>
                        <td colSpan={6} className="er-capcell">corrected on {fmtISTDate(a.corrected_on)} · superseded by a later attempt row</td>
                        <td>{dash(a.valid_until && fmtDate(a.valid_until))}</td>
                      </tr>
                    ) : (
                      <tr key={i}>
                        <td>{fmtDay(a.occurred_on)}</td>
                        <td>{dash(a.place)}</td>
                        <td className="er-head">{a.course}</td>
                        <td>
                          <span className="ui-badge" style={{ color: a.stream === 'mple' ? 'light-dark(var(--blue-700), var(--chart-3))' : 'light-dark(var(--neutral-150), var(--text-body))', background: a.stream === 'mple' ? 'var(--surface-info-soft)' : 'var(--surface-accent-soft)' }}>
                            {STREAM_LABEL[a.stream]}
                          </span>
                        </td>
                        <td>
                          {a.stream === 'mple' ? (
                            <span className="er-cap">no trainer, self-paced</span>
                          ) : (
                            <>{dash(a.trainer_name)} <span className="er-mono-inline er-cap">EMP {dash(a.trainer_emp_id)}</span></>
                          )}
                        </td>
                        <td>{dash(a.result)}</td>
                        <td className="er-r er-tab">{dash(a.score)}</td>
                        <td>{a.valid_until ? fmtDate(a.valid_until) : '—'}</td>
                      </tr>
                    ),
                  )}
                </tbody>
              </table>
            </div>
          )}
          <div className="er-caps">
            <span className="er-cap">
              MPLE is online and mirrored in TrainingAcademy; in-person is training_offline, written only by the offline training
              record. The two streams never mix at source and meet only on this person.
            </span>
          </div>
        </>
      ) : null}
    </section>
  )
}
