// Reuses vendored V2-RAW.html chrome and table for Fleet person drills.
import { useEffect, useMemo, useState } from 'react'
import { fetchFleetActiveRows, fetchFleetCoverageRows, fleetParams, type FleetActiveRowsQuery, type FleetActiveRowsResponse, type FleetCoverageRowsQuery, type FleetCoverageRowsResponse } from '../../api/fleet'
import { fmtIST, fmtISTDate } from '../../lib/time'
import { CHANNEL_LABEL, COVERAGE_LINE_LABEL, DASH } from './fleetHelpers'

type RowsKind = 'active' | 'coverage'
type RowsQuery = { kind: 'active'; q: FleetActiveRowsQuery } | { kind: 'coverage'; q: FleetCoverageRowsQuery }

function parseQuery(token: string, kind: RowsKind): RowsQuery {
  const p = new URLSearchParams(decodeURIComponent(token))
  const line = p.get('line')
  const stream = p.get('stream')
  const side = p.get('side')
  const scope = p.get('scope')
  const period = p.get('period')
  const collectionMode = p.get('collection_mode')
  if ((scope !== 'national' && scope !== 'city' && scope !== 'hubs') ||
    !period || !/^\d{4}-(W\d{2}|\d{2})$/.test(period) ||
    (scope === 'city' && !p.get('scope_value')) ||
    (scope !== 'city' && p.has('scope_value'))) throw new Error(`Invalid Fleet ${kind} link.`)
  const base = { scope, period, scopeValue: p.get('scope_value') } as const
  if (kind === 'active') {
    const channel = p.get('channel')
    if ((channel !== null && !Object.hasOwn(CHANNEL_LABEL, channel)) ||
      [...p.keys()].some(key => !['scope', 'scope_value', 'period', 'channel'].includes(key) || p.getAll(key).length !== 1)) throw new Error('Invalid Fleet active link.')
    return { kind, q: { ...base, channel: channel as FleetActiveRowsQuery['channel'] } }
  }
  if (!line || !Object.hasOwn(COVERAGE_LINE_LABEL, line) ||
    (stream !== 'mple' && stream !== 'offline') ||
    (side !== 'numerator' && side !== 'denominator') ||
    (collectionMode !== null && collectionMode !== 'at_home' && collectionMode !== 'occ')) throw new Error('Invalid Fleet coverage link.')
  return { kind, q: { ...base, line: line as FleetCoverageRowsQuery['line'], stream, side, collectionMode: collectionMode as FleetCoverageRowsQuery['collectionMode'] } }
}

export function FleetRows({ token, kind }: { token: string; kind: RowsKind }): React.JSX.Element {
  const parsed = useMemo(() => {
    try { return { selection: parseQuery(token, kind), error: null } }
    catch (e) { return { selection: null, error: String((e as Error).message) } }
  }, [token, kind])
  const [data, setData] = useState<FleetCoverageRowsResponse | FleetActiveRowsResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    const selection = parsed.selection
    if (!selection) return
    const ctrl = new AbortController()
    const request = selection.kind === 'active' ? fetchFleetActiveRows(selection.q, ctrl.signal) : fetchFleetCoverageRows(selection.q, ctrl.signal)
    request.then(result => {
      if (!ctrl.signal.aborted) setData(result)
    }).catch((e: Error) => { if (!ctrl.signal.aborted) setError(e.message) })
    return () => ctrl.abort()
  }, [parsed])
  const selection = parsed.selection
  const q = selection?.q
  const coverage = selection?.kind === 'coverage' ? selection.q : null
  const active = selection?.kind === 'active' ? selection.q : null
  return <div className="raw-app"><div className="raw-artboard">
    <div className="raw-chrome"><div className="raw-chrome-left">
      <span className="raw-eyebrow-inline">FieldSpecialist 360</span><span className="raw-vrule" aria-hidden="true" />
      <span className="raw-chrome-title">Raw rows</span><span className="raw-mono raw-faint">V2-RAW</span>
    </div></div>
    {q && <div className="raw-context">
      <span className="raw-chip">Metric: {coverage ? `${COVERAGE_LINE_LABEL[coverage.line]} certification` : 'Active FieldSpecialist'}</span>
      <span className="raw-chip">Period: {q.period}</span>
      <span className="raw-chip">Scope: {q.scope === 'city' ? q.scopeValue : q.scope === 'hubs' ? 'Your hubs' : 'National'}</span>
      {coverage && <><span className="raw-chip">Stream: {coverage.stream === 'mple' ? 'MPLE' : 'Offline'}</span>
        <span className="raw-chip">Side: {coverage.side}</span></>}
      <span className="raw-chip">Channel: {active ? (active.channel ? CHANNEL_LABEL[active.channel] : 'All channels') : coverage?.collectionMode ?? 'all channels'}</span>
      <a href={`#fleet?${fleetParams(q)}`}>Back to Fleet</a>
    </div>}
    {parsed.error || error ? <div className="raw-stop" role="alert">{parsed.error ?? error}</div> : !data ? <p className="raw-loading">Loading FieldSpecialist…</p> : !data.available ?
      <div className="raw-stop" role="alert">{kind === 'active' ? 'e-Clinic channel not yet split. Active count is unknown.' : 'Certification source unavailable. Coverage is unknown.'}</div> : <>
      <div className="raw-verdict"><p>{data.n} FieldSpecialist · {'stream' in data ? `${data.side} · ${data.stream === 'mple' ? 'MPLE' : 'Offline'}` : 'completed draws in this period'}. One row per person.</p></div>
      {active && <p className="raw-faint">Names and locations reflect a recorded draw in the selected period.</p>}
      {data.rows.length === 0 ? <div className="raw-empty-state">No FieldSpecialist match this {kind} selection.</div> :
        <div className="raw-scroll ui-scroll"><table className="raw-table">
          <thead><tr>{['Name', 'Employee ID', 'FieldSpecialist ID', 'Hub', 'City', 'Channel', ...(kind === 'coverage' ? ['Stream', 'Ladder level', 'Result', 'Completed at', 'Attended on', 'Valid until'] : [])].map(label => <th className="raw-th-col" key={label} scope="col">{label}</th>)}</tr></thead>
          <tbody>{data.rows.map((r, i) => <tr className={`raw-tr${i % 2 ? ' raw-tr-alt' : ''}`} key={r.specialist_id}>
            <td className="raw-td"><a href={`#specialist:${r.specialist_id}`}>{r.name ?? `FieldSpecialist ${r.specialist_id}`}</a></td>
            {[r.emp_id, r.specialist_id, r.hub, r.city, r.channel, ...('stream' in r ? [r.stream, r.ladder_level, r.result, fmtIST(r.completed_at), fmtISTDate(r.attended_on), fmtISTDate(r.valid_until)] : [])].map((v, j) => <td className="raw-td" key={j}>{v ?? DASH}</td>)}
          </tr>)}</tbody>
        </table></div>}
    </>}
  </div></div>
}
