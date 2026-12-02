// PopulationRows — C3: member list under a population row + the NOM-1 CTA surface.
// design-gate: ignore — implemented FROM specs/217-specialist-360-v2/design/V2-EFFECT.html.
// "→ N rows" drills come from the shared V2-RAW `drillToRows` (INV-1), via
// effectDrill.ts — never a hand-built #rows href (C3 STOP / risks P22). A population
// the closed DRILL_KEYS vocabulary cannot express renders disabled with that reason
// stated, which is a designed state, not a missing feature.
import { useApi } from '../../api/client'
import { populationRowsUrl, type EffectFilters, type EffectPopulationRows, type PopulationId } from '../../api/effect'
import type { DrillLink } from '../../lib/drill'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
import { num } from './format'

/** The "→ N rows" affordance: a real `#rows/{token}` link, or its stated blocker. */
export function RowsLink({ n, link, suffix }: { n: number | null; link: DrillLink; suffix?: string }): React.JSX.Element {
  const label = (
    <>
      → <span className="eff-mono">{num(n)}</span> rows{suffix ? `, ${suffix}` : ''}
    </>
  )
  if ('href' in link) {
    return (
      <a href={link.href} className="eff-cap" title="open the underlying rows">
        {label}
      </a>
    )
  }
  return (
    <span className="eff-rows" title={`${NEEDS_LIVE_WIRE}: ${link.blocked}`} aria-disabled="true">
      {label}
    </span>
  )
}

export function PopulationRows({ filters, population, open }: { filters: EffectFilters; population: PopulationId; open: boolean }): React.JSX.Element | null {
  const { data, loading, error } = useApi<EffectPopulationRows>(open ? populationRowsUrl(filters, population) : null)
  if (!open) return null
  if (loading) return <p className="eff-cap eff-cap--muted">Loading members…</p>
  if (error) return <p className="eff-cap">{error}</p>
  if (!data) return null
  if (data.rows.length === 0) {
    return <p className="eff-cap eff-cap--muted">No members in this population for this wave and scope.</p>
  }
  return (
    <div>
      <p className="eff-cap eff-cap--muted">
        {data.total} FieldSpecialist{data.next_cursor ? ` (first ${data.rows.length} shown; CSV carries the full list)` : ''}. Rates below the {`n`} floor are em dashes.
      </p>
      <ul className="eff-member-list">
        {data.rows.map(r => (
          <li key={r.specialist_id}>
            <span className="eff-mono">{r.emp_id ?? r.specialist_id}</span> {r.name ?? '—'} · {r.hub_name ?? '—'} · before {num(r.baseline_rate)} (n {num(r.baseline_n)}) · after {num(r.outcome_rate)} (n {num(r.outcome_n)})
            {r.late_joiner_excluded ? ' · excluded from before/after (joined after the baseline window, R-6)' : ''}
            {r.recurred ? ' · recurred' : ''}
          </li>
        ))}
      </ul>
    </div>
  )
}
