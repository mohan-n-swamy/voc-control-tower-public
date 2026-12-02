import { SummaryBullets } from '../../components/SummaryBullets'
import { summaryPoints } from '../../lib/summary'
// TabRequests.tsx — V2-VISIT tab 3 (pack C11c): design state 5. The screen's
// only write surface: decline (4040, reason required — R58) and withdraw (4030).
// design-gate: ignore — port of specs/217-specialist-360-v2/design/V2-VISIT.html.
//
// States are integer codes with aliases from the wire (E1a). Terminal rows stay
// listed, greyed, with their reason (E5 — nothing is edited or deleted). When
// write_gate.trainer_tier_present is false the actions are hidden (G-9).
import { useCallback, useEffect, useState } from 'react'
import {
  fetchRequests, withdrawRequest,
  REQ_CLOSED_BY_INTERVENTION, REQ_DECLINED, REQ_PENDING, REQ_WITHDRAWN,
  type RequestStateFilter, type RequestsResponse, type TrainerRequest,
} from '../../api/visit'
import { DeclineSheet } from './DeclineSheet'
import { errorText, fmtDate, logInterventionHref, rawRowsHref } from './floor'
import type { CsvQuery, TabEnvelope } from './VisitApp'

interface Props {
  scope: string
  onEnvelope: (e: TabEnvelope, q?: CsvQuery) => void
  onCsv: () => void
  onPng: () => void
}

export const EMPTY_REQUESTS = 'No pending trainer requests in this scope.'

function chipClass(code: number): string {
  return code === REQ_PENDING ? 'vt-badge vt-badge--accent' : 'vt-badge vt-badge--muted'
}

function terminalNote(r: TrainerRequest): string | null {
  if (r.state_code === REQ_DECLINED) return `declined · reason ${r.terminal_reason ?? '—'}`
  if (r.state_code === REQ_WITHDRAWN) return `withdrawn by the requester · ${r.terminal_reason === 'subject_exited' ? 'subject exited' : r.terminal_reason ?? 'no reason required'}`
  if (r.state_code === REQ_CLOSED_BY_INTERVENTION) return `closed by intervention ${r.closed_by_intervention_id ?? '—'} · logged in V2-LOG`
  return null
}

