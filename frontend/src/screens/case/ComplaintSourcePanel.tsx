/**
 * ComplaintSourcePanel.tsx — V2-COMPLAINT (spec 217, pack C1/C3/C4/C5/C6b/C7b/C8).
 *
 * design-gate: ignore — pixel-faithful translation of the VENDORED auteur design
 * specs/217-specialist-360-v2/design/V2-COMPLAINT.html (states 1–3), not up-tree of
 * this file. Copy is lifted from that mock; nothing here is invented.
 *
 * A guest panel inside the kept case screen (S2S7CaseFlow §5c). It reads
 * GET …/source-panel and its CSV twin; it owns NO write. The three writes render
 * visibly disabled with the honest reason until their owners exist:
 *   route            → V2-specialist's trainer-request endpoint exists; complaint routing metadata is unsupported
 *   canonical cat.   → specialist_wbr.canonical_issue_decision (no migration number)
 *   correct attrib.  → specialist_wbr.attribution_correction (no migration number)
 * Never touches pipeline_status, order_fact or TrainingAcademy.* (hld §2).
 */

import { useRef, useState } from 'react'
import { useApi } from '../../api/client'
import {
  composeComplaintSentence,
  downloadSourcePanelCsv,
  sourcePanelUrl,
  DASH,
  type SignalSide,
  type SourcePanelResponse,
} from '../../api/complaintSource'
import { Skeleton, SkeletonRows, ErrorBanner, ButtonBusy } from '../../components/UXStates'
import { downloadElementAsPng } from '../../lib/export-utils'
import { fmtIST, fmtISTDate } from '../../lib/time'
import './complaint-source.css'

const WEEKS = 8

// Honest strings (verification §3 — these are locked empties, not dummies).
const ROUTE_BLOCKED = 'Routing from a complaint is not available yet.'
const CANONICAL_BLOCKED = 'Canonical-category writes need specialist_wbr.canonical_issue_decision, which has no migration number allocated yet.'
const ATTRIBUTION_BLOCKED = 'Attribution corrections need specialist_wbr.attribution_correction, which has no migration number allocated yet.'
const COMMENT_REVEAL_BLOCKED = 'Comment reveal is not wired: POST /v1/specialist/{id}/reveal-pii accepts FieldSpecialist fields only, not the customer comment.'
const CONSUMERS_NOT_COMPUTED = 'downstream impact not computed — correction still allowed, logged'

const num = (v: number | null | undefined): string => (v === null || v === undefined ? DASH : String(v))
const str = (v: string | null | undefined): string => (v ? v : DASH)
const fmtDate = (iso: string | null | undefined): string => (iso ? fmtISTDate(iso) : DASH)

function stateNote(code: number): string | null {
  if (code === 840) return 'case on hold'
  if (code === 850) return 'post-closure decision'
  if (code === 860) return 'merged duplicate — reads follow the surviving case'
  return null
}

