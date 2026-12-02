// CloseIssueSheet.tsx — C4b close sheet. B2: the server 409 is the rule; this
// disabled button is UX only (hld §3). Translated from design/V2-DEFS.html
// (vendored pack); design-gate: ignore — pack lives under specs/…/design/.
import { useState } from 'react'
import type { GuardStateValue, OpenIssueRow } from '../../api/definitions'
import { DASH, fmtDate } from './defsHelpers'

/** Locked verbatim — design/prompts/V2-DEFS.txt:55; same string as the server 409 detail. */
export const GUARD_RED_COPY = 'guard is red — fix the owning system first'

interface Props {
  issue: OpenIssueRow
  guardState: GuardStateValue
  onConfirm: () => Promise<void>
  onCancel: () => void
}

export function CloseIssueSheet({ issue, guardState, onConfirm, onCancel }: Props): React.JSX.Element {
  const blocked = guardState !== 'green'
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  return (
    <div className="defs-sheet-body" data-testid="defs-close-sheet">
      <div className="defs-close-grid">
        <span className="defs-grid-k">Metric id</span><span className="defs-mono" style={{ color: 'var(--text-heading)' }}>{issue.metric_id}</span>
        <span className="defs-grid-k">Issue</span><span>{issue.description || DASH}</span>
        <span className="defs-grid-k">Opened</span><span style={{ color: 'var(--text-faint)' }}>{fmtDate(issue.opened_at)}</span>
      </div>
      <div className="defs-guard-card" data-state={guardState}>
        <div className="defs-guard-card-head">
          <span className="defs-pill" data-state={guardState} data-testid="close-guard-state">{guardState === 'not-computed' ? 'not computed' : guardState}</span>
          <p className="defs-guard-name">Guard for this metric</p>
        </div>
        <p className="defs-guard-card-body">
          {guardState === 'green'
            ? 'The owning system reports clean: no roster-flag denominator and no test draw in scope. The issue can be closed.'
            : guardState === 'red'
              ? 'The owning system still reports a failure in this metric’s scope. Closing the issue would hide it rather than resolve it.'
              : 'The nightly reconcile has not reported a state for this metric. Not computed is not green.'}
        </p>
      </div>
      <div className="defs-sheet-btns">
        <button
          type="button"
          className="defs-btn defs-btn-primary"
          disabled={blocked || busy}
          title={blocked ? GUARD_RED_COPY : undefined}
          onClick={async () => {
            setBusy(true); setError(null)
            try { await onConfirm() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
          }}
        >
          Close issue
        </button>
        <button type="button" className="defs-btn defs-btn-md" onClick={onCancel}>Cancel</button>
      </div>
      {error && <p className="defs-error" role="alert">{error}</p>}
      {blocked ? (
        <p className="defs-sheet-note defs-sheet-note-strong" data-tone="red" data-testid="close-blocked-reason">{GUARD_RED_COPY}</p>
      ) : (
        <p className="defs-sheet-note defs-sheet-note-strong" data-tone="green">Guard is green — closing records your user id and the timestamp against the issue.</p>
      )}
    </div>
  )
}
