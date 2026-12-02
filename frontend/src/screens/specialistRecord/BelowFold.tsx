/**
 * V2-specialist C12 — below the fold: violations (live v1 read, R69 reuse), linked VoC
 * cases, reschedules-by-reason (collapsed, not yet sourced — MEA-6), the raw-rows link
 * line, and the Definitions disclosure.
 * Implements sections 6–7 + raw rows + definitions of
 * specs/217-specialist-360-v2/design/V2-specialist.html (vendored pack).
 * design-gate: ignore — implements the vendored pack in specs/217-specialist-360-v2/design/.
 */
import { useEffect, useState } from 'react'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
import {
  getLinkedCases,
  getViolations,
  type LinkedCasesResponse,
  type ViolationListResponse,
} from '../../api/specialistRecord'
import { dash, fmtDay, rawRowsHash } from './recordHelpers'

const ISSUE_ORDER = ['FATAL', 'NON_FATAL', 'ATTITUDE', 'INTEGRITY'] as const
const ISSUE_LABEL: Record<string, string> = { FATAL: 'Fatal', NON_FATAL: 'Non-fatal', ATTITUDE: 'Attitude', INTEGRITY: 'Integrity' }
const FATAL_TITLE = 'Fatal: a protocol breach that is actionable on its own, regardless of rate.'

