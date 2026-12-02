import { SummaryBullets } from '../../components/SummaryBullets'
import { summaryPoints } from '../../lib/summary'
// TabDue.tsx — V2-VISIT tab 1 (pack C11a): design states 1 and 2.
// design-gate: ignore — port of specs/217-specialist-360-v2/design/V2-VISIT.html.
//
// First paint = sentence + top place row. Tapping a place fetches its FieldSpecialist
// with per-course chips (never · valid to — · due · failed —), each labelled with
// its stream (R66). Pass/fail is the trainer's call — no pass-mark UI (R61).
// Start session / Log intervention are links into V2-LOG (R65). No writes here.
import { useEffect, useState } from 'react'
import { fetchPlaceDue, fetchVisitDue, type CourseChip, type DueResponse, type PlaceDueDetail } from '../../api/visit'
import { composeVisitSentence, isEmptyVariant } from './composeVisitSentence'
import { defHref, fmtDate, logInterventionHref, rawRowsHref, startSessionHref } from './floor'
import type { CsvQuery, TabEnvelope } from './VisitApp'

interface Props {
  scope: string
  onEnvelope: (e: TabEnvelope, q?: CsvQuery) => void
  onCsv: () => void
  onPng: () => void
}

function Chip({ c }: { c: CourseChip }): React.JSX.Element {
  const stream = c.stream === 'in_person' ? 'in-person' : c.stream === 'mple' ? 'MPLE' : 'stream —'
  if (c.due_state === 'never') return <span className="vt-badge vt-badge--muted">never certified ({stream})</span>
  if (c.due_state === 'valid') return <span className="vt-badge vt-badge--success">valid to {fmtDate(c.expires_on)} ({stream})</span>
  if (c.due_state === 'due') return <span className="vt-badge vt-badge--accent">due ({stream})</span>
  return <span className="vt-badge vt-badge--danger">failed {fmtDate(c.failed_on)} ({stream})</span>
}

