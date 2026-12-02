/**
 * V2-specialist C9a/C9b — the two judgement marks, drawn as the state-2 write sheet of
 * specs/217-specialist-360-v2/design/V2-specialist.html (vendored pack).
 * design-gate: ignore — implements the vendored pack in specs/217-specialist-360-v2/design/.
 *
 * C9a  Mark as not an intervention (2330): the row stays, greyed, and leaves the verdict.
 * C9b  Mark a difficult-vein event a legitimate clinical refusal (2430): stays drawn,
 *      greyed, and leaves the avoidance count.
 * Both are append-only marks — dated, attributed, reason required.
 */
import { useState } from 'react'
import { markClinicalRefusal, markNotIntervention, type InterventionRow } from '../../api/specialistRecord'
import { fmtDay } from './recordHelpers'
import { SheetShell } from './SheetShell'

function ReasonForm({
  label,
  placeholder,
  cta,
  markedBy,
  onSubmit,
  onClose,
}: {
  label: string
  placeholder: string
  cta: string
  markedBy: string
  onSubmit: (reason: string) => Promise<void>
  onClose: () => void
}) {
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async () => {
    if (!reason.trim()) { setError('A reason is required.'); return }
    setBusy(true)
    setError(null)
    try {
      await onSubmit(reason.trim())
    } catch (e) {
      setError(String((e as Error)?.message ?? e))
      setBusy(false)
      return
    }
  }

  return (
    <>
      <label className="ui-field">
        <span className="ui-field__label">{label}</span>
        <textarea className="ui-input" rows={3} value={reason} onChange={e => setReason(e.target.value)} placeholder={placeholder} />
      </label>
      <div className="ui-field">
        <span className="ui-field__label">Marked by</span>
        <span className="er-cap-body">{markedBy}</span>
      </div>
      {error ? <span className="ui-field__error">{error}</span> : null}
      <div className="er-sheet-actions">
        <button type="button" className="ui-btn ui-btn--secondary" onClick={onClose} disabled={busy}>Cancel</button>
        <button type="button" className="ui-btn ui-btn--primary" onClick={submit} disabled={busy}>{cta}</button>
      </div>
    </>
  )
}

export function NotInterventionSheet({
  specialistId,
  row,
  viewerEmail,
  onClose,
  onDone,
}: {
  specialistId: number
  row: InterventionRow
  viewerEmail: string
  onClose: () => void
  onDone: () => void
}) {
  return (
    <SheetShell
      overline="Append-only mark"
      title="Mark as not an intervention"
      intro={`${row.type} · ${fmtDay(row.occurred_on)}. The row stays in the table, greyed, and leaves the verdict and the before-and-after arithmetic. Append-only: the mark is dated and attributed.`}
      onClose={onClose}
      foot="Logging an intervention is not a sheet here. The Log intervention button opens the offline training record with this person pre-ticked, so every training write lands in one place."
    >
      <ReasonForm
        label="Why is this not an intervention?"
        placeholder="Recorded against the row and shown on hover"
        cta="Mark the row"
        markedBy={viewerEmail}
        onClose={onClose}
        onSubmit={async reason => {
          await markNotIntervention(specialistId, row.intervention_id, reason)
          onDone()
        }}
      />
    </SheetShell>
  )
}

export function ClinicalRefusalSheet({
  specialistId,
  eventId,
  viewerEmail,
  onClose,
  onDone,
}: {
  specialistId: number
  eventId: number
  viewerEmail: string
  onClose: () => void
  onDone: () => void
}) {
  return (
    <SheetShell
      overline="Append-only mark"
      title="Mark as legitimate clinical refusal"
      intro="The difficult-vein event stays drawn, greyed, and leaves the avoidance count. Append-only: the mark is dated and attributed."
      onClose={onClose}
    >
      <ReasonForm
        label="Why was this a legitimate clinical refusal?"
        placeholder="Recorded against the event and shown on hover"
        cta="Mark the event"
        markedBy={viewerEmail}
        onClose={onClose}
        onSubmit={async reason => {
          await markClinicalRefusal(specialistId, eventId, reason)
          onDone()
        }}
      />
    </SheetShell>
  )
}
