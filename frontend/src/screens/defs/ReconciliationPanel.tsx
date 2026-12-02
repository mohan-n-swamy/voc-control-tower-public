// ReconciliationPanel.tsx — guards · by-week table · restatements (C1/C3).
// Translated from design/V2-DEFS.html (vendored pack); design-gate: ignore —
// pack lives under specs/…/design/.
import { useState } from 'react'
import type { ReconciliationResponse, ReconciliationRow } from '../../api/definitions'
import { DASH, fmtDate, fmtIst, fmtNum } from './defsHelpers'

const RECON_COLS: { label: string; num?: boolean }[] = [
  { label: 'ISO week' }, { label: 'Metric' }, { label: 'Dimension' },
  { label: 'App', num: true }, { label: 'Sheet', num: true }, { label: 'Golden Flow', num: true },
  { label: 'Path' }, { label: 'Status' },
]

function splitLabel(label: string): { name: string; body: string } {
  const i = label.indexOf(' — ')
  if (i < 0) return { name: label, body: '' }
  const body = label.slice(i + 3)
  return { name: label.slice(0, i), body: body.charAt(0).toUpperCase() + body.slice(1) + '.' }
}

function statusWord(s: string): string {
  return s === 'not-computed' ? 'not computed' : s
}

interface Props {
  data: ReconciliationResponse | null
  error: string | null
}

