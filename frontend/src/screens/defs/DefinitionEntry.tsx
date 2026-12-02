// DefinitionEntry.tsx — one registry entry (spec 217, V2-DEFS C1).
// Translated from specs/217-specialist-360-v2/design/V2-DEFS.html (vendored pack);
// design-gate: ignore — the pack lives under specs/…/design/, not up-tree.
import { useEffect, useState } from 'react'
import type { DefinitionEntry as Entry } from '../../api/definitions'
import { DASH, stateChip } from './defsHelpers'

interface Props {
  entry: Entry
  /** true when this entry is the `#definitions:{metric_id}` deep-link target */
  target: boolean
  onViewIssues: (metricId: string) => void
}

export function DefinitionEntry({ entry, target, onViewIssues }: Props): React.JSX.Element {
  const [sqlOpen, setSqlOpen] = useState(target)
  useEffect(() => { if (target) setSqlOpen(true) }, [target])
  const hasSql = entry.sql_literal.trim().length > 0
  const chip = stateChip(entry.state_code)
  const chipTone = entry.state_code === 2840 ? 'defs-badge-danger' : entry.state_code === 2810 ? 'defs-badge-accent' : ''
  const denominator = entry.denominator.trim() || 'Not a rate.'
  // R8 retired-framing line renders bold (mock state 2)
  const denStrong = /R8/.test(entry.denominator)

  return (
    <div className={`defs-entry${target ? ' defs-entry-target' : ''}`} id={`def-${entry.metric_id}`} data-metric-id={entry.metric_id}>
      <div className="defs-entry-head">
        <span className="defs-id">{entry.metric_id}</span>
        <span className="defs-entry-name">{entry.display_name}</span>
        {chip && <span className={`defs-badge ${chipTone}`}>{chip}</span>}
        {entry.issue_count_open > 0 && (
          <span className="defs-badge defs-badge-accent">{entry.issue_count_open} open {entry.issue_count_open === 1 ? 'issue' : 'issues'}</span>
        )}
        <span className="defs-source">Source table <span>{entry.source_tables.length ? entry.source_tables.join(' × ') : DASH}</span></span>
      </div>
      <p className="defs-rule">{entry.rule}</p>
      <div className="defs-grid">
        <span className="defs-grid-k">Denominator</span><span className={denStrong ? 'defs-grid-v-strong' : 'defs-grid-v'}>{denominator}</span>
        <span className="defs-grid-k">Numerator</span><span className="defs-grid-v">{entry.numerator || DASH}</span>
        <span className="defs-grid-k">Exclusions</span><span className="defs-grid-v">{entry.exclusions || DASH}</span>
        <span className="defs-grid-k">Grains · dimensions</span>
        <span className="defs-grid-v">{entry.grains.length ? entry.grains.join(' · ') : DASH} — {entry.dimensions.length ? entry.dimensions.join(' · ') : DASH}</span>
        <span className="defs-grid-k">Unit · precision</span><span className="defs-grid-v">{entry.unit || DASH} · {entry.precision}</span>
      </div>
      {entry.divergences.map((line, i) => (
        <div className="defs-divergence" key={i}>
          <p className="defs-divergence-k">Stated divergence</p>
          <p className="defs-divergence-v">{line}</p>
        </div>
      ))}
      <div>
        <button type="button" className="defs-btn" disabled={!hasSql} onClick={() => setSqlOpen(v => !v)}>
          {hasSql ? (sqlOpen ? 'Hide SQL' : 'SQL') : 'SQL not in registry'}
        </button>
        {hasSql && sqlOpen && <pre className="defs-sql">{entry.sql_literal}</pre>}
      </div>
      <div className="defs-entry-links">
        <a href="#reconciliation" onClick={e => { e.preventDefault(); document.getElementById('reconciliation')?.scrollIntoView({ block: 'start' }) }}>Reconciliation for this metric</a>
        <a href="#issues" onClick={e => { e.preventDefault(); onViewIssues(entry.metric_id) }}>Issues against this metric</a>
        <span className="defs-faint">→ N rows: numerator {DASH} · denominator {DASH}</span>
      </div>
    </div>
  )
}
