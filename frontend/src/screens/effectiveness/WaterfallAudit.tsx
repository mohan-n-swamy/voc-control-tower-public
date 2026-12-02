// WaterfallAudit — C5: collapsed <details> by default (prompt:58). Audit only; it never
// rewrites the verdict. Bars are registry slots and are not drawn (design/V2-EFFECT.html).
// design-gate: ignore — implemented FROM specs/217-specialist-360-v2/design/V2-EFFECT.html.
import { useState } from 'react'
import { useApi } from '../../api/client'
import { waterfallUrl, type EffectFilters, type EffectWaterfallResponse } from '../../api/effect'
import { num } from './format'

const LABEL: Record<string, string> = { overall: 'Overall', cohort: 'Cohort', not_in_cohort: 'Not in cohort' }

export function WaterfallAudit({ filters, enabled }: { filters: EffectFilters; enabled: boolean }): React.JSX.Element {
  const [open, setOpen] = useState(false)
  const { data, error } = useApi<EffectWaterfallResponse>(open && enabled ? waterfallUrl(filters) : null)
  return (
    <details onToggle={e => setOpen((e.currentTarget as HTMLDetailsElement).open)}>
      <summary>Waterfall</summary>
      <p>
        {data ? `${data.caption.charAt(0).toUpperCase()}${data.caption.slice(1)}.` : 'Audit view: how much of the overall movement each population accounts for.'} The bars are registry slots and are not drawn; the frame, order and labels are Overall, Cohort, Never trained, Not in cohort.
      </p>
      {error && <p className="eff-cap">{error}</p>}
      {data && (
        <table className="eff-table" style={{ marginTop: 8 }}>
          <thead>
            <tr>
              <th className="eff-left">Population</th>
              <th className="eff-right eff-sep">Share of overall movement</th>
              <th className="eff-right">Share of before events</th>
              <th className="eff-right">Share of after events</th>
            </tr>
          </thead>
          <tbody>
            {data.segments.map(s => (
              <tr key={s.population}>
                <td className="eff-left">{LABEL[s.population] ?? s.population}</td>
                <td className="eff-sep">{s.floor_state === 'ok' ? `${num(s.contribution_to_overall_delta)}%` : 'n too low'}</td>
                <td>{s.floor_state === 'ok' ? `${num(s.before_share_pct)}%` : '—'}</td>
                <td>{s.floor_state === 'ok' ? `${num(s.after_share_pct)}%` : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </details>
  )
}
