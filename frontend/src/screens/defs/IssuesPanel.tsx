// IssuesPanel.tsx — C4b open-issues list. Translated from design/V2-DEFS.html
// (vendored pack); design-gate: ignore — pack lives under specs/…/design/.
import type { OpenIssueRow } from '../../api/definitions'
import { fmtDate } from './defsHelpers'

interface Props {
  issues: OpenIssueRow[]
  metricId?: string | null
  onClearFilter?: () => void
  onOpen: () => void
  onClose: (issue: OpenIssueRow) => void
}

export function IssuesPanel({ issues, metricId, onClearFilter, onOpen, onClose }: Props): React.JSX.Element {
  const visibleIssues = metricId ? issues.filter(issue => issue.metric_id === metricId) : issues
  return (
    <section className="defs-issues" id="issues" data-testid="defs-issues">
      <div className="defs-issues-head">
        <p className="defs-h2">Open issues against metrics</p>
        <button type="button" className="defs-btn defs-btn-accent" onClick={onOpen}>Open issue</button>
      </div>
      {metricId && <p className="defs-issues-filter">Issues for <strong>{metricId}</strong>{' '}<button type="button" className="defs-btn-link" onClick={onClearFilter}>Show all metrics</button></p>}
      {visibleIssues.length === 0 ? (
        <p className="defs-issues-empty">{metricId ? `No open issues for ${metricId}.` : 'No open issues.'}</p>
      ) : (
        <table className="defs-table">
          <thead>
            <tr>
              {['Issue', 'Metric id', 'Description', 'Opened', 'Guard', ''].map(c => <th key={c || 'act'}>{c}</th>)}
            </tr>
          </thead>
          <tbody>
            {visibleIssues.map(i => (
              <tr key={i.issue_id}>
                <td className="defs-issue-num">#{i.issue_id}</td>
                <td className="defs-mono">{i.metric_id}</td>
                <td>{i.description}</td>
                <td className="defs-faint">{fmtDate(i.opened_at)}</td>
                <td><span className="defs-pill" data-state={i.guard_state}>{i.guard_state === 'not-computed' ? 'not computed' : i.guard_state}</span></td>
                <td><button type="button" className="defs-btn defs-btn-xs" onClick={() => onClose(i)}>Close issue</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}