export function ReconciliationPanel({ data, error }: Props): React.JSX.Element {
  const [expanded, setExpanded] = useState<number>(-1)
  const rows: ReconciliationRow[] = data?.rows ?? []

  return (
    <>
      <section className="defs-recon" id="reconciliation">
        <p className="defs-h2">Guards</p>
        <div className="defs-guards">
          {(data?.guards ?? [
            { guard: 'test-entity', label: 'Test-entity guard — no draw by a flagged FieldSpecialist or in a flagged hub reached any report', state: 'not-computed', last_run_at: null, detail: null },
            { guard: 'active-definition', label: 'Active-definition guard — no rate uses a roster flag as its denominator', state: 'not-computed', last_run_at: null, detail: null },
          ]).map(g => {
            const { name, body } = splitLabel(g.label)
            return (
              <div className="defs-guard" data-state={g.state} key={g.guard} data-testid={`guard-${g.guard}`}>
                <span className="defs-pill" data-state={g.state}>{statusWord(g.state)}</span>
                <div>
                  <p className="defs-guard-name">{name}</p>
                  <p className="defs-guard-body">{body}</p>
                  <p className="defs-guard-owner">
                    {g.guard === 'test-entity' ? 'Owner: data platform.' : 'Owner: metric owner. Fix the owning system, not the report.'}
                    {' '}Last run {fmtIst(g.last_run_at)}{g.detail ? ` · ${g.detail}` : ''}
                  </p>
                </div>
              </div>
            )
          })}
        </div>
        {error && <p className="defs-caption" role="alert">Reconciliation unavailable: {error}</p>}

        <div className="defs-recon-head">
          <p className="defs-h2">Reconciliation by ISO week: app vs sheet vs Golden Flow</p>
          <p className="defs-recon-count">
            {rows.length ? `Rows 1 to ${rows.length} of ${rows.length}` : `Rows ${DASH} of ${DASH}`} · click a row to expand
          </p>
        </div>
        <div className="defs-table-wrap">
          <table className="defs-table defs-table-nowrap">
            <thead>
              <tr>{RECON_COLS.map(c => <th key={c.label} className={c.num ? 'defs-num' : undefined}>{c.label}</th>)}</tr>
            </thead>
            <tbody>
              {rows.map((r, i) => {
                const open = expanded === i
                const cls = `defs-row-click${open ? ' defs-row-open' : i % 2 ? ' defs-row-alt' : ''}`
                const nc = r.status === 'not-computed'
                return (
                  <FragmentRow key={`${r.iso_week}-${r.metric_id}-${r.dimension}-${i}`}>
                    <tr className={cls} onClick={() => setExpanded(open ? -1 : i)}>
                      <td className="defs-mono">{r.iso_week || DASH}</td>
                      <td className={`defs-mono${r.metric_id ? '' : ' defs-faint'}`}>{r.metric_id || DASH}</td>
                      <td className={r.dimension ? '' : 'defs-faint'}>{r.dimension || DASH}</td>
                      <td className={`defs-num${r.app_value == null ? ' defs-faint' : ''}`}>{fmtNum(r.app_value)}</td>
                      <td className={`defs-num${r.sheet_value == null ? ' defs-faint' : ''}`}>{fmtNum(r.sheet_value)}</td>
                      <td className={`defs-num${r.golden_flow_value == null ? ' defs-faint' : ''}`}>{r.golden_flow_value == null ? 'not computed' : fmtNum(r.golden_flow_value)}</td>
                      <td className={nc ? 'defs-faint' : ''}>{nc ? DASH : `live vs bucketed: ${statusWord(r.live_vs_bucketed)}`}</td>
                      <td className={`defs-strong${nc ? ' defs-faint' : ''}`}>{statusWord(r.status)}</td>
                    </tr>
                    {open && (
                      <tr>
                        <td colSpan={8} className="defs-expand">
                          <p className="defs-expand-k">{r.status === 'differs' ? 'Differing week, both sides' : 'This week, both sides'}</p>
                          <div className="defs-expand-grid">
                            <div>
                              <p className="defs-expand-label">App path (live)</p>
                              <p className="defs-expand-value">{fmtNum(r.app_value)} <small>(n {DASH})</small></p>
                              <p className="defs-expand-link"><a href="#rows">→ raw rows, app path</a></p>
                            </div>
                            <div>
                              <p className="defs-expand-label">Sheet path (bucketed)</p>
                              <p className="defs-expand-value">{fmtNum(r.sheet_value)} <small>(n {DASH})</small></p>
                              <p className="defs-expand-link"><a href="#rows">→ raw rows, sheet path</a></p>
                            </div>
                            <div className="defs-expand-why">
                              <p className="defs-expand-label">Why the two paths can differ</p>
                              <p>The live path reads the fact table at query time; the bucketed path reads the nightly bucket. A late survey landing after the bucket closes appears on the live side first. Diff the two row sets above before opening an issue.</p>
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}
                  </FragmentRow>
                )
              })}
            </tbody>
          </table>
        </div>
        {data?.blocked_on?.length ? (
          <p className="defs-note" data-testid="recon-blocked">Not computed — {data.blocked_on.join('; ')}. Golden Flow columns read “not computed” where the metric is not shared.</p>
        ) : (
          <p className="defs-note">Golden Flow columns read “not computed” where the metric is not shared.</p>
        )}
      </section>

      <section className="defs-restatements">
        <p className="defs-h2">Restatements</p>
        {(data?.restatements ?? []).length === 0 ? (
          <div className="defs-restatement"><p className="defs-issues-empty">No restatements on record.</p></div>
        ) : data!.restatements.map((rs, i) => (
          <div className="defs-restatement" key={`${rs.restated_on}-${i}`}>
            <div className="defs-restatement-head">
              <span className="defs-restatement-date">{fmtDate(rs.restated_on)}</span>
              <span className="defs-restatement-title">{rs.rule_ref}</span>
              <span className="defs-badge-moved">moved sheet numbers</span>
            </div>
            <p className="defs-restatement-body">Announced {fmtDate(rs.restated_on)}; before and after per tab below. A restatement is never edited after publish.</p>
            <table className="defs-table">
              <thead>
                <tr>
                  <th>Sheet tab</th><th className="defs-num">Before</th><th className="defs-num">After</th><th className="defs-num">Delta</th><th>Rows affected</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(rs.per_tab).map(([tab, v]) => {
                  const before = v?.before ?? null
                  const after = v?.after ?? null
                  const delta = before != null && after != null ? after - before : null
                  return (
                    <tr key={tab}>
                      <td>{tab}</td>
                      <td className={`defs-num${before == null ? ' defs-faint' : ''}`}>{fmtNum(before)}</td>
                      <td className={`defs-num${after == null ? ' defs-faint' : ''}`}>{fmtNum(after)}</td>
                      <td className={`defs-num${delta == null ? ' defs-faint' : ''}`}>{delta == null ? DASH : (delta > 0 ? '+' : '') + fmtNum(delta)}</td>
                      <td className={v?.rows_affected == null ? 'defs-faint' : ''}>{v?.rows_affected ?? DASH}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        ))}
      </section>
    </>
  )
}

function FragmentRow({ children }: { children: React.ReactNode }): React.JSX.Element {
  return <>{children}</>
}
