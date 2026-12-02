// C6 — not-selected reason dialog (design state 4). A closed reason list with a
// required free-text field on Other; saving records the reason on the row and
// the person becomes part of the natural comparator (2230; exited → 2240).
import { useState } from 'react'
import { notSelectMember, type NotSelectReason, type WaveMember } from '../../api/waves'
import { notSelectedProblem, value } from './wavesHelpers'

const REASONS: Array<{ code: NotSelectReason; label: string }> = [
  { code: 'below_n_floor', label: 'Below the n floor' },
  { code: 'exited', label: 'Exited' },
  { code: 'already_in_cohort', label: 'Already in a cohort' },
]

export function NotSelectedDialog({ waveId, waveTitle, member, onClose, onSaved }: {
  waveId: number
  waveTitle: string
  member: WaveMember
  onClose: () => void
  onSaved: () => void
}): React.JSX.Element {
  const [reason, setReason] = useState<NotSelectReason | null>(null)
  const [text, setText] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const problem = notSelectedProblem(reason, text)

  async function save() {
    if (problem || !reason || saving) return
    setSaving(true)
    setError(null)
    try {
      await notSelectMember(waveId, member.member_id, { reason_code: reason, reason_text: reason === 'other' ? text.trim() : undefined })
      onSaved()
    } catch (e) {
      setError(String((e as Error)?.message ?? e))
      setSaving(false)
    }
  }

  return (
    <>
      <div className="wv-overlay" onClick={onClose} />
      <div className="wv-dialog" role="dialog" aria-labelledby="not-selected-title">
        <div>
          <h2 id="not-selected-title">Not selected · reason required</h2>
          <p>The reason is recorded on the row. This person becomes part of the natural comparator for this wave.</p>
          <p>{waveTitle} · {value(member.name)} <span className="wv-mono">EMP {value(member.emp_id ?? member.specialist_id)}</span></p>
        </div>
        <div className="wv-reason-list">
          {REASONS.map(r => (
            <label key={r.code} className="wv-reason">
              <input type="radio" name="ns-reason" checked={reason === r.code} onChange={() => setReason(r.code)} />
              <span>{r.label}</span>
            </label>
          ))}
          <label className={reason === 'other' ? 'wv-reason wv-reason--active' : 'wv-reason'}>
            <input type="radio" name="ns-reason" checked={reason === 'other'} onChange={() => setReason('other')} />
            <span className="wv-reason-other">Other
              {reason === 'other' && (
                <input className="ui-input ui-input--sm" placeholder="Required when Other is chosen" value={text} onChange={e => setText(e.target.value)} />
              )}
            </span>
          </label>
        </div>
        {error && <p className="wv-error">{error}</p>}
        <div className="wv-sheet-actions">
          <button type="button" className="ui-btn ui-btn--secondary" onClick={onClose}>Cancel</button>
          <button type="button" className="ui-btn ui-btn--primary" disabled={!!problem || saving} onClick={save}>Save reason</button>
        </div>
      </div>
    </>
  )
}
