// C8a/C8b — existing close confirmation, reviewing saved V2-LOG evidence.
// Training and corrections are recorded once in V2-LOG; close writes no training rows.
import { useMemo, useState } from 'react'
import type { CloseBody, WaveMember, WaveRow } from '../../api/waves'
import { buildCloseBody, fmtDay, hasSavedTraining, value, waveLogHref } from './wavesHelpers'

export function CloseWaveConfirm({ wave, members, onClose, onSubmit }: {
  wave: Pick<WaveRow, 'wave_id' | 'delivery_mode' | 'cohort_name' | 'wave_no' | 'badge_label' | 'trained_on_planned' | 'course_name'>
  members: WaveMember[]
  onClose: () => void
  onSubmit: (body: CloseBody) => Promise<void>
}): React.JSX.Element {
  const confirmed = useMemo(() => members.filter(m => m.state_code === 2220), [members])
  const [trainedOn, setTrainedOn] = useState(wave.trained_on_planned?.slice(0, 10) ?? '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const inPerson = wave.delivery_mode === 'in_person'
  const body = buildCloseBody(wave.delivery_mode, trainedOn, confirmed)
  const canSave = body !== null && !saving
  const missing = confirmed.filter(m => !hasSavedTraining(m)).length
  const savedDate = confirmed.map(m => m.offline_attendance?.attended_on).filter((d): d is string => !!d).sort().at(-1)

  async function save() {
    if (!body || saving) return
    setSaving(true)
    setError(null)
    try {
      await onSubmit(body)
    } catch (e) {
      setError(String((e as Error)?.message ?? e))
      setSaving(false)
    }
  }

  return (
    <>
      <div className="wv-overlay" onClick={onClose} />
      <div className="wv-dialog" role="dialog" aria-labelledby="close-wave-title" style={inPerson ? { width: 640 } : undefined}>
        <div className="wv-sheet-overline wv-sheet-overline--danger">Cannot be undone</div>
        <h2 id="close-wave-title">Close {wave.badge_label} wave {wave.wave_no}</h2>
        <p className="wv-dialog-body-sm">
          Closing archives this wave. Saved training records stay unchanged; corrections supersede.
        </p>
        {!inPerson && <div className="wv-note">Online wave — no intervention batch is written at close; completions arrive from the MPLE stream.</div>}
        {!inPerson && <label className="ui-field">
          <span className="ui-field__label">Training date</span>
          <input type="date" min="2026-01-01" className="ui-input" value={trainedOn} onChange={e => setTrainedOn(e.target.value)} />
        </label>}
        {inPerson && (
          <>
            <div className="wv-sheet-note">Training date comes from the latest saved session: {fmtDay(savedDate)}. Closing adds no training records or interventions.</div>
            <div className="wv-scroll-x">
              <table>
                <thead><tr><th>Name</th><th>Date</th><th>Saved result</th><th>Score</th></tr></thead>
                <tbody>
                  {confirmed.map(m => (
                    <tr key={m.specialist_id}>
                      <td className="wv-strong">{value(m.name)} <span className="wv-mono">EMP {value(m.emp_id)}</span></td>
                      <td>{fmtDay(m.offline_attendance?.attended_on)}</td>
                      <td>{hasSavedTraining(m) ? (m.offline_attendance?.attended === false ? 'Absent' : m.offline_attendance?.result) : 'Not recorded'}</td>
                      <td>{value(m.offline_attendance?.score)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {(missing > 0 || confirmed.length === 0) && <p className="wv-error">{missing > 0 ? `${missing} confirmed members still need saved attendance and results.` : 'Confirm members and record their training before closing.'}</p>}
            {(missing > 0 || confirmed.length === 0) && (wave.course_name ? <a className="ui-btn ui-btn--secondary" href={waveLogHref(wave)}>Record training</a> : <p className="wv-error">Configure the wave course before recording training.</p>)}
          </>
        )}
        {error && <p className="wv-error">{error}</p>}
        <div className="wv-sheet-actions">
          <button type="button" className="ui-btn ui-btn--secondary" onClick={onClose}>Cancel</button>
          <button type="button" className="ui-btn ui-btn--primary" disabled={!canSave} onClick={save}>Close wave</button>
        </div>
      </div>
    </>
  )
}
