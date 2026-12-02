/**
 * V2-specialist C10 — trainer-request Acquire sheet + the pending-request row with
 * withdraw/decline (both require a terminal reason). Sheet pattern from state 2 of
 * specs/217-specialist-360-v2/design/V2-specialist.html (vendored pack).
 * design-gate: ignore — implements the vendored pack in specs/217-specialist-360-v2/design/.
 *
 * This screen owns Acquire (4020) and the decline (4040) / withdraw (4030) terminal
 * moves invoked from the record; the pending-queue surface is V2-VISIT's (R58).
 * 4050 (closed by intervention) is V2-LOG's and is never written from here.
 */
import { useState } from 'react'
import {
  acquireTrainerRequest,
  declineTrainerRequest,
  withdrawTrainerRequest,
  type TrainerRequestRow,
} from '../../api/specialistRecord'
import { TR_ACTIVE, TR_STATE_LABEL, fmtDay } from './recordHelpers'
import { SheetShell } from './SheetShell'

export function TrainerRequestSheet({
  specialistId,
  onClose,
  onDone,
}: {
  specialistId: number
  onClose: () => void
  onDone: () => void
}) {
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async () => {
    if (!reason.trim()) { setError('A reason is required at Acquire.'); return }
    setBusy(true)
    setError(null)
    try {
      await acquireTrainerRequest(specialistId, reason.trim())
      onDone()
    } catch (e) {
      setError(String((e as Error)?.message ?? e))
      setBusy(false)
    }
  }

  return (
    <SheetShell
      overline="Trainer request · Acquire"
      title="Request a trainer"
      intro="Raises a pending trainer request (state 4020) for this person. The visit-plan queue routes it; closing it happens when the intervention is logged in the offline training record, never here."
      onClose={onClose}
    >
      <label className="ui-field">
        <span className="ui-field__label">Why does this person need a trainer?</span>
        <textarea className="ui-input" rows={3} value={reason} onChange={e => setReason(e.target.value)} placeholder="Recorded on the request and shown in the visit-plan queue" />
      </label>
      {error ? <span className="ui-field__error">{error}</span> : null}
      <div className="er-sheet-actions">
        <button type="button" className="ui-btn ui-btn--secondary" onClick={onClose} disabled={busy}>Cancel</button>
        <button type="button" className="ui-btn ui-btn--primary" onClick={submit} disabled={busy}>Raise the request</button>
      </div>
    </SheetShell>
  )
}

export function TerminalMoveSheet({
  specialistId,
  request,
  move,
  onClose,
  onDone,
}: {
  specialistId: number
  request: TrainerRequestRow
  move: 'withdraw' | 'decline'
  onClose: () => void
  onDone: () => void
}) {
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async () => {
    if (!reason.trim()) { setError('A terminal reason is required.'); return }
    setBusy(true)
    setError(null)
    try {
      if (move === 'withdraw') await withdrawTrainerRequest(specialistId, request.request_id, reason.trim())
      else await declineTrainerRequest(specialistId, request.request_id, reason.trim())
      onDone()
    } catch (e) {
      setError(String((e as Error)?.message ?? e))
      setBusy(false)
    }
  }

  return (
    <SheetShell
      overline={`Trainer request · ${move}`}
      title={move === 'withdraw' ? 'Withdraw this request' : 'Decline this request'}
      intro={`Raised ${fmtDay(request.requested_on)} by ${request.requested_by}: "${request.reason}". The terminal reason is recorded on the request — the row stays, it is never deleted.`}
      onClose={onClose}
    >
      <label className="ui-field">
        <span className="ui-field__label">Terminal reason</span>
        <textarea className="ui-input" rows={2} value={reason} onChange={e => setReason(e.target.value)} placeholder="Required — recorded on the request" />
      </label>
      {error ? <span className="ui-field__error">{error}</span> : null}
      <div className="er-sheet-actions">
        <button type="button" className="ui-btn ui-btn--secondary" onClick={onClose} disabled={busy}>Cancel</button>
        <button type="button" className="ui-btn ui-btn--primary" onClick={submit} disabled={busy}>
          {move === 'withdraw' ? 'Withdraw (4030)' : 'Decline (4040)'}
        </button>
      </div>
    </SheetShell>
  )
}

export function TrainerRequestList({
  rows,
  canTerminal,
  onMove,
}: {
  rows: TrainerRequestRow[]
  canTerminal: boolean
  onMove: (request: TrainerRequestRow, move: 'withdraw' | 'decline') => void
}) {
  if (rows.length === 0) return null
  return (
    <div className="er-requests" aria-label="Trainer requests">
      {rows.map(r => (
        <div className="er-request" key={r.request_id}>
          <span>
            Trainer request · {TR_STATE_LABEL[r.state_code] ?? r.state_code} · raised {fmtDay(r.requested_on)} by {r.requested_by}
            {r.terminal_reason ? ` · ${r.terminal_reason}` : ''}
          </span>
          {r.state_code === TR_ACTIVE && canTerminal ? (
            <span className="er-row-actions">
              <button type="button" className="er-link" onClick={() => onMove(r, 'withdraw')}>Withdraw</button>
              <button type="button" className="er-link" onClick={() => onMove(r, 'decline')}>Decline</button>
            </span>
          ) : null}
        </div>
      ))}
    </div>
  )
}