export function BelowFold({ specialistId }: { specialistId: number }) {
  const [viol, setViol] = useState<ViolationListResponse | null>(null)
  const [violError, setViolError] = useState<string | null>(null)
  const [linked, setLinked] = useState<LinkedCasesResponse | null>(null)
  const [linkedError, setLinkedError] = useState<string | null>(null)

  useEffect(() => {
    const ac = new AbortController()
    setViol(null); setViolError(null); setLinked(null); setLinkedError(null)
    getViolations(specialistId, ac.signal).then(setViol).catch(e => { if (!ac.signal.aborted) setViolError(String((e as Error)?.message ?? e)) })
    getLinkedCases(specialistId, ac.signal).then(setLinked).catch(e => { if (!ac.signal.aborted) setLinkedError(String((e as Error)?.message ?? e)) })
    return () => ac.abort()
  }, [specialistId])

  const byIssue = (issue: string) => {
    const rows = (viol?.results ?? []).filter(v => v.issue_type === issue && v.is_active)
    const latest = rows.slice().sort((a, b) => (a.penalty_date < b.penalty_date ? 1 : -1))[0]
    return { count: rows.length, latest }
  }
  const raw = linked?.raw_rows

  return (
    <>
      <div className="er-two">
        <section className="ui-card er-card" aria-label="Violations">
          <div className="er-card-head"><h2>6 · Violations, from Scheduler penalties</h2></div>
          {violError ? <div className="er-error">{violError}</div> : null}
          {!viol && !violError ? <div className="er-state">Loading violations…</div> : null}
          {viol ? (
            <div className="er-table-wrap">
              <table className="er-table">
                <thead>
                  <tr>
                    <th><span className="er-cell-def" title="Violation types are the Scheduler penalty enum: Fatal, Non-fatal, Attitude, Integrity.">Type</span></th>
                    <th className="er-r">Count</th>
                    <th>Latest</th>
                    <th>Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {ISSUE_ORDER.map(issue => {
                    const { count, latest } = byIssue(issue)
                    return (
                      <tr key={issue}>
                        <td className="er-head">
                          {issue === 'FATAL'
                            ? <span className="er-cell-def" title={FATAL_TITLE}>{ISSUE_LABEL[issue]}</span>
                            : ISSUE_LABEL[issue]}
                        </td>
                        <td className="er-r er-tab">{count}</td>
                        <td>{latest ? fmtDay(latest.penalty_date) : '—'}</td>
                        <td>{latest ? latest.reason : '—'}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          ) : null}
        </section>
        <section className="ui-card er-card" aria-label="Linked VoC cases">
          <div className="er-card-head"><h2>7 · Linked VoC cases</h2></div>
          {linkedError ? <div className="er-error">{linkedError}</div> : null}
          {!linked && !linkedError ? <div className="er-state">Loading linked cases…</div> : null}
          {linked ? (
            <>
              {linked.cases.length === 0 ? (
                <div className="er-state">No VoC case is linked to this FieldSpecialist&rsquo;s orders.</div>
              ) : (
                <div className="er-cases">
                  {linked.cases.map(c => (
                    <div className="er-case" key={c.voc_case_id}>
                      <a href={`#case:${c.voc_case_id}`}>case {c.voc_case_id}</a>
                      <span>{c.case_status ?? '—'} · {fmtDay(c.e_date)}</span>
                    </div>
                  ))}
                </div>
              )}
              <details className="ui-disc er-disc" style={{ marginTop: 'var(--space-md)' }}>
                <summary>
                  Reschedules by reason
                  <span className="ui-badge" style={{ color: 'var(--neutral-150)', background: 'var(--surface-inset)' }}>Not yet sourced</span>
                </summary>
                <div className="er-disc-body">
                  No reason field is available on the reschedule event yet. Until Scheduler emits one, this group stays
                  collapsed and empty rather than showing a guessed split. Owner: the Scheduler team.
                </div>
              </details>
            </>
          ) : null}
        </section>
      </div>

      <div className="er-raw">
        <span className="er-raw-title">Raw rows</span>
        <a href={`#${rawRowsHash(specialistId, 'completed', raw?.window_days ?? 90)}`}>→ {dash(raw?.completed_orders ?? null)} completed orders</a>
        <a href={`#${rawRowsHash(specialistId, 'painful', raw?.window_days ?? 90)}`}>→ {dash(raw?.painful_pricks ?? null)} painful pricks</a>
        <a href={`#${rawRowsHash(specialistId, 'hematoma', raw?.window_days ?? 90)}`}>
          → {raw?.hematoma_wire_state === 'live' ? dash(raw?.hematomas ?? null) : '—'} hematomas
        </a>
        <span className="er-cap">
          Numerator and denominator open separately.
          {raw?.hematoma_wire_state !== 'live' ? ` Hematomas: ${NEEDS_LIVE_WIRE} (MEA-4). An em dash means unknown, not zero.` : ''}
        </span>
      </div>

      <details className="ui-disc er-disc">
        <summary>Definitions<span className="er-cap">Collapsed by default</span></summary>
        <div className="er-disc-body">
          <dl className="ui-defs">
            <dt>Active</dt>
            <dd>Drew at least one completed order in the window: 30 days rolling, or the previous calendar period on weekly and monthly views. Never a roster or HR flag. Rostered FieldSpecialist with no draws appear as a greyed no-draws row.</dd>
            <dt>Hematoma attribution</dt>
            <dd>Customer VOC sheet, Request ID → MAX(SPECIALIST_ID). Requests served by two FieldSpecialist carry the multi-FieldSpecialist flag; the failure mode is that the wrong operator carries the event.</dd>
            <dt>n too low</dt>
            <dd>The denominator is under the metric floor, so no rate renders. It does not mean zero events. DV VPP floor: 20 DV completed orders. DV reschedule review floor: 5 DV events.</dd>
            <dt>{NEEDS_LIVE_WIRE}</dt>
            <dd>A dashed outline means source data is unavailable. The value is unknown, not zero or empty.</dd>
            <dt>Training streams</dt>
            <dd>MPLE online, mirrored in TrainingAcademy; in-person is training_offline, written only by the offline training record. Certified (MPLE) and certified (in-person) are separate columns, never blended.</dd>
            <dt>Test entities</dt>
            <dd>Excluded once at the fact table, not by a name pattern on any screen.</dd>
          </dl>
        </div>
      </details>
    </>
  )
}
