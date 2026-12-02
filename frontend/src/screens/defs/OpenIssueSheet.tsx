// OpenIssueSheet.tsx — C4b open sheet. Translated from design/V2-DEFS.html
// (vendored pack); design-gate: ignore — pack lives under specs/…/design/.
import { useState } from 'react'

interface Props {
  metricId: string
  /** true when the metric id came from an entry and is read-only */
  metricLocked: boolean
  onSave: (metricId: string, description: string) => Promise<void>
  onCancel: () => void
}

export function OpenIssueSheet({ metricId, metricLocked, onSave, onCancel }: Props): React.JSX.Element {
  const [id, setId] = useState(metricId)
  const [description, setDescription] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const valid = id.trim().length > 0 && description.trim().length >= 1 && description.length <= 2000

  return (
    <div className="defs-sheet-body" data-testid="defs-open-sheet">
      <div>
        <p className="defs-field-k">Metric id</p>
        <div className="defs-field-id">
          {metricLocked ? id : <input aria-label="Metric id" value={id} onChange={e => setId(e.target.value)} />}
        </div>
      </div>
      <div>
        <p className="defs-field-k">Description</p>
        <textarea
          className="defs-textarea"
          aria-label="Description"
          maxLength={2000}
          value={description}
          onChange={e => setDescription(e.target.value)}
        />
        <p className="defs-hint">What disagrees, on which week and dimension, and which side you believe. Do not paste a figure you cannot link to raw rows.</p>
      </div>
      <div className="defs-sheet-btns">
        <button
          type="button"
          className="defs-btn defs-btn-primary defs-btn-md"
          disabled={!valid || busy}
          onClick={async () => {
            setBusy(true); setError(null)
            try { await onSave(id.trim(), description.trim()) } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
          }}
        >
          Save
        </button>
        <button type="button" className="defs-btn defs-btn-ghost defs-btn-md" onClick={onCancel}>Cancel</button>
      </div>
      {error && <p className="defs-error" role="alert">{error}</p>}
      <p className="defs-sheet-note">Saving writes an issue against the metric in the registry and notifies the metric owner. The issue number is assigned by the registry.</p>
    </div>
  )
}