export function TabRequests({ scope, onEnvelope, onCsv, onPng }: Props): React.JSX.Element {
  const [state, setState] = useState<RequestStateFilter>('4020')
  const [response, setResponse] = useState<{ key: string; data: RequestsResponse } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [declining, setDeclining] = useState<TrainerRequest | null>(null)
  const [withdrawing, setWithdrawing] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [writeError, setWriteError] = useState<string | null>(null)
  const [reload, setReload] = useState(0)
  const requestKey = `${scope}:${state}:${reload}`
  const data = response?.key === requestKey ? response.data : null

  useEffect(() => {
    let alive = true
    setError(null)
    fetchRequests(scope, state)
      .then(d => { if (alive) { setResponse({ key: requestKey, data: d }); onEnvelope({ as_of: d.as_of, provisional: d.provisional }, { state }) } })
      .catch(e => { if (alive) setError(String((e as Error)?.message ?? e)) })
    return () => { alive = false }
  }, [scope, state, reload, requestKey, onEnvelope])

  const refresh = useCallback(() => setReload(n => n + 1), [])

  const onWithdraw = async (id: number) => {
    setBusy(true)
    setWriteError(null)
    try {
      await withdrawRequest(id)
      setWithdrawing(null)
      refresh()
    } catch (e) {
      setWriteError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const canWrite = data?.write_gate.trainer_tier_present ?? false
  const controls = (
      <div className="vt-controls">
        <div className="vt-controls-row">
          <span className="vt-seg" role="group" aria-label="Request state">
            <button type="button" aria-pressed={state === '4020'} onClick={() => setState('4020')}>Pending</button>
            <button type="button" aria-pressed={state === 'all'} onClick={() => setState('all')}>All</button>
          </span>
          <span className="vt-actions-right">
            <button type="button" className="vt-btn vt-btn--secondary vt-btn--sm" disabled={!data || !!error} onClick={onCsv}>CSV</button>
            <button type="button" className="vt-btn vt-btn--secondary vt-btn--sm" disabled={!data || !!error} onClick={onPng}>PNG</button>
          </span>
        </div>
        {data && !canWrite && <p className="vt-caption vt-muted">Read-only: your role has no trainer tier, so Decline and Withdraw are hidden here.</p>}
        {writeError && <p className="vt-error" style={{ padding: 0 }}>{writeError}</p>}
      </div>
  )
  if (error) return <>{controls}<p className="vt-error">{error}</p></>
  if (!data) return <>{controls}<p className="vt-note">Loading trainer requests…</p></>

  return (
    <>
      {controls}

      {data.requests.length === 0 && (
        <div className="vt-empty-body">
          <SummaryBullets items={summaryPoints(EMPTY_REQUESTS)} />
          <a className="vt-rows" href={rawRowsHref({ metric: 'trainer-request', side: 'den', scope, state_code: state === 'all' ? undefined : REQ_PENDING })}>→ <span className="vt-mono">0</span> rows</a>
        </div>
      )}

      {data.requests.map(r => {
        const pending = r.state_code === REQ_PENDING
        const note = terminalNote(r)
        return (
          <div key={r.request_id} className={`vt-req ${pending ? '' : 'vt-req--terminal'}`}>
            <span className="vt-req-title">
              <span className="vt-place-name">{r.specialist_name ?? `FieldSpecialist ${r.specialist_id}`}</span>
              <span className="vt-city">{r.hub_name ?? '—'} hub · {r.city_code ?? '—'} city</span>
              <span className={`${chipClass(r.state_code)} vt-badge--right`}>{r.state_alias}</span>
            </span>
            <span className="vt-counts">
              <span><span className="vt-faint">requested</span> <span className="vt-mono">{fmtDate(r.requested_on)}</span></span>
              <span><span className="vt-faint">by</span> <span className="vt-mono">{r.requested_by}</span></span>
              <span><span className="vt-faint">due</span> <span className="vt-mono">{fmtDate(r.due_on)}</span></span>
              <span><span className="vt-faint">routed to</span> <span className="vt-mono">{r.routed_to_name ?? (r.routed_to_specialist_id === null ? 'unrouted' : `FieldSpecialist ${r.routed_to_specialist_id}`)}</span></span>
            </span>
            <span className="vt-caption"><span className="vt-faint">reason</span> <span className="vt-mono">{r.reason}</span></span>
            {note && <span className="vt-caption vt-muted">{note}</span>}
            {pending && (
              <span className="vt-req-actions">
                {canWrite && r.can_decline && <button type="button" className="vt-link" onClick={() => { setWriteError(null); setDeclining(r) }}>Decline</button>}
                {canWrite && r.can_withdraw && withdrawing !== r.request_id && <button type="button" className="vt-link" onClick={() => setWithdrawing(r.request_id)}>Withdraw</button>}
                {canWrite && r.can_withdraw && withdrawing === r.request_id && (
                  <>
                    <button type="button" className="vt-link" disabled={busy} onClick={() => void onWithdraw(r.request_id)}>Confirm withdraw</button>
                    <button type="button" className="vt-link" disabled={busy} onClick={() => setWithdrawing(null)}>Cancel</button>
                  </>
                )}
                <a className="vt-link" href={logInterventionHref(r.specialist_id)}>Log intervention</a>
              </span>
            )}
          </div>
        )
      })}

      <div className="vt-req-block">
        <p className="vt-caption">Terminal rows stay listed, greyed, with their reason. States are integers with aliases: pending · closed-by-intervention · declined · withdrawn.</p>
        <p className="vt-caption">Test entities excluded: <span className="vt-mono">{data.test_excluded.specialist}</span> FieldSpecialist, <span className="vt-mono">{data.test_excluded.hubs}</span> hubs.</p>
      </div>

      {declining && (
        <DeclineSheet
          requestId={declining.request_id}
          onDone={() => { setDeclining(null); refresh() }}
          onCancel={() => setDeclining(null)}
        />
      )}
    </>
  )
}
