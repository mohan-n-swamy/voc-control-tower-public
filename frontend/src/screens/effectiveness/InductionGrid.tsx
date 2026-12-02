// InductionGrid — C6b: joining month × M1·M2·M3, n per cell, provisional months marked,
// certified-before-first-draw filter all · yes · no (R60 — both streams, never blended).
// design-gate: ignore — implemented FROM specs/217-specialist-360-v2/design/V2-EFFECT.html.
// Reads only. Pass/fail is the trainer's call on V2-LOG (R61); nothing here computes a
// pass mark or writes the MPLE mirror.
import { useApi } from '../../api/client'
import { inductionUrl, type EffectInductionResponse, type InductionCell } from '../../api/effect'
import { fmtMonth, num, rate } from './format'
import { RowsLink } from './PopulationRows'
import { INDUCTION_NOT_A_ROWS_FILTER } from './effectDrill'

const INDUCTION_BLOCKED = { blocked: INDUCTION_NOT_A_ROWS_FILTER } as const

type Cert = 'all' | 'yes' | 'no'

function cellFor(cells: InductionCell[], month: string, k: 1 | 2 | 3): InductionCell | undefined {
  return cells.find(c => c.joining_month === month && c.months_since_joining === k)
}

function noteFor(cells: InductionCell[], month: string): { text: string; accent: boolean } {
  const parts: string[] = []
  for (const k of [1, 2, 3] as const) {
    const c = cellFor(cells, month, k)
    if (!c) continue
    if (c.floor_state === 'provisional_empty') parts.push(`M${k} not yet reached`)
    else if (c.provisional) parts.push(`M${k} provisional`)
  }
  return parts.length ? { text: parts.join(' · '), accent: true } : { text: 'closed', accent: false }
}

export function InductionGrid({ scope, certified, onCertified }: { scope: string; certified: Cert; onCertified: (c: Cert) => void }): React.JSX.Element {
  const { data, loading, error } = useApi<EffectInductionResponse>(inductionUrl(scope, certified))
  return (
    <div className="eff-induction" id="induction">
      <div className="eff-block-head">
        <h2 className="eff-h2">Induction grid</h2>
        <span className="eff-cap eff-cap--muted">VPP per 1000 completed orders by month since joining, n per cohort</span>
        <span className="eff-caption eff-right-ctl">
          <span className="eff-faint">Certified before first draw</span>
          <span className="eff-seg eff-seg--xs" role="group" aria-label="Certified before first draw">
            {(['all', 'yes', 'no'] as const).map(c => (
              <button key={c} type="button" className="ui-btn ui-btn--sm" aria-pressed={certified === c} onClick={() => onCertified(c)}>
                {c === 'all' ? 'All' : c === 'yes' ? 'Yes' : 'No'}
              </button>
            ))}
          </span>
        </span>
      </div>
      {error && <p className="eff-cap">{error}</p>}
      {loading && !data && <p className="eff-cap eff-cap--muted">Loading induction grid…</p>}
      <table className="eff-table">
        <thead>
          <tr aria-hidden="true" style={{ height: 0 }}>
            <th style={{ height: 0, padding: 0, border: 0, width: 240 }} />
            <th style={{ height: 0, padding: 0, border: 0 }} />
            <th style={{ height: 0, padding: 0, border: 0 }} />
            <th style={{ height: 0, padding: 0, border: 0 }} />
            <th style={{ height: 0, padding: 0, border: 0, width: 300 }} />
          </tr>
          <tr>
            <th className="eff-left">Joining month</th>
            <th className="eff-sep">M1</th>
            <th>M2</th>
            <th>M3</th>
            <th className="eff-left eff-muted eff-sep">Note</th>
          </tr>
        </thead>
        <tbody>
          {data && data.joining_months.length === 0 && (
            <tr>
              <td className="eff-left" colSpan={5} style={{ fontWeight: 400, color: 'var(--text-muted)' }}>
                No joiners with completed orders since 2026-01-01 in this scope. Joining dates come from people.employee (Darwinbox sync); orders from the FieldSpecialist WBR fact build.
              </td>
            </tr>
          )}
          {data?.joining_months.map(m => {
            const note = noteFor(data.cells, m)
            const cohortN = Math.max(...[1, 2, 3].map(k => cellFor(data.cells, m, k as 1 | 2 | 3)?.n ?? 0))
            return (
              <tr key={m}>
                <td className="eff-left">
                  {fmtMonth(m)} <span className="eff-sub">· cohort n <span className="eff-mono">{cohortN > 0 ? cohortN : '—'}</span></span>
                </td>
                {([1, 2, 3] as const).map(k => {
                  const c = cellFor(data.cells, m, k)
                  const notYet = c?.floor_state === 'provisional_empty'
                  const cls = ['eff-cell', k === 1 ? 'eff-sep' : '', notYet ? 'eff-cell--notyet' : c?.provisional ? 'eff-cell--provisional' : ''].join(' ')
                  return (
                    <td key={k} className={cls}>
                      {notYet ? 'not yet' : rate(c?.rate_per_1000 ?? null)}{' '}
                      {!notYet && <span className="eff-n">n {num(c?.n ?? null)}</span>}
                    </td>
                  )
                })}
                <td className="eff-note-cell eff-sep">
                  <span className={`ui-badge ${note.accent ? 'eff-badge-accent' : 'eff-badge-inset'}`}>{note.text}</span>
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <p className="eff-cap">
        Check a number: <RowsLink n={null} link={INDUCTION_BLOCKED} suffix="raw rows for this cohort and window" /> · <a href="#definitions">→ definitions and reconciliation</a> · certification is never blended: certified (MPLE) and certified (offline) are separate columns wherever they appear.
        {data ? ` ${data.stream_note}.` : ''}
      </p>
    </div>
  )
}
