// DeclineSheet.tsx — bottom sheet for declining a trainer request (pack C11c,
// design state 5). Reason is required (R58); Confirm stays disabled while blank.
// 403 / 409 / 422 from the API surface verbatim.
// design-gate: ignore — port of specs/217-specialist-360-v2/design/V2-VISIT.html.
import { useState } from 'react'
import { declineRequest } from '../../api/visit'
import { errorText } from './floor'

interface Props {
  requestId: number
  onDone: () => void
  onCancel: () => void
}

export function DeclineSheet({ requestId, onDone, onCancel }: Props): React.JSX.Element {
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const blank = reason.trim().length === 0

  const submit = async () => {
    if (blank) return
    setBusy(true)
    setError(null)
    try {
      await declineRequest(requestId, reason.trim())
      onDone()
    } catch (e) {
      setError(errorText(e))
      setBusy(false)
    }
  }

  return (
    <div className="vt-sheet-wrap" role="dialog" aria-modal="true" aria-labelledby="vt-decline-title">
      <div className="vt-sheet">
        <span className="vt-sheet-grip" />
        <div>
          <h2 id="vt-decline-title">Decline request</h2>
          <p className="vt-caption">The request stays in the list as declined, with this reason visible to the requester.</p>
        </div>
        <label>
          <span>Reason <span className="vt-danger">required</span></span>
          <textarea rows={2} value={reason} onChange={e => setReason(e.target.value)} disabled={busy} />
        </label>
        {error && <p className="vt-error" style={{ padding: 0 }}>{error}</p>}
        <div className="vt-sheet-actions">
          <button type="button" className="vt-btn vt-btn--primary" disabled={blank || busy} onClick={() => void submit()}>Confirm decline</button>
          <button type="button" className="vt-btn vt-btn--secondary" disabled={busy} onClick={onCancel}>Cancel</button>
        </div>
      </div>
    </div>
  )
}