export function TabDue({ scope, onEnvelope, onCsv, onPng }: Props): React.JSX.Element {
  const [data, setData] = useState<DueResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [openId, setOpenId] = useState<number | null>(null)
  const [detail, setDetail] = useState<PlaceDueDetail | null>(null)
  const [detailError, setDetailError] = useState<string | null>(null)

  useEffect(() => {
    let alive = true
    setData(null)
    setError(null)
    fetchVisitDue(scope)
      .then(d => { if (alive) { setData(d); onEnvelope({ as_of: d.as_of, provisional: d.provisional }) } })
      .catch(e => { if (alive) setError(String((e as Error)?.message ?? e)) })
    return () => { alive = false }
  }, [scope, onEnvelope])

  useEffect(() => {
    if (openId === null) { setDetail(null); return }
    let alive = true
    setDetail(null)
    setDetailError(null)
    fetchPlaceDue(openId, scope)
      .then(d => { if (alive) setDetail(d) })
      .catch(e => { if (alive) setDetailError(String((e as Error)?.message ?? e)) })
    return () => { alive = false }
  }, [openId, scope])

  if (error) return <p className="vt-error">{error}</p>
  if (!data) return <p className="vt-note">Loading due places…</p>

  const te = data.test_excluded
  const excluded = (
    <>Test entities excluded: <span className="vt-mono">{te.specialist}</span> FieldSpecialist, <span className="vt-mono">{te.hubs}</span> hubs.</>
  )
  const sentence = composeVisitSentence(data.sentence_slots)

  if (isEmptyVariant(data.sentence_slots) || data.places.length === 0) {
    return (
      <div className="vt-empty-body">
        <SummaryBullets items={summaryPoints(sentence)} />
        <p className="vt-body-sm">
          Nothing due means no recertification falls in the window, nobody in scope is uncertified, and every hub has had an in-person session inside 6 months. It is not the same as no data:{' '}
          <a className="vt-rows" href={rawRowsHref({ metric: 'places-needing-visit', side: 'den', scope })}>→ <span className="vt-mono">{data.places.length}</span> rows</a>{' '}
          lists what was checked.
        </p>
        <div className="vt-actions">
          <button type="button" className="vt-btn vt-btn--secondary vt-btn--sm" onClick={onCsv}>CSV</button>
          <button type="button" className="vt-btn vt-btn--secondary vt-btn--sm" onClick={onPng}>PNG</button>
        </div>
        <p className="vt-note">{excluded}</p>
      </div>
    )
  }

  return (
    <>
      <div className="vt-lead">
        <SummaryBullets items={summaryPoints(sentence)} />
        <div className="vt-actions">
          <a className="vt-rows" href={rawRowsHref({ metric: 'places-needing-visit', side: 'num', scope })}>→ <span className="vt-mono">{data.places.length}</span> rows</a>
          <span className="vt-actions-right">
            <button type="button" className="vt-btn vt-btn--secondary vt-btn--sm" onClick={onCsv}>CSV</button>
            <button type="button" className="vt-btn vt-btn--secondary vt-btn--sm" onClick={onPng}>PNG</button>
          </span>
        </div>
      </div>

      {data.places.map(p => {
        const open = openId === p.place_id
        return (
          <div key={p.place_id} className={open ? 'vt-open' : undefined}>
            <button
              type="button"
              className="vt-place"
              aria-expanded={open}
              onClick={() => setOpenId(open ? null : p.place_id)}
            >
              <span className="vt-place-title">
                <span className="vt-place-name">{p.place_name}</span>
                <span className={`vt-badge ${open ? 'vt-badge--page' : ''}`}>{p.channel}</span>
                <span className="vt-city">{p.city_code || '—'} city</span>
                <span className="vt-caret">{open ? '▾' : '▸'}</span>
              </span>
              <span className="vt-counts">
                <span><span className="vt-faint"><a href={defHref('recerts-due')} className="vt-faint">recerts</a></span> <span className="vt-mono">{p.recerts_due}</span></span>
                <span><span className="vt-faint"><a href={defHref('never-certified')} className="vt-faint">never cert.</a></span> <span className="vt-mono">{p.never_certified}</span></span>
                <span><span className="vt-faint"><a href={defHref('last-in-person-session')} className="vt-faint">last in-person</a></span> <span className="vt-mono">{p.last_in_person_session_on ? fmtDate(p.last_in_person_session_on) : 'none'}</span></span>
                <span><span className="vt-faint"><a href={defHref('pending-requests')} className="vt-faint">requests</a></span> <span className="vt-mono">{p.pending_requests}</span></span>
              </span>
              <span className="vt-why">{p.why}</span>
            </button>
            {open && (
              <>
                <div className="vt-member" style={{ gap: 2 }}>
                  <a className="vt-rows vt-rows--inline" href={rawRowsHref({ metric: 'recerts-due', side: 'num', scope, place_id: p.place_id, due_state: 'due' })}>→ <span className="vt-mono">{p.recerts_due}</span> rows (recerts)</a>
                  <a className="vt-rows vt-rows--inline" href={rawRowsHref({ metric: 'never-certified', side: 'num', scope, place_id: p.place_id, due_state: 'never' })}>→ <span className="vt-mono">{p.never_certified}</span> rows (never certified)</a>
                  <a className="vt-rows vt-rows--inline" href={rawRowsHref({ metric: 'trainer-request', side: 'num', scope, place_id: p.place_id, state_code: 4020 })}>→ <span className="vt-mono">{p.pending_requests}</span> rows (requests)</a>
                </div>
                {detailError && <p className="vt-error">{detailError}</p>}
                {!detail && !detailError && <p className="vt-note">Loading FieldSpecialist…</p>}
                {detail && detail.specialist.length === 0 && <p className="vt-note">No FieldSpecialist with a mandatory course at this place.</p>}
                {detail && detail.specialist.map(m => (
                  <div key={m.specialist_id} className="vt-member">
                    <span className="vt-member-title">
                      <span className="vt-member-name">{m.name}</span>
                      <span className="vt-emp">{m.emp_id ?? '—'}</span>
                    </span>
                    <span className="vt-chips">{m.courses.map(c => <Chip key={c.course_name + (c.stream ?? '')} c={c} />)}</span>
                    <a className="vt-link" href={logInterventionHref(m.specialist_id)}>Log intervention</a>
                  </div>
                ))}
                <div className="vt-foot">
                  <a className="vt-btn vt-btn--primary" href={startSessionHref(p.place_id)}>Start session at <span className="vt-mono">{p.place_name}</span></a>
                  <p className="vt-caption vt-faint">Opens V2-LOG in field mode with this place pre-selected. Nothing is written from this screen.</p>
                </div>
              </>
            )}
          </div>
        )
      })}

      <p className="vt-note">Certified (MPLE) and certified (in-person) are separate streams and never blend. {excluded}</p>
    </>
  )
}