export function ComplaintSourcePanel({ vocCaseId }: { vocCaseId?: number }) {
  const url = vocCaseId ? sourcePanelUrl(vocCaseId, WEEKS) : null
  const req = useApi<SourcePanelResponse>(url)
  const captureRef = useRef<HTMLDivElement>(null)
  const [csvBusy, setCsvBusy] = useState(false)
  const [pngBusy, setPngBusy] = useState(false)
  const [exportError, setExportError] = useState<string | null>(null)
  const [sheetOpen, setSheetOpen] = useState(false)
  const [patientNumber, setPatientNumber] = useState<string | null>(null)
  const [revealBusy, setRevealBusy] = useState(false)
  const [revealError, setRevealError] = useState<string | null>(null)

  if (!vocCaseId) return null  // absent case → host owns its own 404 (lld §6)

  if (req.loading && !req.data) {
    return (
      <div className="cs-root" aria-busy="true">
        <Skeleton height={120} radius={10} />
        <SkeletonRows count={3} height={72} />
      </div>
    )
  }
  if (req.error && !req.data) {
    if (/not found/i.test(req.error)) return null
    // 503 fact-absent / build-run → shared-lld §3 detail verbatim + retry, never an empty panel
    return <ErrorBanner message="Could not load complaint source" detail={req.error} onRetry={req.retry} />
  }
  if (!req.data) return null

  const d = req.data
  const sentence = composeComplaintSentence(d.sentence_slots)
  const [verified, survey] = d.signals
  const stateCode = d.case_status.state_code
  const writesOnHold = stateCode === 840
  const note = stateNote(stateCode)
  const window = `${WEEKS} weeks`
  const period = `${fmtDate(d.period.since)} → ${fmtDate(d.period.until)}`

  const onCsv = async () => {
    setExportError(null); setCsvBusy(true)
    try { await downloadSourcePanelCsv(vocCaseId, WEEKS) }
    catch (e) { setExportError(String((e as Error)?.message ?? e)) }
    finally { setCsvBusy(false) }
  }
  const onPng = async () => {
    if (!captureRef.current) return
    setExportError(null); setPngBusy(true)
    try {
      // GOV-2: the revealed patient number lives in state; hide it from the snapshot.
      const prior = patientNumber
      setPatientNumber(null)
      await new Promise(r => setTimeout(r, 0))
      await downloadElementAsPng(captureRef.current, `source-panel_${vocCaseId}.png`, { asOf: d.as_of, footer: false })
      setPatientNumber(prior)
    } catch (e) { setExportError(String((e as Error)?.message ?? e)) }
    finally { setPngBusy(false) }
  }
  // C3 — the existing audited case reveal (customer_phone). Mirrors S2CasePage.reveal.
  const onReveal = async () => {
    setRevealError(null); setRevealBusy(true)
    try {
      const r = await fetch(`/voc-complaints/v1/voc/case/${vocCaseId}/reveal`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        redirect: 'manual',
        body: JSON.stringify({ fields: ['customer_phone'], reason: 'complaint-source-panel' }),
      })
      if (!r.ok) throw new Error(`reveal failed (${r.status})`)
      const data = await r.json()
      setPatientNumber(data.customer_phone ?? null)
    } catch (e) { setRevealError(String((e as Error)?.message ?? e)) }
    finally { setRevealBusy(false) }
  }

  return (
    <div className="cs-root" ref={captureRef} data-complaint-source-capture data-voc-case-id={vocCaseId}>
      {/* header */}
      <div className="cs-head">
        <div className="cs-head__title">
          <h2 className="cs-h3">Complaint → source</h2>
          <span className="cs-caption cs-caption--muted">Panel within the case, full width</span>
        </div>
        <div className="cs-head__meta">
          <span className="cs-caption cs-caption--muted">Scope <strong>this case only</strong></span>
          <span className="cs-vsep" />
          <span className="cs-caption cs-caption--muted">Period <strong>{period} ({window})</strong></span>
          <span className="cs-vsep" />
          <span className="cs-caption cs-caption--muted">Filters <strong>this request only</strong></span>
          <span className="cs-vsep" />
          <span className="cs-caption cs-caption--muted">Data as of <strong>{fmtIST(d.as_of)}</strong></span>
          {d.provisional && <span className="cs-badge cs-badge--accent">Latest period provisional</span>}
          <span className="cs-head__btns">
            <ButtonBusy className="btn btn--ghost btn--sm" busy={csvBusy} onClick={onCsv}>CSV</ButtonBusy>
            <ButtonBusy className="btn btn--ghost btn--sm" busy={pngBusy} onClick={onPng}>PNG</ButtonBusy>
          </span>
        </div>
      </div>
      {exportError && <ErrorBanner message="Export failed" detail={exportError} />}
      {note && <div className="cs-note"><span className="cs-label">{d.case_status.alias}</span> <span className="cs-caption">{note}</span></div>}

      {/* verdict */}
      <div className="cs-verdict">
        <div className="cs-verdict__kicker">Verdict</div>
        <div className="cs-verdict__body">
          <div className="cs-verdict__headline" data-fold="above">
            Request <span className="cs-mono">{str(d.sentence_slots['request-id'])}</span> was drawn by {str(d.sentence_slots['specialist-name'])}, {str(d.sentence_slots['hub-name'])} hub — <span className="cs-verdict__agreement">{sentence.agreement}</span>.
          </div>
          <ul className="cs-verdict__bullets">
            {sentence.bullets.map(b => <li key={b}>{b}</li>)}
          </ul>
        </div>
        {d.agreement === 'disagree' && (
          <div className="cs-verdict__foot">Both halves of the mixed result are stated. The canonical category decides the case; the sentence does not.</div>
        )}
      </div>

      {/* resolved FieldSpecialist */}
      <div className="cs-card cs-card--tight">
        <div className="cs-row">
          <div className="cs-facts">
            <span className="cs-fact">
              <span className="cs-overline">Resolved FieldSpecialist</span>
              <span className="cs-fact__value">
                <span className="cs-fact__h4">{str(d.specialist?.name_canonical)}</span>
                <span className="cs-fact__emp">EMP {str(d.specialist?.emp_id)}</span>
              </span>
            </span>
            <span className="cs-fact"><span className="cs-overline">Hub</span><span className="cs-label">{str(d.hub?.hub_name)}</span></span>
            <span className="cs-fact"><span className="cs-overline">City</span><span className="cs-label">{str(d.hub?.city)}</span></span>
            <span className="cs-fact"><span className="cs-overline">Channel</span><span className="cs-badge">Channel {str(d.channel)}</span></span>
          </div>
          {d.specialist
            ? <a className="btn btn--ghost" href={d.specialist.href}>Open record</a>
            : <button type="button" className="btn btn--ghost" disabled title="No FieldSpecialist resolved for this request">Open record</button>}
        </div>
      </div>

      {/* signals */}
      <div className="cs-card">
        <div className="cs-card__head">
          <h3 className="cs-h4">Two signals, two definitions</h3>
          <span className="cs-caption cs-caption--muted">The two labels never share a header.</span>
        </div>
        <div className="cs-signals" data-inv5>
          <SignalCell
            side={verified}
            flag={d.agreement === 'disagree'}
            title="VPP (verified complaints): complaints verified by the VoC team and attributed to this FieldSpecialist. This is the trainer-incentive metric."
            windowLabel={`in ${period} (${window})`}
          />
          <SignalCell
            side={survey}
            grey={d.agreement === 'disagree' && survey.count_8w === 0}
            title="VPP (survey): painful pricks reported on the post-visit survey, as a count over completed orders in the window."
            windowLabel={`in ${period} (${window}) · n ${num(survey.denominator_n)}`}
          />
        </div>
        <p className="cs-caption cs-divergence">Verified-complaint VPP is the trainer-incentive metric and differs by definition from survey VPP.</p>
        {d.agreement === 'agree' && (
          <div className="cs-agree">
            <span className="cs-agree__label">Signals agree</span>
            <span className="cs-caption">Both the verified-complaint count and the survey count point the same way over {period}.</span>
          </div>
        )}
        {d.agreement === 'disagree' && (
          <div className="cs-disagree">
            <span className="cs-disagree__label">Signals disagree</span>
            <span className="cs-body-sm">{num(verified.count_8w)} verified complaints, {num(survey.count_8w)} survey flags on {num(survey.denominator_n)} draws. Neither number is wrong; they measure different things. The VoC lead's canonical category decides which numerator this event enters.</span>
          </div>
        )}
      </div>

      {/* cohort + intervention */}
      <div className="cs-card cs-card--tight">
        <div className="cs-cohort">
          <span className="cs-inline">
            <span className="cs-overline">Cohort</span>
            <span className="cs-badge">{d.cohort_badge ? `${d.cohort_badge.cohort_name} cohort` : 'Not in any cohort'}</span>
          </span>
          <span className="cs-inline">
            <span className="cs-overline">Last intervention</span>
            <span className="cs-body-sm">{d.last_intervention ? `${d.last_intervention.type} on ${fmtDate(d.last_intervention.occurred_on)}` : 'no intervention logged'}</span>
          </span>
          <span className="cs-caption cs-caption--muted">Certified (MPLE) {DASH} · certified (in-person) {DASH}. Never blended.</span>
        </div>
      </div>

      {/* customer comment */}
      <div className="cs-card">
        <div className="cs-card__head">
          <h3 className="cs-h4">The customer on this request</h3>
          <span className="cs-inline">
            <span className="cs-caption cs-caption--muted">NPS for this request</span>
            <span className="cs-nps">{num(d.nps_score)}</span>
          </span>
        </div>
        <div className="cs-comment">
          <div className="cs-comment__mask">{d.customer_comment_masked ?? DASH}</div>
          <div className="cs-caption cs-caption--muted" style={{ marginTop: 4 }}>{d.customer_comment_masked ? COMMENT_REVEAL_BLOCKED : 'No survey comment on this request.'}</div>
        </div>
        <div className="cs-reveal">
          <span className="cs-inline">
            <span className="cs-overline">Patient number</span>
            <span className="cs-mono cs-body-sm">{patientNumber ?? str(d.patient_number_masked)}</span>
          </span>
          <ButtonBusy className="btn btn--ghost btn--sm" busy={revealBusy} onClick={onReveal} disabled={!!patientNumber}>Reveal</ButtonBusy>
          <span className="cs-caption cs-caption--muted">Revealing is access-logged: your name, this case and the time are recorded and reviewed monthly.</span>
        </div>
        {revealError && <ErrorBanner message="Reveal failed" detail={revealError} />}
      </div>

      {/* raw rows + hub comparison */}
      <div className="cs-fold">
        <div className="cs-card">
          <div className="cs-card__head">
            <h3 className="cs-h4">This FieldSpecialist's recent painful pricks</h3>
            <a className="cs-caption" href={d.below_fold.specialist_rows_href}>→ {num(survey.count_8w)} rows</a>
          </div>
          <table>
            <thead>
              <tr>
                <th className="cs-th">Request</th>
                <th className="cs-th">Drawn</th>
                <th className="cs-th">Segment</th>
                <th className="cs-th">Source</th>
                <th className="cs-th">Verified</th>
              </tr>
            </thead>
            <tbody>
              {d.below_fold.recent_raw_rows.length === 0 && (
                <tr><td className="cs-td" colSpan={5}>{DASH}</td></tr>
              )}
              {d.below_fold.recent_raw_rows.map(r => (
                <tr key={r.request_id}>
                  <td className="cs-td cs-td--mono">{r.request_id}</td>
                  <td className="cs-td">{fmtDate(r.event_timestamp)}</td>
                  <td className="cs-td">{str(r.channel)}</td>
                  <td className="cs-td">{r.source === 'complaint'
                    ? <span className="cs-badge cs-badge--danger">Complaint</span>
                    : <span className="cs-badge">Survey</span>}</td>
                  <td className="cs-td">{DASH}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="cs-card">
          <h3 className="cs-h4" style={{ marginBottom: 12 }}>This hub, the two counts</h3>
          <table>
            <thead>
              <tr>
                <th className="cs-th">Signal</th>
                <th className="cs-th cs-th--r">Count</th>
                <th className="cs-th cs-th--r">Rows</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td className="cs-td cs-td--head">Verified complaints</td>
                <td className="cs-td cs-td--num">{num(d.below_fold.hub_complaint_count_8w)}</td>
                <td className="cs-td cs-td--r"><a className="cs-caption" href={d.below_fold.hub_complaint_rows_href}>→ {num(d.below_fold.hub_complaint_count_8w)} rows</a></td>
              </tr>
              <tr>
                <td className="cs-td cs-td--head">Survey painful pricks</td>
                <td className="cs-td cs-td--num">{num(d.below_fold.hub_survey_count_8w)}</td>
                <td className="cs-td cs-td--r"><a className="cs-caption" href={d.below_fold.hub_rows_href}>→ {num(d.below_fold.hub_survey_count_8w)} rows</a></td>
              </tr>
              <tr>
                <td className="cs-td">Completed orders, denominator</td>
                <td className="cs-td cs-td--num">{num(d.below_fold.hub_denominator_n)}</td>
                <td className="cs-td cs-td--r"><a className="cs-caption" href={d.below_fold.hub_denominator_rows_href}>→ {num(d.below_fold.hub_denominator_n)} rows</a></td>
              </tr>
            </tbody>
          </table>
          <div className="cs-caption cs-caption--muted" style={{ marginTop: 8 }}>The two counts are never added together; they answer different questions.</div>
        </div>
      </div>

      {/* actions — every write renders, none is live from this slice */}
      <div className="cs-card">
        <div className="cs-card__head">
          <h3 className="cs-h4">Actions</h3>
          <span className="cs-caption cs-caption--muted">Every action is append-only and attributed. Nothing here changes the employment record.</span>
        </div>
        <div className="cs-actions">
          <button type="button" className="btn btn--primary" disabled title={writesOnHold ? 'case on hold' : ROUTE_BLOCKED}>Route to trainer</button>
          <button type="button" className="btn btn--ghost" disabled title={writesOnHold ? 'case on hold' : ROUTE_BLOCKED}>Route to HMO</button>
          <button type="button" className="btn btn--ghost" disabled title={writesOnHold ? 'case on hold' : CANONICAL_BLOCKED}>Set canonical category</button>
          <button type="button" className="btn btn--ghost" onClick={() => setSheetOpen(true)} disabled={writesOnHold} title={writesOnHold ? 'case on hold' : undefined}>Correct attribution</button>
        </div>
        <div className="cs-actions__grid">
          <div className="cs-note">
            <div className="cs-label">Route</div>
            <p className="cs-body-sm" style={{ marginTop: 2 }}>Writes a pending request against the FieldSpecialist. Route recommended: {str(d.route_recommendation)}.</p>
            <div className="cs-honest">{writesOnHold ? 'case on hold' : ROUTE_BLOCKED}</div>
          </div>
          <div className="cs-note">
            <div className="cs-label">Set canonical category · VoC lead only{d.agreement === 'disagree' && <> <span className="cs-badge cs-badge--danger">Required while the signals disagree</span></>}</div>
            <div className="cs-chips">
              <label className="cs-chip"><input type="radio" name="cs-cat" disabled />Painful prick</label>
              <label className="cs-chip"><input type="radio" name="cs-cat" disabled />Hematoma</label>
              <label className="cs-chip"><input type="radio" name="cs-cat" disabled />Neither</label>
            </div>
            <label className="cs-field">
              <span className="cs-field__label">Reason <span className="cs-field__req">required</span></span>
              <input type="text" className="cs-input" placeholder="Recorded against the case and audited" disabled />
            </label>
            <p className="cs-caption" style={{ marginTop: 8, textWrap: 'pretty' }}>This category is the trainer-incentive VPP numerator and the hematoma numerator; when the complaint and the survey disagree, this decision is the canonical one and is audited.</p>
            <button type="button" className="btn btn--primary btn--sm" style={{ marginTop: 8 }} disabled title={CANONICAL_BLOCKED}>Save category</button>
            <div className="cs-honest">{writesOnHold ? 'case on hold' : stateCode === 850 ? `post-closure decision · ${CANONICAL_BLOCKED}` : CANONICAL_BLOCKED}</div>
          </div>
        </div>
      </div>

      {/* definitions */}
      <details className="cs-card cs-defs">
        <summary>Definitions<span className="cs-caption cs-caption--muted">Collapsed by default</span></summary>
        <div className="cs-defs__body">
          <dl>
            <dt>VPP (verified complaints)</dt><dd>Complaints verified by the VoC team and attributed to one FieldSpecialist. This is the trainer-incentive metric and differs by definition from survey VPP. The two are never added.</dd>
            <dt>VPP (survey)</dt><dd>Painful pricks reported on the post-visit survey, counted over completed orders in the window.</dd>
            <dt>Canonical category</dt><dd>Set by the VoC lead. It is the trainer-incentive VPP numerator and the hematoma numerator, and it decides the case when the complaint and the survey disagree. Audited.</dd>
            <dt>Active</dt><dd>Drew at least one completed order in the window: 30 days rolling, or the previous calendar period on weekly and monthly views. Never a roster or HR flag.</dd>
            <dt>Attribution correction</dt><dd>Supersedes, does not overwrite. Downstream figures are recomputed on the next nightly build.</dd>
            <dt>Test entities</dt><dd>Excluded once at the fact table, not by a name pattern on any screen. Test entities excluded: {num(d.test_excluded.specialist)} FieldSpecialist, {num(d.test_excluded.hubs)} hubs.</dd>
          </dl>
        </div>
      </details>

      {sheetOpen && (
        <AttributionSheet
          requestId={d.sentence_slots['request-id']}
          specialistName={d.specialist?.name_canonical ?? null}
          empId={d.specialist?.emp_id ?? null}
          onClose={() => setSheetOpen(false)}
        />
      )}
    </div>
  )
}

function SignalCell({ side, title, windowLabel, flag, grey }: {
  side: SignalSide; title: string; windowLabel: string; flag?: boolean; grey?: boolean
}) {
  const cls = ['cs-signal', flag ? 'cs-signal--flag' : '', grey ? 'cs-signal--grey' : ''].filter(Boolean).join(' ')
  return (
    <div className={cls} data-metric-id={side.metric_id}>
      <div className="cs-label"><span className="cs-signal__label" title={title}>{side.label}</span></div>
      <div className="cs-signal__value">
        <span className={`cs-signal__num${grey ? ' cs-signal__num--muted' : ''}`}>{num(side.count_8w)}</span>
        <span className="cs-caption">{windowLabel}</span>
      </div>
      <div className="cs-caption cs-signal__rows">
        <a href={side.rows_href}>→ {num(side.count_8w)} rows</a>
        {side.denominator_rows_href && <> · <a href={side.denominator_rows_href}>→ {num(side.denominator_n)} denominator rows</a></>}
      </div>
      {grey && <div className="cs-caption cs-caption--muted" style={{ marginTop: 4 }}>Zero survey flags is grey, not green: no events, not a good rate.</div>}
      {side.wire_state === 'needs_live_wire' && side.count_8w === null && (
        <div className="cs-caption cs-caption--muted" style={{ marginTop: 4 }}>Not wired: the canonical-decision table has no migration number yet.</div>
      )}
    </div>
  )
}

/** State 3 — correct-attribution sheet (C7b). Read-only until C7a's table exists:
 *  the roster and the consumer list are not computed, and the confirm is disabled. */
function AttributionSheet({ requestId, specialistName, empId, onClose }: {
  requestId: string | null; specialistName: string | null; empId: string | null; onClose: () => void
}) {
  return (
    <>
      <div className="cs-scrim" onClick={onClose} />
      <aside className="cs-sheet" role="dialog" aria-label="Correct attribution">
        <div>
          <div className="cs-overline">Append-only</div>
          <h2 className="cs-h4" style={{ marginTop: 2 }}>Correct attribution</h2>
          <p className="cs-caption" style={{ marginTop: 2 }}>Request <span className="cs-mono">{str(requestId)}</span> is currently attributed to {str(specialistName)} <span className="cs-mono">EMP {str(empId)}</span>. Pick the FieldSpecialist who actually drew this slot.</p>
        </div>
        <label className="cs-field">
          <span className="cs-field__label">Roster for that slot</span>
          <input type="text" className="cs-input" placeholder="Search the roster for that hub and slot" disabled />
        </label>
        <div className="cs-caption cs-caption--muted">Roster candidates are not wired: the roster-for-slot read has no owner in this slice.</div>
        <div className="cs-consumers">
          <div className="cs-label">What has already consumed this event</div>
          <p className="cs-caption" style={{ marginTop: 8 }}>{CONSUMERS_NOT_COMPUTED}</p>
          <p className="cs-caption" style={{ marginTop: 8, textWrap: 'pretty' }}>Supersedes, does not overwrite; recomputed on the next nightly build.</p>
        </div>
        <label className="cs-field">
          <span className="cs-field__label">Reason for the correction <span className="cs-field__req">required</span></span>
          <textarea className="cs-input" rows={2} style={{ height: 'auto', padding: 8 }} placeholder="Why the original attribution was wrong" disabled />
        </label>
        <div className="cs-honest">{ATTRIBUTION_BLOCKED}</div>
        <div className="cs-sheet__foot">
          <button type="button" className="btn btn--ghost" onClick={onClose}>Cancel</button>
          <button type="button" className="btn btn--primary" disabled title={ATTRIBUTION_BLOCKED}>Supersede attribution</button>
        </div>
      </aside>
    </>
  )
}
