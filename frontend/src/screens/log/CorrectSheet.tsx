// V2-LOG C9d — Correct sheet: supersession form (E5), never edit-in-place.
// Design: specs/217-specialist-360-v2/design/V2-LOG.html state 4.
// design-gate: ignore — vendored pack in specs/217-specialist-360-v2/design/.
import { useState } from 'react'
import { ApiPostError } from '../../api/client'
import { postCorrection, type CourseKind, type LogAttendee } from '../../api/log'
import { enqueueCorrection, type CorrectionRequest } from '../../lib/offlineOutbox'

export function CorrectSheet({
  attendee,
  courseKind,
  maxScore,
  online,
  onClose,
  onDone,
}: {
  attendee: LogAttendee
  courseKind: CourseKind
  maxScore: number | null
  online: boolean
  onClose: () => void
  onDone: (outcome: 'saved' | 'queued' | 'conflict') => void
}) {
  const [attended, setAttended] = useState(attendee.attended)
  const [result, setResult] = useState<CorrectionRequest['result']>(attendee.result)
  const [score, setScore] = useState<number | null>(attendee.score)
  const [remark, setRemark] = useState(attendee.remark ?? '')
  const [voidReason, setVoidReason] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const resultOk = !attended || (courseKind === 'certifying' ? result === 'pass' || result === 'fail' : result === 'done' && remark.trim() !== '')
  const canSubmit = voidReason.trim() !== '' && resultOk && !busy

  const body: CorrectionRequest = {
    attended,
    result: attended ? result : null,
    score,
    remark: remark.trim() === '' ? null : remark,
    void_reason: voidReason.trim(),
  }

  const submit = async () => {
    if (!canSubmit || attendee.attendance_id === null) return
    setBusy(true)
    setError(null)
    if (!online) {
      enqueueCorrection(attendee.attendance_id, crypto.randomUUID(), body)
      onDone('queued')
      return
    }
    try {
      await postCorrection(attendee.attendance_id, body)
      onDone('saved')
    } catch (e) {
      if (e instanceof ApiPostError && e.status === 409) {
        onDone('conflict') // already superseded — caller refetches and shows the latest tip
        return
      }
      setError((e as Error).message)
      setBusy(false)
    }
  }

  return (
    <>
      <div className="log-scrim" onClick={onClose} />
      <div className="log-sheet" role="dialog" aria-label="Correct this attendance">
        <div className="log-sheet-grip" />
        <div>
          <h2>Correct this attendance</h2>
          <div className="log-caption">
            {attendee.name} <code>{attendee.emp_id}</code> · The original row is superseded, never edited.
          </div>
        </div>
        <div>
          <div className="log-label">Attended</div>
          <div className="log-controls" style={{ background: 'transparent', borderTop: 0, padding: 0 }}>
            <button type="button" className={attended ? 'is-selected' : ''} onClick={() => setAttended(true)}>Yes</button>
            <button type="button" className={!attended ? 'is-selected' : ''} onClick={() => { setAttended(false); setResult(null) }}>No</button>
          </div>
        </div>
        {attended && (
          <div>
            <div className="log-label">Result</div>
            <div className="log-controls" style={{ background: 'transparent', borderTop: 0, padding: 0 }}>
              {courseKind === 'certifying' ? (
                <>
                  <button type="button" className={result === 'pass' ? 'is-pass' : ''} onClick={() => setResult('pass')}>Pass</button>
                  <button type="button" className={result === 'fail' ? 'is-fail' : ''} onClick={() => setResult('fail')}>Fail</button>
                </>
              ) : (
                <button type="button" className={result === 'done' ? 'is-pass' : ''} onClick={() => setResult('done')}>Done</button>
              )}
              <label className="log-score">marks out of {maxScore ?? '—'}
                <input
                  type="number"
                  min={0}
                  max={maxScore ?? undefined}
                  value={score ?? ''}
                  onChange={e => setScore(e.target.value === '' ? null : Number(e.target.value))}
                />
              </label>
            </div>
          </div>
        )}
        {courseKind === 'non_certifying' && attended && (
          <textarea placeholder="Remark (required)" value={remark} onChange={e => setRemark(e.target.value)} />
        )}
        <div>
          <div className="log-label">Reason for the correction <span style={{ color: 'var(--log-red)' }}>required</span></div>
          <textarea placeholder="Why the original row was wrong" value={voidReason} onChange={e => setVoidReason(e.target.value)} />
        </div>
        {error && <div className="log-error">{error}</div>}
        <div className="log-sheet-actions">
          <button type="button" className="log-cancel" onClick={onClose}>Cancel</button>
          <button type="button" className="log-supersede" disabled={!canSubmit} onClick={submit}>Supersede row</button>
        </div>
      </div>
    </>
  )
}
