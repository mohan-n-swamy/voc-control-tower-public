/**
 * "Request trainer visit" confirmation sheet (C6, design state 5) — implemented
 * FROM specs/217-specialist-360-v2/design/V2-SCORECARD.html. design-gate: ignore
 *
 * Save is DISABLED with the exact caption "write path lands with V2-specialist"
 * until V2-specialist's Acquire endpoint (entity 39b) ships — this slice never
 * writes specialist_wbr.trainer_request itself (lld §1 "Writes: NONE").
 */
import { useState } from 'react'

// Closed reason vocabulary from the design artboard (blank rejected at Acquire).
const REASONS = [
  'Repeated painful pricks',
  'Hematoma cluster',
  'Technique refresh after complaint',
  'Grooming or conduct',
  'Induction follow-up',
]

interface TrainerRequestSheetProps {
  specialistId: string
  specialistLabel?: string | null
  scopeLabel: string
  requestedBy: string | null
  onClose: () => void
}

export function TrainerRequestSheet({ specialistId, specialistLabel, scopeLabel, requestedBy, onClose }: TrainerRequestSheetProps) {
  const [reason, setReason] = useState('')
  const [note, setNote] = useState('')
  const [dueDate, setDueDate] = useState('')

  return (
    <>
      <div className="sc-sheet-backdrop" onClick={onClose} />
      <div className="sc-sheet sc-root" role="dialog" aria-modal="true" aria-label="Request a trainer visit">
        <div className="sc-sheet__head">
          <div>
            <h2>Request a trainer visit</h2>
            <p>Save writes a pending request onto Visit plan → Pending trainer requests. It does not schedule the visit.</p>
          </div>
          <button type="button" className="sc-btn" aria-label="Close" onClick={onClose}>
            Close
          </button>
        </div>
        <div className="sc-sheet__body">
          <label>
            <span>FieldSpecialist</span>
            <output>
              <span className="sc-mono">{specialistId}</span>
              {specialistLabel && <span>{specialistLabel}</span>}
              <span className="sc-muted">pre-filled from the row</span>
            </output>
          </label>
          <label>
            <span>
              Reason<span className="sc-required">required</span>
            </span>
            <select value={reason} onChange={e => setReason(e.target.value)}>
              <option value="">Select a reason</option>
              {REASONS.map(r => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span>Note to the trainer</span>
            <textarea
              rows={3}
              placeholder="What the trainer should watch on the visit"
              value={note}
              onChange={e => setNote(e.target.value)}
            />
          </label>
          <label>
            <span>Scope</span>
            <output>
              {scopeLabel.replace(/^Scope: /, '')}
              <span className="sc-muted">pre-filled</span>
            </output>
          </label>
          <label>
            <span>Requested by</span>
            <output>
              <span className="sc-mono">{requestedBy ?? '—'}</span>
              <span className="sc-muted">the caller</span>
            </output>
          </label>
          <label>
            <span>Due date</span>
            <input type="date" className="sc-mono" value={dueDate} onChange={e => setDueDate(e.target.value)} />
          </label>
        </div>
        <div className="sc-sheet__foot">
          {/* Never a local POST or a sample request id while Acquire is absent (C6 STOP). */}
          <button type="button" className="sc-btn" disabled title="write path lands with V2-specialist">
            Save request
          </button>
          <button type="button" className="sc-btn" onClick={onClose}>
            Cancel
          </button>
          <span className="sc-foot-note">write path lands with V2-specialist · Appears on V2-VISIT as pending</span>
        </div>
      </div>
    </>
  )
}
