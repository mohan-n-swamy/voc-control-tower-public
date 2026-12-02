// People Movements — spec 207 v3 (admin-only).
// Sections collapsed by default (Mohan 2026-07-31); each header shows the
// count + a Show/Hide affordance, and EVERY section carries its full list:
// new joiners · offboard queue · in-TrainingAcademy-not-in-org · identity review.
// Design system only; shell-wrapped like every sibling screen.

import { useRef, useState, type ReactNode, type RefObject } from 'react'

import { flushSync } from 'react-dom'

import { useApi, apiDownload, apiPost, API_REQUEST_TIMEOUT_MS } from '../../api/client'
import { ACADEMY_BASE } from '../../lib/academy-api'
import { CopyExportButtons } from '../../components/CopyExportButtons'
import { SummaryBullets } from '../../components/SummaryBullets'
import { AcademyShell } from './academyKit'

type MovementRow = {
  event_id: number
  person_id: number
  name: string
  dept: string
  designation: string | null
  manager_name: string | null
  manager_email: string | null
  city: string | null
  emp_id: string | null
  detected_at: string
  last_seen_at: string | null
  absent_syncs: number | null
}

type GhostRow = {
  employee_code: string
  name: string | null
  email: string | null
  designation: string | null
  department: string | null
}

type ReviewItem = {
  kind: string
  who: string
  email: string | null
  detail: string | null
}

type MovementsResponse = {
  joiners: MovementRow[]
  leavers: MovementRow[]
  ghosts: GhostRow[]
  review: { unresolved: number; open_conflicts: number; mple_no_code?: number; items: ReviewItem[] }
  generated_at: string
}

function relTime(iso: string | null): string {
  if (!iso) return '—'
  const ms = Date.now() - new Date(iso).getTime()
  const h = Math.floor(ms / 3_600_000)
  if (h < 1) return 'just now'
  if (h < 24) return `${h}h ago`
  return `${Math.floor(h / 24)}d ago`
}

/** Collapsed-by-default section: header always visible (title · count ·
 *  hint · actions · Show/Hide), list only when expanded. */
function Section({
  title,
  count,
  hint,
  actions,
  empty,
  bodyRef,
  children,
}: {
  title: string
  count: number
  hint: string
  actions?: (expand: () => void) => ReactNode
  empty: string
  /** PNG export target: the list card (rendered only while the section is open). */
  bodyRef?: RefObject<HTMLDivElement | null>
  children: ReactNode
}): JSX.Element {
  const [open, setOpen] = useState(false)
  return (
    <>
      <div className="card cardhead">
        <div className="cardhead-t">
          <h3>
            {title} <span className="chip">{count}</span>
          </h3>
          <SummaryBullets items={[hint]} />
        </div>
        {actions?.(() => flushSync(() => setOpen(true)))}
        <button
          type="button"
          className="btn"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          {open ? 'Hide list ▴' : 'Show list ▾'}
        </button>
      </div>
      {open && (
        <div className="card" ref={bodyRef}>
          {count === 0 ? <div className="xempty">{empty}</div> : children}
        </div>
      )}
    </>
  )
}

