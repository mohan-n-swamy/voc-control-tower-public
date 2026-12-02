// HmoRankedTable — C7: HMOs ranked on the three duties (R30b), the leadership layer.
// design-gate: ignore — implemented FROM specs/217-specialist-360-v2/design/V2-EFFECT.html.
// V2-SCORECARD's DutyTable / C4b generators are not on disk, so this mirrors the
// column contract (Performance · Discipline · Learning · Gap) without re-deriving a
// second duty grammar: Performance = pooled vpp-per-1000 (sorted by 95% Poisson CI lower
// bound, never raw rate; n-too-low rows trail unranked), Discipline = the wired
// grooming-violations leg, Learning = blocked pending probe (em dashes, never 0%),
// Gap = undefined until C4b lands (em dash). Colour on Gap states a state; sorting is a
// position, never a colour.
import { useApi } from '../../api/client'
import { hmoRankedUrl, type EffectHmoRankedResponse } from '../../api/effect'
import { num, rate } from './format'

export function HmoRankedTable({ scope }: { scope: string }): React.JSX.Element {
  const { data, error } = useApi<EffectHmoRankedResponse>(hmoRankedUrl(scope, 'week'))
  return (
    <div className="eff-card">
      <div className="eff-block-head" style={{ gap: 10 }}>
        <h2 className="eff-h2">HMOs ranked on the three duties</h2>
        <span className="eff-cap eff-cap--muted">the leadership layer · V2-SCORECARD rows sorted by gap</span>
      </div>
      {error && <p className="eff-cap">{error}</p>}
      <table className="eff-table">
        <thead>
          <tr>
            <th className="eff-left">City · HMO</th>
            <th className="eff-right eff-sep">Performance</th>
            <th className="eff-right">Discipline</th>
            <th className="eff-right eff-muted">Learning</th>
            <th className="eff-right eff-sep">Gap</th>
          </tr>
        </thead>
        <tbody>
          {data && data.rows.length === 0 && (
            <tr>
              <td className="eff-left" colSpan={5}>No HMO had a completed order in {data.period ? `${data.period.since} → ${data.period.until}` : 'the period'} at this scope.</td>
            </tr>
          )}
          {data?.rows.map(r => (
            <tr key={`${r.city}-${r.hmo_specialist_id}`}>
              <td className="eff-left">
                <span className="eff-mono">{r.city ?? '—'}</span> city · HMO <span className="eff-mono">{r.hmo_name ?? r.hmo_specialist_id ?? '—'}</span>
              </td>
              <td className="eff-sep">{r.floor_state === 'ok' ? rate(r.performance) : 'n too low'}</td>
              <td>{r.floor_state === 'ok' ? rate(r.discipline) : 'n too low'}</td>
              <td className="eff-faint">{num(r.learning)}</td>
              <td className="eff-gap eff-sep eff-faint">{num(r.gap)}</td>
            </tr>
          ))}
          {!data && !error && [0, 1, 2, 3, 4].map(i => (
            <tr key={i}>
              <td className="eff-left"><span className="eff-mono">—</span> city · HMO <span className="eff-mono">—</span></td>
              <td className="eff-sep">—</td>
              <td>—</td>
              <td className="eff-faint">—</td>
              <td className="eff-gap eff-sep eff-faint">—</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="eff-cap eff-cap--faint">
        Learning carries the blocked-pending-probe state from V2-SCORECARD: the manager join is unverified, so its cells are em dashes. Sorting is a position, never a colour; colour on Gap states the state.
        {data ? ` ${data.sort_note}.` : ''}
      </p>
    </div>
  )
}