export default function PeopleMovements(): JSX.Element {
  const { data, loading, error, retry } = useApi<MovementsResponse>(
    `${ACADEMY_BASE}/people/movements`,
  )

  const joinersRef = useRef<HTMLDivElement>(null)
  const leaversRef = useRef<HTMLDivElement>(null)
  const ghostsRef = useRef<HTMLDivElement>(null)
  const reviewRef = useRef<HTMLDivElement>(null)

  const [actionError, setActionError] = useState<string | null>(null)
  const [acking, setAcking] = useState<number | null>(null)

  const ack = (eventId: number): void => {
    if (acking !== null) return
    setAcking(eventId)
    setActionError(null)
    apiPost<Record<string, never>, { ok: boolean }>(
      `${ACADEMY_BASE}/people/movements/${eventId}/ack`, {}, { timeoutMs: API_REQUEST_TIMEOUT_MS },
    ).then(retry).catch((err: unknown) => setActionError(`Could not acknowledge movement: ${String(err)}`)).finally(() => setAcking(null))
  }

  const download = (path: string, fallback: string): void => {
    setActionError(null)
    apiDownload(`${ACADEMY_BASE}${path}`, fallback).catch((err: unknown) => setActionError(`Download failed: ${String(err)}`))
  }

  let body: JSX.Element
  if (loading) {
    body = <div className="card">Loading people movements…</div>
  } else if (error || !data) {
    body = (
      <div className="card">
        <p>Could not load people movements. Admin access is required for this screen.</p>
        <button className="btn" onClick={retry}>Retry</button>
      </div>
    )
  } else {
    body = (
      <>
        {actionError && <div className="card" role="alert">{actionError}</div>}
        <Section
          title="New joiners"
          count={data.joiners.length}
          hint={`From the daily Darwinbox HR sync · as of ${relTime(data.generated_at)}`}
          empty="No new joiners since last sync."
          bodyRef={joinersRef}
          actions={(expand) => (
            <>
              <button
                className="btn"
                onClick={() => download('/people/download/joiners.xlsx', 'mple_joiners.xlsx')}
              >
                MPLE upload .xlsx
              </button>
              <CopyExportButtons
                filename="TrainingAcademy-people-joiners"
                headers={['Name', 'Department', 'Designation', 'Manager', 'Manager email', 'City', 'Employee code', 'Detected at']}
                rows={data.joiners.map((j) => [
                  j.name, j.dept, j.designation ?? '', j.manager_name ?? '', j.manager_email ?? '',
                  j.city ?? '', j.emp_id ?? '', j.detected_at,
                ])}
                asOf={data.generated_at}
                label="New joiners"
                modes={['csv', 'png']}
                beforePng={expand}
                pngTarget={joinersRef}
              />
            </>
          )}
        >
          <table>
            <tbody>
              {data.joiners.map((j) => (
                <tr key={j.event_id}>
                  <td>{j.name}</td>
                  <td>{j.dept}</td>
                  <td>{j.manager_name ? `under ${j.manager_name}` : '—'}</td>
                  <td>{j.city ?? '—'}</td>
                  <td>{relTime(j.detected_at)}</td>
                  <td>{j.emp_id ? '' : 'no employee code'}</td>
                  <td>
                    <button className="btn" disabled={acking !== null} onClick={() => ack(j.event_id)}>Ack</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>

        <Section
          title="Offboard queue"
          count={data.leavers.length}
          hint="Absent from the Darwinbox active dataset for 2+ syncs — review, then upload to MPLE"
          empty="Offboard queue is clear."
          bodyRef={leaversRef}
          actions={(expand) => (
            <>
              <button
                className="btn"
                onClick={() => download('/people/download/offboard-edit.xlsx', 'mple_offboard_edit.xlsx')}
              >
                Edit .xlsx
              </button>
              <button
                className="btn"
                onClick={() => download('/people/download/offboard-delete.xlsx', 'mple_offboard_delete.xlsx')}
              >
                Delete .xlsx
              </button>
              <CopyExportButtons
                filename="TrainingAcademy-people-offboard-queue"
                headers={['Name', 'Department', 'Designation', 'Manager', 'City', 'Employee code', 'Last seen at', 'Syncs absent', 'Detected at']}
                rows={data.leavers.map((l) => [
                  l.name, l.dept, l.designation ?? '', l.manager_name ?? '', l.city ?? '',
                  l.emp_id ?? '', l.last_seen_at ?? '', l.absent_syncs ?? 0, l.detected_at,
                ])}
                asOf={data.generated_at}
                label="Offboard queue"
                modes={['csv', 'png']}
                beforePng={expand}
                pngTarget={leaversRef}
              />
            </>
          )}
        >
          <table>
            <tbody>
              {data.leavers.map((l) => (
                <tr key={l.event_id}>
                  <td>{l.name}</td>
                  <td>{l.dept}</td>
                  <td>last seen {relTime(l.last_seen_at)}</td>
                  <td>{l.absent_syncs ?? 0} syncs absent</td>
                  <td>
                    <button className="btn" disabled={acking !== null} onClick={() => ack(l.event_id)}>Ack</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>

        <Section
          title="In TrainingAcademy, not in the org"
          count={data.ghosts.length}
          hint="Active MPLE accounts with no active HR person at all (TTBS vendor accounts excluded) — included in the Delete .xlsx. These exits predate the people spine, so the offboard queue above never saw them."
          empty="Every active TrainingAcademy learner maps to an HR-active person."
          bodyRef={ghostsRef}
          actions={(expand) => (
            <>
              <button
                className="btn"
                onClick={() => download('/people/download/ghosts.csv', 'academy_ghosts.csv')}
              >
                Server CSV
              </button>
              <CopyExportButtons
                filename="TrainingAcademy-people-ghosts"
                headers={['Name', 'Employee code', 'Email', 'Designation', 'Department']}
                rows={data.ghosts.map((g) => [
                  g.name ?? '', g.employee_code, g.email ?? '', g.designation ?? '', g.department ?? '',
                ])}
                asOf={data.generated_at}
                label="In TrainingAcademy, not in the org"
                modes={['csv', 'png']}
                beforePng={expand}
                pngTarget={ghostsRef}
              />
            </>
          )}
        >
          <table>
            <tbody>
              {data.ghosts.map((g) => (
                <tr key={g.employee_code}>
                  <td>{g.name ?? g.employee_code}</td>
                  <td>{g.employee_code}</td>
                  <td>{g.email ?? '—'}</td>
                  <td>{g.designation ?? '—'}</td>
                  <td>{g.department ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>

        <Section
          title="Identity review"
          count={data.review.unresolved + data.review.open_conflicts + (data.review.mple_no_code ?? 0)}
          hint={`${data.review.mple_no_code ?? 0} MPLE accounts with no employee code (not in TrainingAcademy until fixed in MPLE) · ${data.review.unresolved} unresolved identities · ${data.review.open_conflicts} open conflicts (duplicate mobiles, HR/FieldSpecialist-360 status disagreements)`}
          empty="No identities awaiting review."
          bodyRef={reviewRef}
          actions={(expand) => (
            <>
              <button
                className="btn"
                onClick={() => download('/people/download/review.csv', 'identity_review.csv')}
              >
                Review .csv
              </button>
              <CopyExportButtons
                filename="TrainingAcademy-people-identity-review"
                headers={['Kind', 'Who', 'Email', 'Detail']}
                rows={data.review.items.map((it) => [it.kind, it.who, it.email ?? '', it.detail ?? ''])}
                asOf={data.generated_at}
                label="Identity review"
                modes={['csv', 'png']}
                beforePng={expand}
                pngTarget={reviewRef}
              />
            </>
          )}
        >
          <table>
            <tbody>
              {data.review.items.map((it, i) => (
                <tr key={`${it.kind}-${it.who}-${i}`}>
                  <td>{it.kind.replace('conflict:', 'conflict: ').replaceAll('_', ' ')}</td>
                  <td>{it.who}</td>
                  <td>{it.email ?? '—'}</td>
                  <td>{it.detail ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>

        <div className="card cardhead">
          <div className="cardhead-t">
            <h3>Enriched roster</h3>
            <div className="cardhint">
              Every FieldSpecialist with Darwinbox + FieldSpecialist 360 + TrainingAcademy fields and a match column
            </div>
          </div>
          <button
            className="btn"
            onClick={() => download('/people/download/enriched.csv', 'specialist_enriched.csv')}
          >
            Roster .csv
          </button>
        </div>
      </>
    )
  }

  return (
    <AcademyShell active="people">
      <section id="people">
        <div className="head">
          <div>
            <h1>People Movements</h1>
            <SummaryBullets items={[
              'Review new joiners, offboarding and identity exceptions from the daily HR sync.',
              'Download the relevant rows for review and MPLE updates.',
            ]} />
          </div>
        </div>
        {body}
      </section>
    </AcademyShell>
  )
}
