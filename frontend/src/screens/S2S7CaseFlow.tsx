import { useState, useEffect, useRef } from 'react'
import { Icon } from '../components/Icon'
import { AppShell } from '../components/AppShell'
import { Skeleton, SkeletonRows, ErrorBanner, EmptyState, ButtonBusy, PhaseWait, StepWait } from '../components/UXStates'
// vocData imports below are CONFINED to S3-S7 demo screens. S2CasePage uses
// none of them — it goes through useApi and renders empty states when the
// API returns no data. See docs/audits/2026-05-16-phase2-fixture-rip-audit.md.
import { JOURNEY, LLM_CARDS, TRANSCRIPT } from '../data/vocData'
import { useApi, apiFetch, apiPost, ApiPostError } from '../api/client'
import type { CasePanel } from '../api/types'
import { useTier } from '../lib/tier'
import { fmtIST } from '../lib/time'
import { scopePanelToCase } from '../lib/casePanel'
import { CustomerPromiseEditor } from '../components/capa/CustomerPromiseEditor'
import { CapaBridgePanel } from '../components/capa/CapaBridgePanel'
import type { CapaVerdictSeed } from '../components/capa/capaModel'
import { SpecialistViolationsPanel } from '../components/case/SpecialistViolationsPanel'
import { CustomerHistoryPanel } from '../components/case/CustomerHistoryPanel'
import { ComplaintSourcePanel } from './case/ComplaintSourcePanel'
import { RcaCaseResolutionAction, RcaPanel, type RcaCompletionOverride } from '../components/rca/RcaPanel'

interface TestItem {
  test_name: string | null; package_name: string | null; test_code: string | null
  reported: boolean; is_fasting: boolean | null
  // /tests endpoint returns these as STRINGS (epoch seconds + ISO) — backend
  // type says number but the wire is a string. We accept both defensively.
  report_tat_minutes?: string | number | null  // ISO timestamp on the wire
  completed_at?: string | number | null         // Unix epoch (string of float seconds)
}
interface TestsResp { request_id: string; count: number; tests: TestItem[] }

interface CallAttempt {
  import_row_id: number | null; cdr_call_id: string; call_started_at: string | null
  call_status: string | null; talk_time_s: number | null; agent_name: string | null
  agent_email: string | null; recording_url: string | null; customer_phone: string | null
  // CDR-native transcript + LLM summary (populated after cdr_stt_llm_backfill runs)
  transcript_id: number | null; summary_text: string | null; call_outcome: string | null
  customer_sentiment: string | null; key_issues: string[] | null
  // Optional — only present when ?include_transcript=true was passed
  raw_text_redacted?: string | null; duration_s?: number | null; transcribed_at?: string | null
}
interface CallAttemptsResp {
  voc_case_id: number; total_attempts: number; answered_count: number
  attempts: CallAttempt[]
}

/* ── Case-page header shape derived from the live CasePanel.
 *
 * 2026-05-16 Phase-2 fixture-rip: previously this file defined a `DEMO`
 * constant plus `panelToDemo()` that merged live data over fixture defaults.
 * Both removed; the only path now is `panelToCaseHeader(livePanel)` which
 * returns null-able fields so the UI can render empty state instead of
 * fixture content.
 */
interface CaseHeader {
  id: string; source: string; category: string
  hub: string; city: string
  customer: string; customerFull: string
  mobile_last4: string; mobile_full: string
  request_id: string
  nps: number | null
  verbatim: string | null
  age: string
  agent: string
}

/** Case age display. < 48h shows "Nh Mm"; ≥ 48h folds to days/weeks/months
 *  so old cases don't read "2276h 13m". QW-6 2026-05-19. */
function fmtCaseAge(receivedAt: string): string {
  const diffMin = Math.floor((Date.now() - new Date(receivedAt).getTime()) / 60000)
  if (diffMin < 60) return `${diffMin}m`
  const hours = Math.floor(diffMin / 60)
  if (hours < 48) return `${hours}h ${diffMin % 60}m`
  const days = Math.floor(hours / 24)
  if (days < 14) return `${days}d`
  const weeks = Math.floor(days / 7)
  if (weeks < 8) return `${weeks}w`
  const months = Math.floor(days / 30.44)
  return `${months}mo`
}

function panelToCaseHeader(p: CasePanel): CaseHeader {
  const c = p.case
  const age = fmtCaseAge(c.received_at)
  return {
    // 2026-05-17: prefer VOC-{voc_case_id} as the display id — source_pk is
    // an opaque UUID for nps_flagged ("77a9ae1a-...") or a legacy:N prefix
    // for legacy_sheet rows. Neither makes sense as a header label.
    // VOC-N is the canonical user-facing id used in kanban + search results
    // + audit logs. Fallback only if voc_case_id is missing (defensive).
    id: c.voc_case_id != null ? `VOC-${c.voc_case_id}` : (c.source_pk || 'Case'),
    source: c.source,
    category: c.voc_category ?? 'Unknown',
    hub: '—',
    city: c.city ?? '—',
    // 2026-05-19: customer_name no longer masked by default at the API
    // layer (only phone + tests + addresses still mask). Read it directly
    // from the customer_360 panel; fall back to '[CUSTOMER]' only if the
    // backend payload genuinely lacks a name.
    customer: p.customer_360?.customer?.customer_name ?? '[CUSTOMER]',
    customerFull: p.customer_360?.customer?.customer_name ?? 'Customer',
    // 2026-05-18: wire mobile_last4 from customer_360 (backend masks to last4 after PII mask)
    mobile_last4: p.customer_360?.customer?.mobile_last4 ?? '—',
    mobile_full: '—',
    request_id: c.request_id ?? '—',
    nps: c.nps_score ?? null,
    verbatim: c.summary ?? null,
    age,
    agent: c.assigned_to ?? 'MN',
  }
}

/* ── Shared sub-components ── */

function SourceChip({ source }: { source: string }) {
  // Accept both DB enum and short-code keys — wire is inconsistent.
  const m: Record<string, { cls: string; label: string }> = {
    nps:              { cls: 'chip--orange', label: 'NPS' },
    nps_flagged:      { cls: 'chip--orange', label: 'NPS' },
    social:           { cls: 'chip--red',    label: 'Social' },
    fd:               { cls: 'chip--amber',  label: 'FreshDesk' },
    freshdesk_webhook:{ cls: 'chip--amber',  label: 'FreshDesk' },
    legacy_sheet:     { cls: 'chip--outline',label: 'Legacy' },
  }
  const v = m[source] ?? { cls: 'chip--outline', label: source }
  return <span className={`chip chip--dot ${v.cls}`}>{v.label}</span>
}

function AgentAvatar({ id }: { id: string }) {
  const colors: Record<string, string> = { RK: 'var(--brand-orange)', SK: 'var(--brand-green)', MN: 'var(--brand-grey)', PR: 'var(--ink-700)' }
  return <span className="avatar sm" style={{ background: colors[id] ?? 'var(--brand-grey)' }}>{id}</span>
}

function SocialRequestLinkPanel({ vocCaseId, onLinked }: { vocCaseId: number; onLinked: () => void }) {
  const [requestId, setRequestId] = useState('')
  const [status, setStatus] = useState<'idle' | 'saving' | 'success'>('idle')
  const [error, setError] = useState<string | null>(null)

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    const value = requestId.trim()
    if (!value) { setError('Enter the request ID before linking.'); return }
    setError(null)
    setStatus('saving')
    try {
      await apiPost<{ request_id: string }, unknown>(
        `/voc-complaints/v1/voc/case/${vocCaseId}/link-request-id`,
        { request_id: value },
      )
      setStatus('success')
      onLinked()
    } catch (err) {
      setStatus('idle')
      setError(err instanceof ApiPostError ? err.message : 'Link failed. Retry in a moment.')
    }
  }

  return (
    <section aria-labelledby="request-link-title" style={{ background: '#FFFFFF', border: '1px solid #E3E4E4', borderTop: '2px solid #F7941D', borderRadius: '0 0 6px 6px', overflow: 'hidden', marginBottom: 16 }}>
      <div style={{ padding: '16px 18px 0', display: 'flex', alignItems: 'baseline', gap: 10 }}>
        <h2 id="request-link-title" style={{ color: '#333333', font: '700 14px var(--font)', margin: 0 }}>Request ID required</h2>
        <span style={{ marginLeft: 'auto', color: '#616262', fontSize: 11 }}>Source: <b style={{ color: '#484848' }}>Social post</b></span>
      </div>
      <div style={{ padding: '10px 18px 18px' }}>
        {status !== 'success' && (
          <>
          <p className="ty-body" style={{ color: '#616262', fontSize: 12.5, lineHeight: 1.55, margin: 0, maxWidth: 560 }}>This Konnect social post arrived without an order reference. Enter a valid Request ID to unlock customer profile, order journey and prior cases.</p>
          <div aria-hidden="true" style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 12 }}>
            {['Customer profile', 'Order journey', 'Prior cases'].map(label => <span key={label} style={{ color: '#878888', border: '1px dashed #D8D9D9', borderRadius: 4, background: '#FAFAFA', padding: '5px 9px', fontSize: 11 }}><Icon name="lock" size={10} /> {label}</span>)}
          </div>
          <form onSubmit={submit} style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap', marginTop: 16 }}>
            <div style={{ minWidth: 260, flex: '1 1 320px' }}>
              <label htmlFor="social-request-id" className="ty-caption" style={{ display: 'block', color: '#484848', fontWeight: 600, letterSpacing: '.04em', textTransform: 'uppercase', marginBottom: 5 }}>Request ID</label>
              <input
                id="social-request-id"
                value={requestId}
                onChange={(event) => { setRequestId(event.target.value.toUpperCase()); setError(null) }}
                aria-invalid={!!error}
                aria-describedby={error ? 'social-request-id-error' : undefined}
                placeholder="Example: BLR1234567"
                disabled={status === 'saving'}
                style={{ width: '100%', height: 44, borderRadius: 4, border: `1px solid ${error ? '#C0442D' : '#C9CACA'}`, padding: '0 12px', color: '#333333', font: '600 14px var(--font)', letterSpacing: '.03em', outlineOffset: 2 }}
              />
              <div id="social-request-id-error" role="alert" style={{ minHeight: 18, color: '#C0442D', fontSize: 12, fontWeight: 600, marginTop: 6 }}>{error ?? <span style={{ color: '#7A7C7C', fontWeight: 400 }}>Use the city-prefixed request ID.</span>}</div>
            </div>
            <button type="submit" disabled={status === 'saving'} style={{ height: 44, padding: '0 22px', border: 0, borderRadius: 4, background: status === 'saving' ? '#F6AE53' : '#F7941D', color: '#fff', font: '700 13px var(--font)', cursor: status === 'saving' ? 'default' : 'pointer' }}>
              {status === 'saving' ? 'Linking...' : 'Link request'}
            </button>
          </form>
          </>
        )}
        {status === 'success' && <>
          <div role="status" style={{ border: '1px solid #B2E8D7', background: '#E5F7F1', borderRadius: 4, padding: '12px 14px', marginTop: 16, display: 'flex', gap: 10, alignItems: 'flex-start' }}>
            <span style={{ width: 20, height: 20, borderRadius: '50%', background: '#17A578', color: '#fff', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', fontWeight: 700 }}>✓</span>
            <div><div style={{ fontSize: 13, fontWeight: 600, color: '#333333' }}>Request linked: <span style={{ color: '#0F7A58' }}>{requestId}</span></div><div style={{ fontSize: 12, color: '#484848', marginTop: 2 }}>Customer profile, order journey and prior cases are now available on this case.</div></div>
          </div>
          <p className="ty-caption" style={{ margin: '10px 0 0', borderTop: '1px solid #ECECEC', paddingTop: 10, color: '#7A7C7C' }}><b style={{ border: '1px solid #D8D9D9', borderRadius: 3, padding: '1px 5px', color: '#616262', fontSize: 10 }}>AUDIT</b> Social post linked to {requestId} by associate via manual entry. This record cannot be edited.</p>
        </>}
      </div>
    </section>
  )
}

function PencilBtn({ onClick }: { onClick: () => void }) {
  return (
    <button onClick={onClick} className="btn btn--ghost btn--sm" style={{ padding: 0, width: 26, justifyContent: 'center' }} aria-label="Edit">
      <Icon name="edit-3" size={13} />
    </button>
  )
}

/* ── Journey Stepper ── */

function JourneyStepper({ activeId = 'new' }: { activeId?: string }) {
  const idx = JOURNEY.findIndex(s => s.id === activeId)
  return (
    <div className="journey">
      {JOURNEY.map((step, i) => {
        const state = i < idx ? 'is-done' : i === idx ? 'is-active' : 'is-pending'
        return (
          <div key={step.id} className={`journey__step ${state}`}>
            <div className="journey__dot">
              {i < idx ? <Icon name="check" size={12} stroke={2.5} /> : i + 1}
            </div>
            <div className="journey__label">
              <div className="ttl">{step.label}</div>
              <div className="sub">{step.sub}</div>
            </div>
          </div>
        )
      })}
    </div>
  )
}

/* ── Mini case strip (S3/S4/S5 demo screens only) ──
 *
 * Used exclusively by S3Paste / S4Investigation / S5Resolve / S6Promise —
 * demo walkthrough screens that are NOT in the pilot. Hard-coded reference
 * case is acceptable inside this demo-only component; S2 pilot path does not
 * render this strip.
 */
const DEMO_CASE_REF = {
  id: 'VOC-26-04532',
  category: 'Behavioural',
  customer: '[ANANYA K]',
  city: 'Bengaluru',
}

function MiniCaseStrip({ extra }: { extra?: string }) {
  return (
    <div style={{ padding: '12px 24px', background: '#fff', borderBottom: '1px solid var(--brand-border)', display: 'flex', gap: 12, alignItems: 'center' }}>
      <span style={{ width: 8, height: 8, borderRadius: 999, background: 'var(--sla-amber)' }} />
      <span className="ty-mono" style={{ font: '600 13px var(--font-mono)' }}>{DEMO_CASE_REF.id}</span>
      <span className="chip chip--orange">{DEMO_CASE_REF.category}</span>
      <span className="ty-caption">{DEMO_CASE_REF.customer} · {DEMO_CASE_REF.city}{extra ? ` · ${extra}` : ''}</span>
      <div className="spacer" />
    </div>
  )
}

/* ── §7 Failure Signals — what could have gone wrong on this order ──
 *
 * Pure derivation in backend (_derive_failure_signals in routes_full.py).
 * Rendered as compact chips below the 9-step stepper. Stepper = routine
 * timeline. Signals = anomalies (only fires when threshold breached).
 *
 * Language is blame-clear per Mohan 2026-05-18:
 *   "we broke promise" = company-side fault (severity=warn red)
 *   info = customer-driven or external (severity=info blue)
 *
 * v1 covers what's derivable from /full payload alone (no SF pull):
 *   F1 reschedule · F3/F4 late arrival · F5 specialist reassign · F8 long collection
 *   F10 NPS pain flags · F12 report TAT breach · F13 report re-sent
 *   F14 incomplete order · F-T2 transit SLA · F-T3 lab TAT SLA
 *
 * F-OUT outsourced partner · F-CXL cancelled-by-us · F-RJK sample reject ·
 * F-TADD tests added late — all PENDING the OMS LOGS pull (mig 113).
 */
type FailureSignal = NonNullable<CasePanel['failure_signals']>[number]

function FailureSignals({ signals }: { signals: FailureSignal[] }) {
  if (!signals || signals.length === 0) return null
  const order = (s: FailureSignal) => s.severity === 'break' ? 0 : s.severity === 'warn' ? 1 : 2
  const sorted = [...signals].sort((a, b) => order(a) - order(b))
  const breakCount = sorted.filter(s => s.severity === 'break').length
  return (
    <div
      role="region"
      aria-label="Failure signals — what may have gone wrong"
      style={{
        marginTop: 16,
        padding: 14,
        background: '#FFF7ED',
        border: '1px solid #FED7AA',
        borderRadius: 8,
        display: 'flex',
        flexDirection: 'column',
        gap: 8,
      }}
    >
      <div style={{ font: '600 12px/1 var(--font)', color: '#9A3412', textTransform: 'uppercase', letterSpacing: 0.6 }}>
        ⚠ Where we may have failed the customer · {sorted.length} signal{sorted.length === 1 ? '' : 's'}
      </div>
      {breakCount > 0 && (
        <div style={{ font: '700 11px/1 var(--font)', color: '#B42318', textTransform: 'uppercase', letterSpacing: 0.5 }}>
          Golden-flow breaks · {breakCount}
        </div>
      )}
      <ul style={{ listStyle: 'none', padding: 0, margin: 0, display: 'flex', flexDirection: 'column', gap: 6 }}>
        {sorted.map((s, i) => {
          const isBreak = s.severity === 'break'
          const dotColor = isBreak || s.severity === 'warn' ? '#DC2626' : '#3B82F6'
          return (
            <li key={`${s.code}-${i}`} style={{ display: 'flex', alignItems: 'flex-start', gap: 10, padding: isBreak ? '8px 10px' : 0, borderRadius: isBreak ? 6 : 0, background: isBreak ? '#D64545' : 'transparent', color: isBreak ? '#fff' : 'inherit' }}>
              <span
                aria-hidden="true"
                style={{ width: 8, height: 8, borderRadius: 999, background: dotColor, marginTop: 5, flexShrink: 0 }}
              />
              <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
                <div style={{ font: isBreak ? '700 13px/1.35 var(--font)' : '500 13px/1.35 var(--font)' }}>
                  {isBreak && <strong>{s.code}</strong>}{isBreak ? ' · ' : ''}{s.label}
                </div>
                {s.detail && (
                  <div className="ty-caption" style={{ color: isBreak ? '#fff' : 'var(--brand-text-soft)', lineHeight: 1.4, opacity: isBreak ? 0.92 : 1 }}>
                    {s.detail}
                  </div>
                )}
              </div>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

/* ── §7 Scheduled-vs-Actual journey strip ──
 *
 * Mohan 2026-05-18: drop the time-bar — was eating space without adding
 * information the delta-chip doesn't already convey. 2-column compact grid:
 * each cell = milestone label · severity dot · sched · actual · delta-chip.
 * Reschedules + payment-delay live in §7 FailureSignals as text, not here.
 * Payment + booked milestones included as canonical events.
 */
type JourneySLARow = NonNullable<CasePanel['journey_sla_strip']>[number]

/**
 * §7 Customer-call log — UCIDs from voc.case_signals enriched via cdr.* join.
 *
 * Mohan 2026-05-18: every UCID is a moment when an agent reached out. Each row
 * gives the investigator a pivot into "what was said". Transcript+summary
 * available when the cdr CSV ingest covers the UCID; otherwise show the
 * caller + init time only (transcript gap tracked in T#15).
 */
type CallEntry = NonNullable<NonNullable<CasePanel['case_signals']>['ucids']>[number]

// @ts-expect-error - kept as reference for §7 inline version; live render is §8b CallAttemptsPanel
// eslint-disable-next-line @typescript-eslint/no-unused-vars
function _CaseCallLog({ ucids }: { ucids: CallEntry[] }) {
  if (!ucids || ucids.length === 0) return null
  const fmtDur = (s?: number | null): string => {
    if (s == null || s <= 0) return ''
    if (s < 60) return `${s}s`
    const m = Math.floor(s / 60), r = s % 60
    return r === 0 ? `${m}m` : `${m}m${r}s`
  }
  const maskedCaller = (n?: string): string => {
    if (!n) return '—'
    if (n.length < 6) return n
    return `${n.slice(0, 2)}*****${n.slice(-3)}`
  }
  const statusColour = (s?: string | null): string =>
    s === 'Answered' ? '#16A34A' : s === 'Unanswered' ? '#D97706' : '#9CA3AF'

  const answered = ucids.filter(u => u.call_status === 'Answered').length

  return (
    <div
      role="region"
      aria-label="Customer call log"
      style={{ marginTop: 16, padding: 14, background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 8 }}
    >
      <div style={{ font: '600 12px/1 var(--font)', color: 'var(--brand-text-soft)', textTransform: 'uppercase', letterSpacing: 0.6, marginBottom: 12 }}>
        📞 Calls · {ucids.length} attempt{ucids.length === 1 ? '' : 's'} · {answered} answered
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        {ucids.map((c, i) => {
          const inCdr = c.agent_name != null
          const dur = fmtDur(c.talk_time_s ?? c.call_duration_s)
          return (
            <div
              key={c.ucid + i}
              style={{
                display: 'grid',
                gridTemplateColumns: '8px 130px 110px 1fr auto',
                alignItems: 'center',
                columnGap: 10,
                padding: '6px 0',
                borderBottom: '1px dashed var(--brand-border-soft)',
              }}
            >
              <div style={{ width: 8, height: 8, borderRadius: 999, background: statusColour(c.call_status) }} />
              <div style={{ font: '500 12px/1.3 var(--font)', color: 'var(--brand-text)' }}>{fmtIST(c.at)}</div>
              <div style={{ font: '400 12px/1.3 var(--font)', color: 'var(--brand-text-soft)' }}>{maskedCaller(c.caller)}</div>
              <div style={{ font: '400 12px/1.3 var(--font)', color: 'var(--brand-text-soft)' }}>
                {inCdr ? (
                  <>
                    <strong style={{ color: 'var(--brand-text)' }}>{c.agent_name}</strong>
                    {c.call_status ? <> · {c.call_status}</> : null}
                    {dur ? <> · {dur}</> : null}
                    {c.customer_sentiment ? <> · {c.customer_sentiment}</> : null}
                  </>
                ) : (
                  <span style={{ color: 'var(--brand-text-disabled)' }}>cdr not ingested · ucid={c.ucid.slice(-6)}</span>
                )}
              </div>
              <div style={{ display: 'flex', gap: 6 }}>
                {c.recording_url ? (
                  <a href={c.recording_url} target="_blank" rel="noreferrer" className="btn btn--ghost btn--sm">
                    ▶ listen
                  </a>
                ) : null}
                {c.has_transcript ? (
                  <span title="Transcript available" style={{ font: '500 10px/1 var(--font)', color: '#16A34A' }}>📝 transcript</span>
                ) : null}
                {c.has_summary ? (
                  <span title="LLM summary available" style={{ font: '500 10px/1 var(--font)', color: '#16A34A' }}>🧠 summary</span>
                ) : null}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}


function JourneyScheduledVsActual({ rows }: { rows: JourneySLARow[] }) {
  if (!rows || rows.length === 0) return null

  const sevColour: Record<string, string> = {
    green: '#16A34A',
    amber: '#D97706',
    red: '#DC2626',
    pending: '#9CA3AF',
  }

  function fmtDelta(min: number | null | undefined): string {
    if (min == null) return ''
    const sign = min > 0 ? '+' : (min < 0 ? '−' : '')
    const abs = Math.abs(min)
    if (abs < 60) return `${sign}${abs}m`
    const h = Math.floor(abs / 60), m = abs % 60
    return m === 0 ? `${sign}${h}h` : `${sign}${h}h${m}m`
  }
  function severityLabel(sev: string, delta: number | null | undefined): string {
    if (sev === 'pending') return 'pending'
    if (delta == null) return ''
    if (delta > 15 || delta > 60) return 'late'
    if (delta < -15 || delta < -30) return 'early'
    return 'on time'
  }

  const completedCount = rows.filter(r => r.severity !== 'pending' && r.actual_at).length

  return (
    <div
      role="region"
      aria-label="Scheduled vs actual journey timeline"
      style={{ marginTop: 16, padding: 14, background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 8 }}
    >
      <div style={{ font: '600 12px/1 var(--font)', color: 'var(--brand-text-soft)', textTransform: 'uppercase', letterSpacing: 0.6, marginBottom: 12 }}>
        📏 Scheduled ↔ actual · {completedCount} of {rows.length} milestones complete
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '10px 36px' }}>
        {rows.map((r) => {
          const sevColor = sevColour[r.severity] ?? '#9CA3AF'
          const isPending = r.severity === 'pending'
          const hasActual = !!r.actual_at
          const hasSched = !!r.scheduled_at
          const sevLabel = severityLabel(r.severity, r.delta_minutes)
          const delta = fmtDelta(r.delta_minutes)
          return (
            <div
              key={r.milestone}
              style={{
                display: 'grid',
                gridTemplateColumns: '12px 1fr auto',
                alignItems: 'baseline',
                columnGap: 10,
                rowGap: 2,
                padding: '8px 0',
                borderBottom: '1px dashed var(--brand-border-soft)',
              }}
            >
              {/* severity dot */}
              <div style={{ gridRow: '1 / span 3', alignSelf: 'center' }}>
                <div style={{ width: 8, height: 8, borderRadius: 999, background: sevColor }} />
              </div>

              {/* label */}
              <div style={{ font: '600 12px/1.3 var(--font)', color: isPending ? 'var(--brand-text-disabled)' : 'var(--brand-text)' }}>
                {r.label}
              </div>

              {/* delta chip */}
              <div style={{ textAlign: 'right' }}>
                {isPending && !hasActual ? (
                  <span style={{
                    display: 'inline-block', padding: '1px 7px', borderRadius: 999,
                    background: '#F1F5F9', color: 'var(--brand-text-disabled)',
                    font: '500 10px/1.4 var(--font)', textTransform: 'uppercase', letterSpacing: 0.3,
                  }}>pending</span>
                ) : delta ? (
                  <span style={{
                    display: 'inline-flex', alignItems: 'baseline', gap: 5,
                    padding: '1px 7px', borderRadius: 999,
                    background: r.severity === 'green' ? '#E8F6EE' : r.severity === 'amber' ? '#FFF3E0' : r.severity === 'red' ? '#FCE7E5' : '#F1F5F9',
                    color: sevColor, font: '700 11px/1.4 var(--font-mono)',
                  }}>
                    {delta}<span style={{ font: '500 10px/1.4 var(--font)', textTransform: 'uppercase', letterSpacing: 0.3 }}>{sevLabel && ` · ${sevLabel}`}</span>
                  </span>
                ) : null}
              </div>

              {/* sched + actual stacked under label */}
              <div style={{ gridColumn: '2 / span 2', font: '500 11px/1.5 var(--font-mono)', color: 'var(--brand-text-soft)' }}>
                {hasSched && (
                  <div>
                    <span style={{ color: 'var(--brand-text-disabled)', font: '500 10px/1.5 var(--font)', textTransform: 'uppercase', letterSpacing: 0.4, marginRight: 6 }}>SCHED</span>
                    {fmtIST(r.scheduled_at)}
                  </div>
                )}
                {hasActual && (
                  <div>
                    <span style={{ color: 'var(--brand-text-disabled)', font: '500 10px/1.5 var(--font)', textTransform: 'uppercase', letterSpacing: 0.4, marginRight: 6 }}>ACTUAL</span>
                    <span style={{ color: hasSched ? sevColor : 'var(--brand-text)' }}>{fmtIST(r.actual_at)}</span>
                  </div>
                )}
                {!hasSched && !hasActual && (
                  <div className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>—</div>
                )}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

/* ── §13 Investigation — investigation_notes + live transcript + LLM summary.
 *
 * Mohan 2026-05-18: "i cant see s3 s4 ideally they should get collapsed to
 * one sheet · with all details there is no route to s3 s4 · this needs better
 * formatting · especially transcript · it should not be collapsed · and the
 * play button should be highlighted". Inlines previously-separate S3 + S4.
 */

// Render **bold** + paragraphs from plain text. Lightweight — no markdown lib.
function MarkdownText({ text }: { text: string }) {
  if (!text) return null
  const paras = text.split(/\n{2,}/g)
  return (
    <>
      {paras.map((p, i) => (
        <p key={i} style={{ margin: i === 0 ? 0 : '10px 0 0 0', font: '500 13px/1.55 var(--font)', color: 'var(--brand-text)' }}>
          {p.split(/(\*\*[^*]+?\*\*)/g).map((seg, j) => {
            if (seg.startsWith('**') && seg.endsWith('**')) {
              return <strong key={j} style={{ color: 'var(--brand-text)' }}>{seg.slice(2, -2)}</strong>
            }
            return <span key={j}>{seg}</span>
          })}
        </p>
      ))}
    </>
  )
}

function InvestigationPanel({
  notes,
  ucids,
  loading,
}: {
  notes: string | null
  ucids: NonNullable<NonNullable<CasePanel['case_signals']>['ucids']>
  loading?: boolean
}) {
  if (loading) return <SkeletonRows count={3} height={48} />

  // Sort calls chronologically (oldest → newest) so the case story reads
  // top-to-bottom in time order — Mohan 2026-05-18: "the transcription seems
  // to be in reverse chronological".
  const withContent = (ucids ?? [])
    .filter(u => u.raw_text_redacted || u.summary_text)
    .slice()
    .sort((a, b) => {
      const ta = a.at ? new Date(a.at).getTime() : 0
      const tb = b.at ? new Date(b.at).getTime() : 0
      return ta - tb
    })
  const hasNotes = !!notes && notes.trim().length > 0

  if (!hasNotes && withContent.length === 0) {
    return (
      <EmptyState
        icon="search"
        title="Nothing investigated yet"
        hint="Once a call is transcribed (paste S3 URL in the call attempts panel) the transcript + LLM summary surface here. Legacy cases also show their sheet detail."
        size="compact"
      />
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {hasNotes && (
        <div style={{ background: '#FFF8EE', border: '1px solid #F2D9A6', borderRadius: 8, padding: 14 }}>
          <div style={{ font: '600 11px/1 var(--font)', color: 'var(--brand-text-soft)', textTransform: 'uppercase', letterSpacing: 0.6, marginBottom: 10 }}>
            🗒️ Investigation notes
          </div>
          <MarkdownText text={notes ?? ''} />
        </div>
      )}

      {withContent.map((u, i) => (
        <div key={u.ucid + i} style={{ background: 'var(--brand-bg-softer)', border: '1px solid var(--brand-border-soft)', borderRadius: 8, padding: 14 }}>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, marginBottom: 10 }}>
            <span style={{ font: '600 11px/1 var(--font)', color: 'var(--brand-text-soft)', textTransform: 'uppercase', letterSpacing: 0.6 }}>
              📞 Call · {u.agent_name ?? 'unknown agent'}
            </span>
            {(u.talk_time_s ?? 0) > 0 && (
              <span className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>
                · {u.talk_time_s}s · {u.call_status}
              </span>
            )}
            {u.customer_sentiment && (
              <span className={`chip ${u.customer_sentiment === 'positive' ? 'chip--green' : u.customer_sentiment === 'negative' ? 'chip--red' : 'chip--outline'}`} style={{ marginLeft: 'auto' }}>
                {u.customer_sentiment}
              </span>
            )}
            {u.call_outcome && (
              <span className="chip chip--outline">{u.call_outcome}</span>
            )}
          </div>
          {u.summary_text && (
            <div style={{ marginBottom: 14 }}>
              <div style={{ font: '600 10px/1 var(--font)', color: 'var(--brand-text-muted)', textTransform: 'uppercase', letterSpacing: 0.6, marginBottom: 6 }}>LLM summary</div>
              <MarkdownText text={u.summary_text} />
              {Array.isArray(u.key_issues) && u.key_issues.length > 0 && (
                <div style={{ marginTop: 8, display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  {u.key_issues.map((k, j) => (
                    <span key={j} className="chip chip--amber" style={{ height: 22 }}>{k}</span>
                  ))}
                </div>
              )}
            </div>
          )}
          {!u.summary_text && u.raw_text_redacted && (
            // Transcript exists but the LLM summary hasn't landed yet (async
            // chain) — say so instead of showing nothing (wait-UX Pass 1).
            <div style={{ marginBottom: 14 }}>
              <span className="chip chip--outline" style={{ height: 22 }}>
                <span className="wait-dots" aria-hidden="true"><i /><i /><i /></span> Summary pending…
              </span>
            </div>
          )}
          {u.raw_text_redacted && (
            <div className="ty-caption" style={{ marginBottom: 14 }}>
              Transcript available → <a
                href="#call-attempts"
                onClick={(event) => {
                  event.preventDefault()
                  document.getElementById('call-attempts')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
                }}
              >view in Call attempts</a>
            </div>
          )}
          {u.recording_url && (
            <div style={{ marginTop: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
              <div style={{ font: '600 10px/1 var(--font)', color: 'var(--brand-text-muted)', textTransform: 'uppercase', letterSpacing: 0.6 }}>
                ▶ Recording
              </div>
              <audio
                controls
                preload="none"
                src={u.recording_url}
                style={{
                  width: '100%',
                  height: 38,
                  filter: 'drop-shadow(0 2px 6px rgba(247,148,29,.20))',
                  borderRadius: 999,
                }}
              />
              <a
                href={u.recording_url}
                target="_blank"
                rel="noreferrer"
                className="ty-caption"
                style={{ color: 'var(--brand-text-muted)', textDecoration: 'underline dotted', font: '500 11px/1 var(--font)' }}
              >
                open mp3 in new tab ↗
              </a>
            </div>
          )}
        </div>
      ))}
    </div>
  )
}

/* ════════════════════════════════════════
   S2 — Case page
════════════════════════════════════════ */

function SectionHead({ num: _num, title, hint, action }: { num?: string; title: string; hint?: string; action?: React.ReactNode }) {
  // 2026-05-19 — §N prefix dropped per Mohan. Section numbering was a
  // design-doc internal reference (§5/§7/§8/§8b/§9/§11/§13) that leaked
  // into the live UI. Title alone is the user-facing label. `num` prop
  // kept optional for now so existing call sites don't churn — the value
  // is intentionally unused. Future cleanup: drop prop + call-site arg.
  void _num
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '0 0 10px', borderBottom: '1px solid var(--brand-border-soft)', marginBottom: 14 }}>
      <h3 className="ty-h2" style={{ margin: 0 }}>{title}</h3>
      {hint && <span className="ty-caption">{hint}</span>}
      <div className="spacer" />
      {action}
    </div>
  )
}

function Section({ id, accent, children }: { id?: string; accent?: boolean; children: React.ReactNode }) {
  return (
    <section id={id} className="card" style={{ padding: 20, marginBottom: 16, borderLeft: accent ? '3px solid var(--brand-orange)' : '1px solid var(--brand-border)' }}>
      {children}
    </section>
  )
}

function BlufPanel({ panel, profile, loading, error, onRetry }: {
  panel?: CasePanel
  profile?: import('../api/types').SpecialistProfileResponse | null
  loading?: boolean
  error?: string | null
  onRetry?: () => void
}) {
  // Loading skeleton — show NPS placeholder + summary skeleton
  if (loading && !panel) {
    return (
      <div style={{ display: 'grid', gridTemplateColumns: 'auto 1fr', gap: 24, alignItems: 'start' }}>
        <Skeleton width={140} height={130} radius={12} />
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <Skeleton height={20} width="40%" />
          <SkeletonRows count={2} height={20} />
        </div>
      </div>
    )
  }

  if (error && !panel) {
    return <ErrorBanner message="Could not load the customer signal" detail={error} onRetry={onRetry} />
  }

  if (!panel) {
    return (
      <EmptyState
        icon="message-square"
        title="No customer signal yet"
        hint="When the case spine resolves, the NPS score and verbatim quote will appear here."
        size="compact"
      />
    )
  }

  // Mohan 2026-05-17: §5 must surface the FULL signal — NPS rating, verbatim
  // comment, VPP flags (painful · grooming · multi-prick), and FieldSpecialist context
  // (name + emp_id + specialist_id + hub). Source of truth = the recent_nps row
  // that matches the case's request_id. The case row itself doesn't carry
  // nps_score / flags directly for nps_flagged cases — they live one hop
  // away in specialist_360.recent_nps.
  const e360 = panel.specialist_360 ?? null
  const identity = e360?.identity ?? null
  const triggeringNps =
    e360?.recent_nps?.find(n => n.request_id === panel.case.request_id) ?? null

  // NPS — prefer the matching recent_nps row; fall back to case.nps_score
  // (B12 — social / sleuth cases lacking the feedback join).
  const rawNps = triggeringNps?.nps ?? panel.case.nps_score
  const hasNps = rawNps != null
  const nps = rawNps ?? 0

  // Verbatim = actual customer message from the NPS feedback row. NEVER fall
  // back to case.summary — that's the LLM-generated meta-analysis, not the
  // customer's words. Showing it as "Customer message" is a lie (Mohan
  // 2026-05-18 caught the synthesis_text rendering as a fake quote on VOC-39011).
  // When the customer left the comment blank, show the empty-state else-branch.
  const verbatim = triggeringNps?.comment
  const hasVerbatim = !!verbatim && verbatim !== 'Nil'

  // VPP flags — explicit booleans from the feedback row.
  const flags = {
    painful:  !!triggeringNps?.is_painful,
    multiPrick: !!triggeringNps?.is_multi_prick,
    groomingFail: !!triggeringNps?.is_grooming_fail,
  }
  const anyFlag = flags.painful || flags.multiPrick || flags.groomingFail

  // Hub — prefer the feedback row's hub (point-in-time), fall back to
  // case.city + the FieldSpecialist's current hub from /full.
  const hubLabel = triggeringNps?.hub_name ?? '—'

  const bgGrad = hasNps && nps <= 3
    ? 'linear-gradient(180deg, #FDECEA 0%, #FACBC4 100%)'
    : hasNps
      ? 'linear-gradient(180deg, #E5F7F1 0%, #C5ECDF 100%)'
      : 'linear-gradient(180deg, #F2F3F5 0%, #E5E7EB 100%)'
  const border = hasNps && nps <= 3 ? '#F5B4AC' : hasNps ? 'var(--brand-green-15)' : 'var(--brand-border)'
  const color = hasNps && nps <= 3 ? 'var(--sla-red)' : hasNps ? 'var(--brand-green-deep)' : 'var(--brand-text-soft)'
  const label = !hasNps ? null : nps <= 3 ? 'detractor' : nps <= 4 ? 'passive' : 'promoter'

  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'auto 1fr', gap: 24, alignItems: 'start' }}>
      <div style={{ padding: '16px 22px', borderRadius: 12, background: bgGrad, border: `1px solid ${border}`, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 4, minWidth: 140 }}>
        <div className="ty-micro" style={{ color }}>NPS</div>
        <div style={{ font: '700 56px/1 var(--font)', color, letterSpacing: '-0.04em' }}>{hasNps ? nps : '—'}</div>
        <div className="ty-caption" style={{ color }}>{hasNps ? `/ 5 · ${label}` : 'not scored'}</div>
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        {/* Customer message (verbatim) */}
        <div>
          <div className="field-label">Customer message</div>
          {hasVerbatim ? (
            <blockquote style={{ margin: 0, padding: '12px 16px', borderLeft: '2px solid var(--brand-border)', background: 'var(--brand-bg-softer)', font: 'italic 400 14px/1.6 var(--font)', color: 'var(--brand-text-muted)', borderRadius: '0 8px 8px 0' }}>
              "{verbatim}"
            </blockquote>
          ) : (
            <div style={{ padding: '12px 16px', borderLeft: '2px solid var(--brand-border)', background: 'var(--brand-bg-softer)', font: '400 13px/1.5 var(--font)', color: 'var(--brand-text-disabled)', borderRadius: '0 8px 8px 0', fontStyle: 'italic' }}>
              No verbatim message — customer left the comment blank.
            </div>
          )}
        </div>

        {/* VPP flags */}
        <div>
          <div className="field-label">VPP signals</div>
          <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
            {anyFlag ? (
              <>
                {flags.painful      && <span className="chip chip--red"    style={{ height: 22, fontSize: 11 }}><Icon name="alert-triangle" size={11} /> Painful prick</span>}
                {flags.multiPrick   && <span className="chip chip--red"    style={{ height: 22, fontSize: 11 }}><Icon name="alert-triangle" size={11} /> Multiple pricks</span>}
                {flags.groomingFail && <span className="chip chip--amber"  style={{ height: 22, fontSize: 11 }}><Icon name="alert-triangle" size={11} /> Grooming fail</span>}
              </>
            ) : (
              <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)', fontStyle: 'italic' }}>No painful · grooming · multi-prick flags on this feedback.</span>
            )}
          </div>
        </div>

        {/* Raw survey — actual values as the customer answered (no derivation).
            Mohan 2026-05-29: "show the raw survey as is with all the fields with
            actual value of pain, mpp etc." */}
        {(() => {
          const raw: Array<[string, unknown]> = [
            ['Pain (needle prick)', triggeringNps?.needle_prick_experience],
            ['Prick count (MPP)', triggeringNps?.prick_count],
            ['Single needle prick', triggeringNps?.single_needle_prick],
            ['Prick', triggeringNps?.prick],
            ['Appearance', triggeringNps?.appearance],
            ['Navigation', triggeringNps?.navigation],
            ['Experience', triggeringNps?.experience],
          ]
          const present = raw.filter(([, v]) => v !== null && v !== undefined && v !== '')
          if (!present.length) return null
          return (
            <div>
              <div className="field-label">Raw survey</div>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))', gap: 8 }}>
                {present.map(([k, v]) => (
                  <div key={k} style={{ padding: '6px 10px', background: 'var(--brand-bg-softer)', borderRadius: 8, border: '1px solid var(--brand-border-soft)' }}>
                    <div className="ty-micro" style={{ color: 'var(--brand-text-soft)' }}>{k}</div>
                    <div style={{ font: '600 13px/1.4 var(--font)', color: 'var(--brand-text)' }}>{String(v)}</div>
                  </div>
                ))}
              </div>
            </div>
          )
        })()}

        {/* FieldSpecialist card — ported from E2 ChipStrip (4 chips) + identity line + link */}
        {identity ? (
          <div style={{
            border: '1px solid var(--brand-border-soft)',
            borderRadius: 10,
            overflow: 'hidden',
            background: '#fff',
          }}>
            <div style={{
              padding: '10px 14px',
              borderBottom: '1px solid var(--brand-border-soft)',
              display: 'flex',
              alignItems: 'center',
              gap: 10,
              flexWrap: 'wrap',
              background: 'var(--brand-bg-softer)',
            }}>
              <Icon name="activity" size={14} style={{ color: 'var(--brand-text-muted)' }} />
              <strong style={{ font: '600 13px var(--font)' }}>{identity.name_canonical ?? '—'}</strong>
              {/* F-019 2026-05-19: drop bare 'emp —' and trailing hub em-dash when fields are empty. */}
              <span className="ty-mono" style={{ font: '500 11px var(--font-mono)', color: 'var(--brand-text-muted)' }}>
                {identity.emp_id ? `emp ${identity.emp_id} · ` : ''}E{identity.specialist_id}
              </span>
              {hubLabel && hubLabel !== '—' && (
                <>
                  <Icon name="map-pin" size={11} style={{ color: 'var(--brand-text-soft)' }} />
                  <span className="ty-caption" style={{ fontSize: 12 }}>{hubLabel}</span>
                </>
              )}
              <div className="spacer" />
              <a
                href={`#e2:${identity.specialist_id}`}
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 5,
                  font: '600 12px var(--font)',
                  padding: '6px 12px',
                  textDecoration: 'none',
                  color: '#fff',
                  background: 'var(--brand-orange)',
                  border: '1px solid var(--brand-orange)',
                  borderRadius: 6,
                  whiteSpace: 'normal',
                  textAlign: 'center',
                }}
                aria-label={`Open FieldSpecialist 360 profile for ${identity.name_canonical}`}
              >
                Open FieldSpecialist 360 <Icon name="external-link" size={12} aria-hidden="true" />
              </a>
            </div>
            {profile ? (
              <SpecialistMiniChips profile={profile} />
            ) : (
              <div style={{ padding: '12px 14px' }}>
                <SkeletonRows count={1} height={50} />
              </div>
            )}
          </div>
        ) : (
          <div>
            <div className="field-label">FieldSpecialist</div>
            <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)', fontStyle: 'italic' }}>FieldSpecialist profile unavailable.</span>
          </div>
        )}
      </div>
    </div>
  )
}

/** 4-chip mini-stats card embedded inside S2 §5 — mirrors E2's ChipStrip
 *  (AVG NPS / VPP /1k / On-time / Total draws) at 90d + lifetime. */
function SpecialistMiniChips({ profile }: { profile: import('../api/types').SpecialistProfileResponse }) {
  const s90 = profile.stats?.['90d'] ?? null
  const sLT = profile.stats?.lifetime ?? null
  const fmt = (v: number | null | undefined, digits = 2) =>
    v == null ? '—' : Number(v).toFixed(digits)
  const fmtInt = (v: number | null | undefined) =>
    v == null ? '—' : Number(v).toLocaleString('en-IN')

  const chips = [
    {
      label: 'AVG NPS',
      v90: s90?.nps?.nps_avg != null ? `${fmt(s90.nps.nps_avg, 2)} / 5` : '—',
      vLT: sLT?.nps?.nps_avg != null ? `${fmt(sLT.nps.nps_avg, 2)} / 5` : '—',
    },
    {
      label: 'VPP /1k',
      v90: fmt(s90?.vpp_per_1k_orders, 1),
      vLT: fmt(sLT?.vpp_per_1k_orders, 1),
    },
    {
      label: 'ON-TIME ARRIVAL',
      v90: s90?.journey?.ontime_pct != null ? `${fmt(s90.journey.ontime_pct, 1)}%` : '—',
      vLT: sLT?.journey?.ontime_pct != null ? `${fmt(sLT.journey.ontime_pct, 1)}%` : '—',
    },
    {
      label: 'TOTAL DRAWS',
      v90: fmtInt(s90?.journey?.draws_completed),
      vLT: fmtInt(sLT?.journey?.draws_completed),
    },
  ]
  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(120px, 1fr))' }}>
      {chips.map((c, i) => (
        <div key={c.label} style={{
          padding: '10px 14px',
          borderRight: i < chips.length - 1 ? '1px solid var(--brand-border-soft)' : 'none',
        }}>
          <div className="ty-micro" style={{ color: 'var(--brand-text-soft)', fontSize: 9.5 }}>{c.label}</div>
          <div style={{ marginTop: 6, display: 'flex', alignItems: 'baseline', gap: 4, flexWrap: 'wrap' }}>
            <span style={{ font: '700 18px/1 var(--font)', color: c.v90 === '—' ? 'var(--brand-text-disabled)' : 'var(--brand-text)' }}>{c.v90}</span>
            <span className="ty-caption" style={{ fontSize: 9, color: 'var(--brand-text-disabled)' }}>90d</span>
          </div>
          <div style={{ marginTop: 2, display: 'flex', alignItems: 'baseline', gap: 4, flexWrap: 'wrap' }}>
            <span style={{ font: '500 12px/1 var(--font)', color: 'var(--brand-text-soft)' }}>{c.vLT}</span>
            <span className="ty-caption" style={{ fontSize: 9, color: 'var(--brand-text-disabled)' }}>lifetime</span>
          </div>
        </div>
      ))}
    </div>
  )
}

function FdPanel({ compact = false, liveThreads, loading, error, onRetry }: {
  compact?: boolean
  liveThreads?: CasePanel['freshdesk_recent']
  loading?: boolean
  error?: string | null
  onRetry?: () => void
}) {
  if (loading && !liveThreads) {
    return <SkeletonRows count={2} height={60} />
  }
  if (error && !liveThreads) {
    return <ErrorBanner message="Could not load FreshDesk history" detail={error} onRetry={onRetry} />
  }
  if (!liveThreads || liveThreads.length === 0) {
    return <EmptyState icon="inbox" title="No prior FreshDesk threads" hint="No support tickets for this customer in the last 90 days." size="compact" />
  }
  const threads = liveThreads.map(t => ({
    id: t.ticket_id,
    date: fmtIST(t.created_at),
    subject: t.subject ?? 'No subject',
    gist: '',
    status: t.status ?? 'open',
  }))
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      {threads.map(t => (
        <div key={t.id} style={{ padding: 12, borderRadius: 8, background: 'var(--brand-bg-softer)', border: '1px solid var(--brand-border-soft)', display: 'flex', flexDirection: 'column', gap: 4 }}>
          <div className="hstack" style={{ gap: 8 }}>
            <span className="ty-mono" style={{ font: '600 11px var(--font-mono)', color: 'var(--brand-text-muted)' }}>{t.id}</span>
            <span className="ty-caption">{t.date}</span>
            <span className="chip chip--green" style={{ height: 18, fontSize: 9, padding: '0 6px' }}>{t.status}</span>
            <div className="spacer" />
            <Icon name="external-link" size={12} style={{ color: 'var(--brand-text-soft)' }} />
          </div>
          <h3 className="ty-h3" style={{ fontSize: 13 }}>{t.subject}</h3>
          {!compact && <div className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>{t.gist}</div>}
        </div>
      ))}
    </div>
  )
}

interface TimelineStep {
  id: string
  label: string
  d: string
  t: string
  done: boolean
  note: string | undefined
  sla_min: number | undefined
  actual_min: number | undefined
}

function buildTimelineFromJourney(
  j: CasePanel['request_journey'],
  cs?: CasePanel['case_signals'],
): TimelineStep[] | null {
  const e = j?.events?.[0] ?? null
  if (!e && !cs) return null
  // Source map (docs/plans/case-failure-signals.md): voc.case_signals is the
  // canonical milestone source; request_journey is fallback (broken downstream
  // per Task #7). Each step prefers case_signals; legacy fields fill the gaps.
  // 6 customer-promise milestones only — internal ops sub-states
  // (FieldSpecialist assigned · FieldSpecialist en-route · In transit) dropped per Mohan
  // 2026-05-18: stepper renders the same customer-promise grain as the
  // SLA strip. Payment is not on the stepper (event, not promise — sits
  // on the strip when failed).
  const STEPS: { id: string; label: string; sla_min?: number; getCS?: () => string | null | undefined; getEv?: () => string | null | undefined; note?: string }[] = [
    { id: 'booked',       label: 'Booked',
      getCS: () => cs?.actual_booked,
      getEv: () => e?.request_created_at },
    { id: 'arrived',      label: 'Arrived', sla_min: 20,
      getCS: () => cs?.actual_arrival,
      getEv: () => e?.arrived_at },
    { id: 'collected',    label: 'Sample taken', sla_min: 5,
      getCS: () => cs?.actual_sample,
      getEv: () => e?.collection_completed_at },
    { id: 'received',     label: 'Lab received', sla_min: 90,
      getCS: () => cs?.actual_lab_received,
      getEv: () => e?.lab_received_at },
    { id: 'report_ready', label: 'Report ready', sla_min: 60,
      getCS: () => cs?.actual_first_report,
      getEv: () => e?.first_report_generated_at },
    { id: 'report_sent',  label: 'Report sent', sla_min: 5,
      getCS: () => cs?.actual_final_report,
      getEv: () => e?.first_report_delivered_at },
  ]
  const toMin = (a: string | null | undefined, b: string | null | undefined): number | undefined => {
    if (!a || !b) return undefined
    return Math.round((new Date(b).getTime() - new Date(a).getTime()) / 60000)
  }
  const isos: (string | null | undefined)[] = STEPS.map(s => (s.getCS && s.getCS()) || (s.getEv && s.getEv()) || null)
  return STEPS.map((step, i) => {
    const iso = isos[i]
    const d = fmtIST(iso)
    const t = ''
    const prevIso = i > 0 ? isos[i - 1] : null
    const actual_min = toMin(prevIso, iso)
    return { id: step.id, label: step.label, d, t, done: !!iso, note: step.note, sla_min: step.sla_min, actual_min }
  })
}

function OrderTimeline({ journey, caseSignals, loading, error, onRetry }: {
  journey?: CasePanel['request_journey']
  caseSignals?: CasePanel['case_signals']
  loading?: boolean
  error?: string | null
  onRetry?: () => void
}) {
  const [showRoutineEvents, setShowRoutineEvents] = useState(false)
  if (loading && !journey && !caseSignals) {
    return <SkeletonRows count={1} height={80} />
  }
  if (error && !journey && !caseSignals) {
    return <ErrorBanner message="Could not load order timeline" detail={error} onRetry={onRetry} />
  }
  const steps = buildTimelineFromJourney(journey, caseSignals)
  if (!steps) {
    return (
      <EmptyState
        icon="clock"
        title="No order journey for this case"
        hint="When the request_id resolves to an order, every step (booked → report sent) appears here."
        size="compact"
      />
    )
  }

  const fmtDur = (m: number | undefined): string => {
    if (m == null) return ''
    if (m < 60) return `${m}m`
    const h = Math.floor(m / 60), r = m % 60
    if (h < 24) return r === 0 ? `${h}h` : `${h}h ${r}m`
    const d = Math.floor(h / 24), rh = h - d * 24
    return rh === 0 ? `${d}d` : `${d}d ${rh}h`
  }
  const delayState = (s: TimelineStep) => {
    if (s.actual_min == null || s.sla_min == null) return 'none'
    if (s.actual_min <= s.sla_min) return 'ok'
    if (s.actual_min <= s.sla_min * 2) return 'amber'
    return 'red'
  }
  const breakEventTypes = new Set([
    'slot_rescheduled_system',
    'appointment_rescheduled',
    'slot_rescheduled_customer',
    'recollection_scheduled',
  ])
  const rawEvents = journey?.raw_events ?? []
  const breakEvents = rawEvents.filter(e => !!e.event_type && breakEventTypes.has(e.event_type))
  const routineEvents = rawEvents.filter(e => !e.event_type || !breakEventTypes.has(e.event_type))
  const visibleEvents = showRoutineEvents ? rawEvents : breakEvents
  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'flex-start', overflowX: 'auto' }}>
        {steps.map((s, i) => {
          const isFlag = !!s.note
          const showDate = i === 0 || steps[i - 1].d !== s.d
          // Mohan 2026-05-17: delay-badge attribution. The +Nm chip belongs to
          // the step whose ACTUAL exceeded its OWN sla — NOT to the connector
          // (which is ambiguous: does "+24m" sit between Arrived and Sample
          // mean Arrival was late or Transit was slow?). Rendering above the
          // step's date label resolves the ambiguity.
          const state = delayState(s)
          const hasDelay = state !== 'none' && state !== 'ok'
          const delayMin = hasDelay && s.actual_min != null && s.sla_min != null
            ? s.actual_min - s.sla_min : null
          const tintBg = state === 'red' ? '#FDECEA' : state === 'amber' ? 'var(--brand-orange-15)' : 'transparent'
          const tintFg = state === 'red' ? 'var(--sla-red)' : state === 'amber' ? 'var(--brand-orange-deep)' : 'var(--brand-text-disabled)'
          const tintBorder = state === 'red' ? 'var(--sla-red)' : state === 'amber' ? 'var(--brand-orange)' : 'var(--brand-border)'
          return (
            <div key={s.id} style={{ display: 'flex', alignItems: 'flex-start', flex: '1 1 0', minWidth: 0 }}>
              <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 4, flex: 1, minWidth: 0 }}>
                {/* Delay badge ABOVE the date label, attributed to THIS step.
                    Reserve a fixed-height row so columns align even when no
                    delay is present. */}
                <div style={{ height: 18, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                  {delayMin != null && (
                    <span
                      style={{
                        background: tintBg,
                        color: tintFg,
                        border: `1px solid ${tintBorder}`,
                        borderRadius: 4,
                        padding: '1px 6px',
                        font: '700 10px/1.3 var(--font-mono)',
                        whiteSpace: 'nowrap',
                      }}
                      title={`${s.label} took ${fmtDur(s.actual_min ?? 0)} (SLA ${fmtDur(s.sla_min ?? 0)})`}
                    >
                      +{fmtDur(delayMin)}
                    </span>
                  )}
                </div>
                <div style={{ font: showDate ? '700 10px var(--font)' : '400 10px var(--font)', color: showDate ? 'var(--brand-orange-deep)' : 'transparent', height: 14, display: 'flex', alignItems: 'center' }}>
                  {showDate ? s.d : '·'}
                </div>
                {/* Circle state — flagged (orange alert), done (SLA-colored
                    check: green on-time / amber mild-late / red SLA-breach),
                    pending (grey hollow). F-013 2026-05-19: previously all
                    done steps painted solid green even when the step also
                    rendered a red SLA-breach delta pill above it — visual
                    conflict ("completed on time" check + "late by 1d 15h"
                    pill on the same step). Check color now matches the
                    delta-pill tint so the two signals agree. */}
                <div
                  style={{
                    width: 22,
                    height: 22,
                    borderRadius: 999,
                    background: isFlag
                      ? 'var(--brand-orange)'
                      : s.done
                        ? (state === 'red'
                            ? 'var(--sla-red)'
                            : state === 'amber'
                              ? 'var(--brand-orange)'
                              : 'var(--brand-green)')
                        : '#fff',
                    color: s.done || isFlag ? '#fff' : 'var(--brand-text-disabled)',
                    display: 'grid',
                    placeItems: 'center',
                    border: `2px solid ${
                      isFlag
                        ? 'var(--brand-orange-15)'
                        : s.done
                          ? (state === 'red'
                              ? '#FDECEA'
                              : state === 'amber'
                                ? 'var(--brand-orange-15)'
                                : 'var(--brand-green-15)')
                          : 'var(--brand-border)'
                    }`,
                    boxShadow: isFlag ? '0 0 0 4px var(--brand-orange-15)' : 'none',
                  }}
                >
                  {isFlag
                    ? <Icon name="alert-triangle" size={11} stroke={2.5} />
                    : s.done
                      ? <Icon name="check" size={11} stroke={2.5} />
                      : <Icon name="clock" size={10} stroke={2} />}
                </div>
                <div className="ty-caption tnum" style={{ font: '600 10px var(--font-mono)', color: 'var(--brand-text-muted)' }}>{s.t}</div>
                <div
                  className="ty-caption"
                  title={s.label}
                  style={{
                    textAlign: 'center',
                    color: isFlag ? 'var(--brand-orange-deep)' : 'var(--brand-text-soft)',
                    font: isFlag ? '600 10px/1.25 var(--font)' : '500 10px/1.25 var(--font)',
                    padding: '0 2px',
                    width: '100%',
                    wordBreak: 'normal',
                    overflowWrap: 'break-word',
                    minHeight: 24,
                    display: 'flex',
                    alignItems: 'flex-start',
                    justifyContent: 'center',
                  }}
                >
                  {s.label}
                </div>
              </div>
              {i < steps.length - 1 && (() => {
                // Connector now ONLY tints — no chip. The chip lives on the
                // next step (attributed correctly).
                const next = steps[i + 1]
                const nextState = delayState(next)
                const tintLine = nextState === 'red' ? 'var(--sla-red)' : nextState === 'amber' ? 'var(--brand-orange)' : 'var(--brand-border)'
                return (
                  <div style={{ flex: 1, position: 'relative', alignSelf: 'stretch', minWidth: 14 }}>
                    <div style={{ position: 'absolute', left: -2, right: -2, top: 47, height: nextState === 'none' || nextState === 'ok' ? 1 : 2, background: tintLine, borderRadius: 1 }} />
                  </div>
                )
              })()}
            </div>
          )
        })}
      </div>
      {rawEvents.length > 0 && (
        <div style={{ marginTop: 14, borderTop: '1px solid var(--brand-border-soft)', paddingTop: 10 }}>
          {routineEvents.length > 0 && (
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              aria-expanded={showRoutineEvents}
              onClick={() => setShowRoutineEvents(v => !v)}
              style={{ marginBottom: visibleEvents.length > 0 ? 8 : 0 }}
            >
              <span style={{ transform: showRoutineEvents ? 'rotate(180deg)' : undefined, display: 'inline-flex' }}>
                <Icon name="chevron-down" size={12} />
              </span>
              {showRoutineEvents ? 'Hide' : 'Show'} {routineEvents.length} routine events
            </button>
          )}
          {visibleEvents.length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {visibleEvents.map((event, index) => {
                const isBreak = !!event.event_type && breakEventTypes.has(event.event_type)
                const label = (event.event_type || 'unknown_event').replaceAll('_', ' ')
                return (
                  <div
                    key={String(event.event_id ?? `${event.event_type}-${event.event_at}-${index}`)}
                    style={{ display: 'grid', gridTemplateColumns: 'minmax(150px, 1fr) auto', gap: 12, padding: '8px 10px', borderRadius: 7, background: isBreak ? '#FDECEA' : 'var(--brand-bg-softer)', border: `1px solid ${isBreak ? '#F5B7B1' : 'var(--brand-border-soft)'}` }}
                  >
                    <div>
                      <div style={{ font: `${isBreak ? 700 : 600} 12px/1.3 var(--font)`, color: isBreak ? 'var(--sla-red)' : 'var(--brand-text)' }}>{label}</div>
                      {(event.actor_name || event.source) && <div className="ty-caption">{event.actor_name || event.source}</div>}
                    </div>
                    <div className="ty-caption tnum" style={{ textAlign: 'right' }}>{fmtIST(event.event_at)}</div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      )}
      {/* LLM-synthesised step callouts (e.g. "Sample taken — likely root cause")
          ship in v1.1 from the case-summary worker. Until the API returns them,
          the timeline renders the steps alone — no fixture commentary. */}
    </div>
  )
}

// revealedTestNames: test_id → real name, populated after POST /reveal with fields=['test_names'].
// Backend masks test_name to '[TEST]' by default (2026-05-18 PII mask).
// Dates (reported_at, completed_at) and status badge are NEVER masked — always visible.
function TestsPanel({ liveTests, revealedTestNames, loading, error, onRetry }: {
  liveTests?: TestItem[] | null
  revealedTestNames?: Map<number, string>
  loading?: boolean; error?: string | null; onRetry?: () => void
}) {
  if (loading && !liveTests) {
    return (
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }} aria-busy="true" aria-label="Loading tests">
        {Array.from({ length: 4 }).map((_, i) => <Skeleton key={i} height={40} />)}
      </div>
    )
  }
  if (error && !liveTests) {
    return <ErrorBanner message="Could not load tests for this case" detail={error} onRetry={onRetry} />
  }
  if (!liveTests || liveTests.length === 0) {
    return <EmptyState icon="flask" title="No tests ordered" hint="No associated test orders in OMS for this request." size="compact" />
  }
  // 2026-05-17 B13 fix: test names are clinical/operational, NOT customer-PII
  // (per feedback_hmo_email_not_pii — "PII = customer info only"). Showing 49
  // rows of "••• ••• masked" gave the pilot operator zero signal for root-cause
  // analysis. Unmask test names for all tiers; the PII-reveal gate stays on
  // customer name + mobile (above) — those ARE PII.
  //
  // 2026-05-17 — Mohan: surface report-completion timestamps. /tests returns
  // completed_at (epoch float string) + report_tat_minutes (ISO timestamp).
  // Convert + render as "Reported <human time>" below each test name.
  // 2026-05-18: backend masks test_name to '[TEST]' by default.
  // revealedTestNames (test_id → real name) overrides when the operator reveals.
  // test_id is not guaranteed in the TestItem interface — we need to cast carefully.
  // The /tests endpoint includes test_id (per API contract). We extend TestItem inline.
  const tests = (liveTests as (TestItem & { test_id?: number | null })[]).map((t, idx) => {
    const tid = t.test_id ?? null
    const revealedName = tid != null ? (revealedTestNames?.get(tid) ?? null) : null
    const displayName = revealedName ?? (t.test_name && t.test_name !== '[TEST]' ? t.test_name : null) ?? `Test #${idx + 1}`
    return {
      displayName,
      reported: t.reported,
      reportedAt: parseTestReportedAt(t),
      isMasked: !revealedName && (!t.test_name || t.test_name === '[TEST]'),
    }
  })
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
      {tests.map((t, i) => (
        <div key={i} style={{
          padding: '10px 12px',
          borderRadius: 8,
          background: 'var(--brand-bg-softer)',
          border: '1px solid var(--brand-border-soft)',
          display: 'flex',
          flexDirection: 'column',
          gap: 2,
        }}>
          <div className="hstack" style={{ gap: 8, alignItems: 'center' }}>
            <Icon name="flask" size={14} style={{ color: 'var(--brand-text-soft)' }} />
            <span className="ty-body" style={{ fontWeight: 500, color: t.isMasked ? 'var(--brand-text-soft)' : 'var(--brand-text)', fontStyle: t.isMasked ? 'italic' : 'normal' }}>
              {t.displayName}
            </span>
            <div className="spacer" />
            {/* Status badge — NEVER masked; reported_at + ordered_at dates always visible */}
            <span className={`chip ${t.reported ? 'chip--green' : 'chip--amber'}`} style={{ height: 18, fontSize: 9, padding: '0 6px' }}>{t.reported ? 'Reported' : 'Pending'}</span>
          </div>
          {t.reportedAt && (
            <div className="ty-caption" style={{ paddingLeft: 22, fontSize: 11, color: 'var(--brand-text-soft)' }}>
              <Icon name="clock" size={10} aria-hidden="true" /> reported {fmtRelativeTime(t.reportedAt)}
              <span style={{ color: 'var(--brand-text-disabled)' }}> · {fmtIST(t.reportedAt.getTime())}</span>
            </div>
          )}
        </div>
      ))}
    </div>
  )
}

/** Pull a Date out of the heterogeneous test timestamp fields. */
function parseTestReportedAt(t: TestItem): Date | null {
  // Prefer completed_at (epoch). String like "1779009686.000000000".
  const c = t.completed_at
  if (c != null && c !== '') {
    const n = typeof c === 'string' ? parseFloat(c) : c
    if (Number.isFinite(n) && n > 0) return new Date(n * 1000)
  }
  // Fall back to report_tat_minutes which is actually an ISO string on the wire.
  const r = t.report_tat_minutes
  if (typeof r === 'string' && r) {
    const d = new Date(r)
    if (!Number.isNaN(d.getTime())) return d
  }
  return null
}

/** "2h ago", "yesterday", "3d ago". Lightweight; no library dep. */
function fmtRelativeTime(d: Date): string {
  const diffMin = Math.floor((Date.now() - d.getTime()) / 60000)
  if (diffMin < 1) return 'just now'
  if (diffMin < 60) return `${diffMin}m ago`
  const hours = Math.floor(diffMin / 60)
  if (hours < 24) return `${hours}h ago`
  const days = Math.floor(hours / 24)
  if (days === 1) return 'yesterday'
  if (days < 7) return `${days}d ago`
  const weeks = Math.floor(days / 7)
  if (weeks < 4) return `${weeks}w ago`
  const months = Math.floor(days / 30.44)
  if (months < 12) return `${months}mo ago`
  return `${Math.floor(months / 12)}y ago`
}

function CustomerRecord({ compact = false, history, customer360, loading, error, onRetry }: {
  compact?: boolean
  history?: CasePanel['customer_nps_history']
  customer360?: CasePanel['customer_360']
  loading?: boolean
  error?: string | null
  onRetry?: () => void
}) {
  // Two independent signals — both real, both useful:
  //   nps_scores  = NPS feedback history (sparse — most orders get no feedback)
  //   customer_360.recent_orders + customer.total_orders_seen = order history (always populated when customer_id is known)
  // Anshul Bawa (VOC-39011): 34 orders, 0 NPS responses. Old code rendered
  // "No prior history" — a lie. He has rich order history, just no feedback.
  const has360 = !!customer360?.customer
  const hasNpsHistory = !!history && (history.nps_scores?.length ?? 0) > 0
  const anyData = has360 || hasNpsHistory
  const dataLoading = loading && !history && !customer360

  if (dataLoading) {
    return (
      <div style={{ display: 'grid', gridTemplateColumns: compact ? '1fr' : '180px 1fr', gap: 16 }}>
        <Skeleton height={88} />
        <Skeleton height={88} />
      </div>
    )
  }
  if (error && !anyData) {
    return <ErrorBanner message="Could not load customer history" detail={error} onRetry={onRetry} />
  }
  if (!anyData) {
    return (
      <EmptyState
        icon="user"
        title="No prior history for this customer"
        hint="Customer not yet linked to any order in the dimension table."
        size="compact"
      />
    )
  }

  // Unified path (2026-05-19) — always render the same AVG NPS + history
  // layout, regardless of whether nps_scores is populated. Was previously
  // a 2-way branch that hid the AVG NPS card when no feedback was recorded
  // (user feedback: "this card is missing in s2 screen").
  const totalOrders =
    customer360?.customer?.total_orders_seen ??
    (history as { order_count?: number } | undefined)?.order_count ??
    0
  const recentOrders = customer360?.recent_orders ?? []
  const npsData = history?.nps_scores?.map(s => ({
    v: s.nps_score,
    d: fmtIST(s.received_at),
  })) ?? []
  const avgNps = history?.avg_nps != null ? history.avg_nps.toFixed(1) : '—'
  const max = Math.max(...npsData.map(x => x.v), 1)
  // Risk chip — derived from avg NPS lifetime. No NPS data → default LOW
  // (the customer hasn't complained before, so "trust" is the safer
  // starting position; explicit complaint history flips it).
  const avgNum = history?.avg_nps ?? null
  const risk = avgNum == null ? 'low' : avgNum >= 4 ? 'low' : avgNum >= 3 ? 'mid' : 'high'
  const riskChip =
    risk === 'high' ? { cls: 'chip--red',   icon: 'alert-triangle' as const, label: 'HIGH RISK' } :
    risk === 'mid'  ? { cls: 'chip--amber', icon: 'alert-circle'   as const, label: 'WATCH'     } :
                      { cls: 'chip--green', icon: 'shield-check'   as const, label: 'LOW RISK'  }
  return (
    <div style={{ display: 'grid', gridTemplateColumns: compact ? '1fr' : '180px 1fr', gap: 16 }}>
      <div>
        <div className="field-label">Avg NPS · 12mo</div>
        <div className="hstack" style={{ alignItems: 'baseline', gap: 6 }}>
          <span style={{ font: '700 28px/1 var(--font)' }}>{avgNps}</span>
          <span className="ty-caption">/ 5</span>
        </div>
        <div className="ty-caption" style={{ marginTop: 6 }}>{totalOrders} prior orders</div>
        <span className={`chip ${riskChip.cls}`} style={{ marginTop: 8 }}>
          <Icon name={riskChip.icon} size={11} /> {riskChip.label}
        </span>
      </div>
      <div>
        <div className="field-label">NPS history</div>
        {npsData.length === 0 ? (
          <div className="ty-caption" style={{ color: 'var(--brand-text-disabled)', fontStyle: 'italic', padding: '8px 0' }}>
            No NPS feedback recorded for this customer.
          </div>
        ) : (
          <>
            <div style={{ display: 'flex', alignItems: 'flex-end', gap: 4, height: 64 }}>
              {npsData.map((p, i) => (
                <div key={i} style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 4 }}>
                  <div style={{ width: '100%', height: `${(p.v / max) * 100}%`, background: p.v <= 3 ? 'var(--sla-red)' : 'var(--brand-green)', borderRadius: '3px 3px 0 0', opacity: p.v <= 3 ? 1 : 0.5 }} />
                </div>
              ))}
            </div>
            <div className="hstack" style={{ justifyContent: 'space-between', marginTop: 4 }}>
              <span className="ty-caption tnum">{npsData[0]?.d ?? '—'}</span>
              <span className="ty-caption tnum" style={{ color: (npsData[npsData.length - 1]?.v ?? 5) <= 3 ? 'var(--sla-red)' : 'var(--brand-text)', fontWeight: 600 }}>
                {npsData[npsData.length - 1]?.d ?? '—'}
              </span>
            </div>
          </>
        )}
        {recentOrders.length > 0 && (
          <div style={{ marginTop: npsData.length === 0 ? 4 : 12 }}>
            <div className="field-label" style={{ marginBottom: 4 }}>Recent orders</div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4, maxHeight: 160, overflowY: 'auto' }}>
              {recentOrders.slice(0, 6).map((o, i) => {
                const date = fmtIST(o.order_created_at)
                const cityChip = o.city_code ?? '—'
                const ageChip  = o.age_bucket ?? '—'
                return (
                  <div key={i} className="hstack" style={{ gap: 8, fontSize: 12, padding: '4px 0', borderBottom: i < Math.min(recentOrders.length, 6) - 1 ? '1px dashed var(--brand-border)' : 'none' }}>
                    <span className="tnum" style={{ color: 'var(--brand-text-muted)', minWidth: 90 }}>{date}</span>
                    <span style={{ font: '600 12px var(--font)' }}>{cityChip}{o.request_id ? `${o.request_id}` : ''}</span>
                    <span className="ty-caption">{ageChip}</span>
                    {o.order_completed_at ? <span className="chip chip--green" style={{ height: 18, fontSize: 10 }}>completed</span>
                      : <span className="chip chip--amber" style={{ height: 18, fontSize: 10 }}>in flight</span>}
                  </div>
                )
              })}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

function SentimentBadge({ sentiment }: { sentiment: string | null }) {
  if (!sentiment) return null
  const cfg: Record<string, { bg: string; color: string; label: string }> = {
    positive: { bg: '#e6f7ef', color: 'var(--brand-green)',   label: 'Positive' },
    neutral:  { bg: '#fff4e6', color: '#d97706',           label: 'Neutral'  },
    negative: { bg: '#fde8e8', color: 'var(--sla-red)',    label: 'Negative' },
  }
  const s = cfg[sentiment] ?? cfg.neutral
  return (
    <span style={{
      display: 'inline-block', padding: '1px 7px', borderRadius: 999,
      background: s.bg, color: s.color, fontSize: 10, fontWeight: 700,
      letterSpacing: '0.03em', textTransform: 'capitalize',
    }}>
      {s.label}
    </span>
  )
}

/**
 * Collapsed transcript expander — Mohan 2026-05-19 "transcript under the call,
 * collapsed". Renders a "📝 Transcript" toggle button under each call entry.
 * On click, reveals the raw_text_redacted text inline. Hidden by default; the
 * full transcript can be long, so default state keeps the §8b list scannable.
 */
function CallTranscriptExpand({ text, durationS }: { text: string | null | undefined; durationS?: number | null }) {
  const [open, setOpen] = useState(false)
  if (!text) return null
  return (
    <div style={{ borderTop: '1px solid var(--brand-border-soft)', marginTop: 4 }}>
      <button
        onClick={() => setOpen(o => !o)}
        style={{
          display: 'flex', alignItems: 'center', gap: 4, width: '100%',
          background: 'none', border: 'none', cursor: 'pointer', padding: '5px 0 2px',
          color: 'var(--brand-text-soft)', fontSize: 11, fontWeight: 600,
        }}
      >
        <Icon name={open ? 'chevron-up' : 'chevron-down'} size={11} />
        📝 Transcript{durationS ? ` (${Math.round(durationS)}s)` : ''}
      </button>
      {open && (
        <pre style={{
          margin: '4px 0 8px',
          padding: '8px 10px',
          background: 'var(--brand-bg-softer)',
          border: '1px solid var(--brand-border-soft)',
          borderRadius: 6,
          font: '400 12px/1.5 var(--font)',
          color: 'var(--brand-text)',
          whiteSpace: 'pre-wrap',
          wordBreak: 'break-word',
          maxHeight: 320,
          overflowY: 'auto',
        }}>
          {text}
        </pre>
      )}
    </div>
  )
}


function CallSummaryExpand({ a }: { a: CallAttempt }) {
  const [open, setOpen] = useState(false)
  const hasSummary = !!a.summary_text

  if (!hasSummary) return null

  return (
    <div style={{ borderTop: '1px solid var(--brand-border-soft)', marginTop: 4 }}>
      <button
        onClick={() => setOpen(o => !o)}
        style={{
          display: 'flex', alignItems: 'center', gap: 4, width: '100%',
          background: 'none', border: 'none', cursor: 'pointer', padding: '5px 0 2px',
          color: 'var(--brand-text-soft)', fontSize: 11, fontWeight: 600,
        }}
      >
        <Icon name={open ? 'chevron-up' : 'chevron-down'} size={11} />
        AI Summary
        {a.customer_sentiment && <SentimentBadge sentiment={a.customer_sentiment} />}
      </button>

      {open && (
        <div style={{ paddingBottom: 6 }}>
          {/* Summary text */}
          <p className="ty-caption" style={{
            margin: '4px 0 6px', color: 'var(--brand-text)', lineHeight: 1.5,
          }}>
            {a.summary_text}
          </p>

          {/* Key issues as chips */}
          {a.key_issues && a.key_issues.length > 0 && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
              {a.key_issues.map((issue, idx) => (
                <span key={idx} style={{
                  padding: '2px 8px', borderRadius: 999,
                  background: 'var(--brand-bg-softer)',
                  border: '1px solid var(--brand-border-soft)',
                  fontSize: 10, color: 'var(--brand-text-soft)', fontWeight: 500,
                }}>
                  {issue}
                </span>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

/* ── S3 recording attach (Stage 3 §12) ──────────────────────────────────────
   Wires the paste-URL path to the real orchestrator endpoint:
     POST /api/orch/v1/case/{queue_id}/attach-recording  { s3_url }
   → 202 fresh attach (chain runs in BackgroundTasks: fetch → STT → paraphrase)
   → 200 idempotent when recording_stage is already non-NULL (returns current
     stage — re-POSTing the same URL is the cheap status poll; the documented
     alternative, GET /v1/case/{queue_id}, is the full 14-section bootstrap
     with specialist-360 upstream calls, too heavy for 4s polling).

   The endpoint is keyed on nps.callback_queue.queue_id, which the case page
   does not have — it is resolved by matching voc_complaints.case.source_pk
   (= nps feedback_uuid for nps_flagged cases, see
   src/workers/voc_complaints_aggregator.py) against the orchestrator queue
   list filtered to the two attach-eligible statuses. */
const S3_URL_RE = /^https:\/\/s3\.ap-south-1\.amazonaws\.com\/3m-pu\.TelephonyProvider\.com\/NorthstarOps\/.*\.mp3$/

interface AttachRecordingResp { queue_id: number; recording_stage: string; poll_url: string }

type QueueResolution =
  | { phase: 'loading' }
  | { phase: 'resolved'; queueId: number }
  | { phase: 'unavailable'; reason: string }

type AttachState =
  | { phase: 'idle' }
  | { phase: 'submitting' }
  | { phase: 'active'; stage: string }
  | { phase: 'done' }
  | { phase: 'failed'; stage: string }
  | { phase: 'error'; message: string }

const ACTIVE_RECORDING_STAGES = new Set(['fetching_audio', 'transcribing', 'transcribed', 'paraphrasing'])

const RECORDING_STAGE_LABELS: Record<string, string> = {
  fetching_audio: 'Fetching audio',
  transcribing: 'Transcribing',
  transcribed: 'Transcribed',
  paraphrasing: 'Paraphrasing',
}

/* Ordered attach pipeline for StepWait — 'transcribed' (STT done, paraphrase
   queued) maps onto the paraphrasing step so the strip never blanks. */
const ATTACH_STEPS = ['fetching_audio', 'transcribing', 'paraphrasing']

/* ── On-demand fetch-calls (mig 173, locked 2026-07-23: no bulk STT) ─────────
   POST /voc-complaints/v1/voc/case/{id}/fetch-calls {days:3} → 202 {job_id},
   poll GET .../fetch-calls/{job_id} → {job:{status,stage,counts,error}}.
   The chain (scan TelephonyProvider CDR → import → STT → LLM → case-summary re-fire)
   takes ~90s for the default 3-day scan (31s/day TelephonyProvider pacing), hence
   async + poll. On done the parent refetches attempts + the full panel so
   new calls, transcripts and the refreshed case summary render. */
interface FetchCallsJobCounts {
  days_scanned?: number
  rows_matched?: number
  rows_imported?: number
  transcribed?: number
  summarized?: number
  failed?: number
  case_summary_refired?: number
}

interface FetchCallsJob {
  job_id: number
  status: 'running' | 'done' | 'failed'
  stage: string
  counts?: FetchCallsJobCounts
  error?: string | null
}

type FetchCallsState =
  | { phase: 'idle' }
  | { phase: 'submitting' }
  | { phase: 'running'; jobId: number; stage: string; counts?: FetchCallsJobCounts; startedAt: number }
  | { phase: 'done'; counts?: FetchCallsJobCounts }
  | { phase: 'failed'; message: string }
  | { phase: 'conflict'; message: string }

/* Plain-language phase text with a wait expectation — PhaseWait appends "…". */
const FETCH_STAGE_LABELS: Record<string, string> = {
  queued: 'Queued — starting up',
  resolving: 'Finding the case phone',
  scanning: 'Pulling call records from TelephonyProvider — takes 1–2 min',
  importing: 'Importing new calls',
  transcribing: 'Transcribing recordings — up to a minute per call',
  summarizing: 'Summarizing calls',
  case_summary: 'Refreshing the case summary',
}

function CallAttemptsPanel({ data, signalUcids, phoneMatchedCalls, extraUrls, setExtraUrls, vocCaseId, sourcePk, loading, error, onRetry, onFetched, autoFetchTrigger }: {
  data: CallAttemptsResp | null
  signalUcids?: NonNullable<NonNullable<CasePanel['case_signals']>['ucids']>
  phoneMatchedCalls?: NonNullable<CasePanel['cdr_calls_by_phone']>
  extraUrls: string[]
  setExtraUrls: (u: string[]) => void
  vocCaseId?: number
  sourcePk?: string | null
  loading?: boolean
  error?: string | null
  onRetry?: () => void
  onFetched?: () => void
  autoFetchTrigger?: number
}) {
  // Merge sources (UCID = dedupe key):
  //   1. /call-attempts (NPS-callback queue subset)
  //   2. voc.case_signals.ucids (full OMS.LOGS UCID list, possibly without cdr match)
  //   3. phoneMatchedCalls — ALL cdr.import_row rows for the case's customer
  //      phone, regardless of OMS log presence (Mohan 2026-05-19 §8b expansion).
  const cdrAttempts = data?.attempts ?? []
  type Attempt = (typeof cdrAttempts)[number]
  const byUcid = new Map<string, Attempt>()
  for (const a of cdrAttempts) {
    if (a.cdr_call_id) byUcid.set(String(a.cdr_call_id), a)
  }
  for (const u of (signalUcids ?? [])) {
    const key = String(u.ucid)
    if (byUcid.has(key)) continue
    byUcid.set(key, {
      import_row_id: null,
      cdr_call_id: u.ucid,
      call_started_at: u.at,
      call_status: u.call_status ?? null,
      talk_time_s: u.talk_time_s ?? null,
      agent_name: u.agent_name ?? null,
      agent_email: u.agent_email ?? null,
      recording_url: u.recording_url ?? null,
      customer_phone: u.caller ? `+91${u.caller}` : null,
      transcript_id: u.has_transcript ? 1 : null,
      summary_text: u.summary_text ?? null,
      call_outcome: u.call_outcome ?? null,
      customer_sentiment: u.customer_sentiment ?? null,
      key_issues: u.key_issues ?? null,
      raw_text_redacted: u.raw_text_redacted ?? null,
      duration_s: u.transcript_duration_s ?? null,
    })
  }
  // Phone-matched CDR rows — calls outside the OMS log loop (rebooked dial
  // attempts, mis-routed callbacks, etc). Dedup on cdr_call_id so a row
  // already present via UCID-merge isn't duplicated.
  for (const c of (phoneMatchedCalls ?? [])) {
    if (!c.cdr_call_id) continue
    const key = String(c.cdr_call_id)
    if (byUcid.has(key)) continue
    byUcid.set(key, {
      import_row_id: c.import_row_id,
      cdr_call_id: c.cdr_call_id,
      call_started_at: c.call_started_at,
      call_status: c.call_status,
      talk_time_s: c.talk_time_s,
      agent_name: c.agent_name,
      agent_email: null,
      recording_url: c.recording_url,
      customer_phone: null,
      transcript_id: c.has_transcript ? 1 : null,
      summary_text: c.summary_text,
      call_outcome: c.call_outcome,
      customer_sentiment: c.customer_sentiment,
      key_issues: null,
      raw_text_redacted: c.raw_text_redacted,
      duration_s: c.transcript_duration_s,
    })
  }
  // Natural chronological order (oldest → newest) — Mohan 2026-05-18:
  // "everything should be in natural chronological order". Matches §13.
  const attempts: Attempt[] = Array.from(byUcid.values()).sort((a, b) => {
    const ta = a.call_started_at ? new Date(a.call_started_at).getTime() : 0
    const tb = b.call_started_at ? new Date(b.call_started_at).getTime() : 0
    return ta - tb
  })
  // Default the paste field to the most-recent recording_url we already know
  // about (from cdr.* or case_signals.ucids) — saves the investigator a
  // copy-paste round-trip. They can clear or replace if needed.
  const defaultRecording = attempts.find(a => a.recording_url)?.recording_url ?? ''
  const [newUrl, setNewUrl] = useState(defaultRecording)

  const fmtDuration = (s: number | null) => {
    if (!s) return '—'
    const m = Math.floor(s / 60), sec = s % 60
    return `${m}m ${sec.toString().padStart(2,'0')}s`
  }

  const { canMutate } = useTier()

  // Resolve nps.callback_queue.queue_id for this case (needed by the
  // attach-recording endpoint). Only the two attach-eligible statuses are
  // scanned — the unfiltered queue holds all history and is capped at 500
  // rows oldest-first, so active rows would fall outside the window.
  const [queueRes, setQueueRes] = useState<QueueResolution>({ phase: 'loading' })
  useEffect(() => {
    if (!vocCaseId || !sourcePk) {
      setQueueRes({
        phase: 'unavailable',
        reason: 'Recording attach is available only on NPS-sourced cases with a callback-queue entry — this case has none.',
      })
      return
    }
    let cancelled = false
    setQueueRes({ phase: 'loading' })
    void (async () => {
      try {
        for (const status of ['ready_to_call', 'completed_call']) {
          const res = await apiFetch<{ rows: { queue_id: number; feedback_uuid: string; status: string }[] }>(
            `/api/orch/v1/pipelines/queue/nps_callback?status=${status}&limit=500`)
          const hit = (res.rows ?? []).find(r => r.feedback_uuid === sourcePk)
          if (hit) {
            if (!cancelled) setQueueRes({ phase: 'resolved', queueId: hit.queue_id })
            return
          }
        }
        if (!cancelled) {
          setQueueRes({
            phase: 'unavailable',
            reason: 'No active callback-queue entry (ready_to_call / completed_call) for this case — a recording can only be attached to an active callback.',
          })
        }
      } catch {
        if (!cancelled) {
          setQueueRes({
            phase: 'unavailable',
            reason: 'Could not verify the callback-queue entry (orchestrator unreachable) — recording attach is disabled.',
          })
        }
      }
    })()
    return () => { cancelled = true }
  }, [vocCaseId, sourcePk])

  const [attach, setAttach] = useState<AttachState>({ phase: 'idle' })
  const pollRef = useRef<number | null>(null)

  const stopPolling = () => {
    if (pollRef.current != null) { window.clearInterval(pollRef.current); pollRef.current = null }
  }
  // Unmount: drop any in-flight poll timer.
  useEffect(() => () => {
    if (pollRef.current != null) window.clearInterval(pollRef.current)
  }, [])

  const applyStage = (stage: string) => {
    if (stage === 'done') { stopPolling(); setAttach({ phase: 'done' }) }
    else if (stage.startsWith('failed_')) { stopPolling(); setAttach({ phase: 'failed', stage }) }
    else setAttach({ phase: 'active', stage })
  }

  const postAttach = (queueId: number, s3Url: string) =>
    apiPost<{ s3_url: string }, AttachRecordingResp>(
      `/api/orch/v1/case/${queueId}/attach-recording`, { s3_url: s3Url })

  const startPolling = (queueId: number, s3Url: string) => {
    const started = Date.now()
    pollRef.current = window.setInterval(() => {
      // Long calls can take minutes to fetch + transcribe; give up after 10.
      if (Date.now() - started > 10 * 60_000) {
        stopPolling()
        setAttach({ phase: 'error', message: 'Timed out waiting for the transcription chain. Reload the page and re-attach the same URL to check its status.' })
        return
      }
      postAttach(queueId, s3Url)
        .then(res => applyStage(res.recording_stage))
        .catch(() => { /* transient poll failure — keep polling until the deadline */ })
    }, 4000)
  }

  const attachUrl = async () => {
    const u = newUrl.trim()
    if (!u || queueRes.phase !== 'resolved' || attach.phase === 'submitting' || attach.phase === 'active') return
    stopPolling()
    setAttach({ phase: 'submitting' })
    try {
      const res = await postAttach(queueRes.queueId, u)
      applyStage(res.recording_stage)
      if (ACTIVE_RECORDING_STAGES.has(res.recording_stage)) startPolling(queueRes.queueId, u)
    } catch (e) {
      setAttach({
        phase: 'error',
        message: e instanceof ApiPostError ? `${e.status}: ${e.message}` : String((e as Error)?.message ?? e),
      })
    }
  }

  // ── Fetch calls & transcribe (mig 173) — on-demand CDR scan for this case ──
  const [fetchCalls, setFetchCalls] = useState<FetchCallsState>({ phase: 'idle' })
  const fetchPollRef = useRef<number | null>(null)

  const stopFetchPoll = () => {
    if (fetchPollRef.current != null) { window.clearInterval(fetchPollRef.current); fetchPollRef.current = null }
  }
  // Unmount / case switch: drop any in-flight job poll + reset.
  useEffect(() => () => stopFetchPoll(), [])
  useEffect(() => { stopFetchPoll(); setFetchCalls({ phase: 'idle' }) }, [vocCaseId])

  const pollFetchJob = (jobId: number) => {
    const started = Date.now()
    fetchPollRef.current = window.setInterval(() => {
      // 3-day scan ≈ 90s + STT/LLM per new call; give up after 15 min.
      if (Date.now() - started > 15 * 60_000) {
        stopFetchPoll()
        setFetchCalls({ phase: 'failed', message: 'Timed out waiting for the fetch-calls job. Reload the page to check its final state.' })
        return
      }
      if (!vocCaseId) return
      apiFetch<{ job: FetchCallsJob }>(`/voc-complaints/v1/voc/case/${vocCaseId}/fetch-calls/${jobId}`)
        .then(res => {
          const j = res.job
          if (j.status === 'done') {
            stopFetchPoll()
            setFetchCalls({ phase: 'done', counts: j.counts })
            onFetched?.()
          } else if (j.status === 'failed') {
            stopFetchPoll()
            setFetchCalls({ phase: 'failed', message: j.error || 'The fetch-calls job failed.' })
          } else {
            setFetchCalls({ phase: 'running', jobId, stage: j.stage, counts: j.counts, startedAt: started })
          }
        })
        .catch(() => { /* transient poll failure — keep polling until the deadline */ })
    }, 5000)
  }

  const startFetchCalls = async () => {
    if (!vocCaseId || fetchCalls.phase === 'submitting' || fetchCalls.phase === 'running') return
    stopFetchPoll()
    setFetchCalls({ phase: 'submitting' })
    try {
      const res = await apiPost<{ days: number }, { job_id: number }>(
        `/voc-complaints/v1/voc/case/${vocCaseId}/fetch-calls`, { days: 3 })
      setFetchCalls({ phase: 'running', jobId: res.job_id, stage: 'queued', startedAt: Date.now() })
      pollFetchJob(res.job_id)
    } catch (e) {
      // 409 = a job is already running for this case — not an error tone.
      if (e instanceof ApiPostError && e.status === 409) {
        setFetchCalls({ phase: 'conflict', message: 'Already fetching calls for this case — a job is running, check back in a few minutes.' })
        return
      }
      setFetchCalls({
        phase: 'failed',
        message: e instanceof ApiPostError
          ? `${e.status}: ${e.message}`
          : String((e as Error)?.message ?? e),
      })
    }
  }

  // Auto-fetch on "Skip — already called" (ReadyToCallGate bumps
  // autoFetchTrigger) — the offline call exists in TelephonyProvider CDR; go get it.
  // Ref guards the initial mount so only real bumps fire.
  const autoFetchRef = useRef(autoFetchTrigger)
  useEffect(() => {
    if (autoFetchTrigger != null && autoFetchTrigger !== autoFetchRef.current) {
      autoFetchRef.current = autoFetchTrigger
      startFetchCalls()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoFetchTrigger])

  return (
    <div>
      {/* Loading skeleton */}
      {loading && !data && (
        <div style={{ marginBottom: 16 }}><SkeletonRows count={3} height={48} /></div>
      )}

      {/* Error state */}
      {error && !data && (
        <ErrorBanner message="Could not load call attempts" detail={error} onRetry={onRetry} />
      )}

      {/* Call attempts list — matched (cdr-enriched) rows render in full;
          unmatched (cdr not ingested · status null / no agent) folded into
          one compact summary line at the bottom (Mohan 2026-05-18 — the
          stack of 9 'Unknown · —' rows was noise). */}
      {(() => {
        const matched = attempts.filter(a => a.agent_name || a.call_status)
        const unmatched = attempts.filter(a => !a.agent_name && !a.call_status)
        if (loading || error || attempts.length === 0) return null
        return (
        <div style={{ maxHeight: 480, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 16, paddingRight: 2 }}>
          {matched.map((a, i) => {
            const answered = a.call_status === 'Answered' && (a.talk_time_s ?? 0) > 0
            const dt = a.call_started_at ? new Date(a.call_started_at) : null
            return (
              <div key={a.cdr_call_id ?? i} style={{ borderRadius: 8, background: 'var(--brand-bg-softer)', border: '1px solid var(--brand-border-soft)', overflow: 'hidden' }}>
                {/* Row header */}
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 12px' }}>
                  <div style={{ width: 8, height: 8, borderRadius: 999, background: answered ? 'var(--brand-green)' : 'var(--sla-red)', flexShrink: 0 }} />
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div className="ty-caption" style={{ fontWeight: 600 }}>
                      {a.call_status ?? 'Unknown'} · {fmtDuration(a.talk_time_s)}
                      {a.agent_name && <span style={{ color: 'var(--brand-text-soft)', fontWeight: 400 }}> · {a.agent_name}</span>}
                    </div>
                    <div className="ty-caption tnum" style={{ color: 'var(--brand-text-muted)' }}>
                      {dt ? fmtIST(dt.getTime()) : '—'}
                    </div>
                  </div>
                  {a.recording_url && answered && (
                    <a
                      href={a.recording_url}
                      target="_blank"
                      rel="noreferrer"
                      style={{
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: 6,
                        height: 32,
                        padding: '0 14px',
                        background: 'var(--brand-orange)',
                        color: '#fff',
                        borderRadius: 999,
                        font: '700 12px/1 var(--font)',
                        letterSpacing: '.03em',
                        textDecoration: 'none',
                        flexShrink: 0,
                        boxShadow: '0 1px 3px rgba(247,148,29,.35)',
                      }}
                    >
                      <Icon name="play-circle" size={13} /> Listen
                    </a>
                  )}
                </div>
                {/* Collapsible AI summary — only for answered calls with a summary */}
                {answered && <div style={{ padding: '0 12px 0' }}><CallSummaryExpand a={a} /></div>}
                {/* Collapsed transcript (Mohan 2026-05-19 — under each call,
                    closed by default). Renders only when STT has populated
                    raw_text_redacted for this row's import_row_id. */}
                {answered && a.raw_text_redacted && (
                  <div style={{ padding: '0 12px 8px' }}>
                    <CallTranscriptExpand text={a.raw_text_redacted} durationS={a.duration_s} />
                  </div>
                )}
              </div>
            )
          })}
          {unmatched.length > 0 && (
            <div style={{ marginTop: 4, padding: '8px 12px', borderRadius: 8, background: 'var(--brand-bg-softer)', border: '1px dashed var(--brand-border)' }}>
              <div className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>
                <strong style={{ color: 'var(--brand-text-soft)' }}>+ {unmatched.length}</strong> outbound UCID{unmatched.length === 1 ? '' : 's'} logged in OMS · cdr not ingested for these queues yet
              </div>
            </div>
          )}
        </div>
      )})()}
      {!loading && !error && attempts.length === 0 && (
        <div style={{ marginBottom: 16 }}>
          <EmptyState
            icon="phone"
            title="No call attempts yet"
            hint="CDR data ingests after the first dial attempt. You can also paste an TelephonyProvider S3 recording URL below to attach and transcribe it."
            size="compact"
          />
        </div>
      )}

      {/* Fetch calls & transcribe — on-demand TelephonyProvider CDR scan (mig 173).
          202 + poll; on done the parent refetches so new calls/transcripts
          and the re-fired case summary render. */}
      {vocCaseId && (
        <div style={{ marginBottom: 16 }}>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <ButtonBusy
              className="btn btn--ghost btn--sm"
              style={{ color: 'var(--brand-orange-deep)', borderColor: 'var(--brand-orange)', background: '#fff' }}
              onClick={startFetchCalls}
              busy={fetchCalls.phase === 'submitting'}
              busyLabel="Starting…"
              disabled={!canMutate || fetchCalls.phase === 'submitting' || fetchCalls.phase === 'running'}
            >
              {fetchCalls.phase === 'running' ? 'Fetching…' : 'Fetch calls & transcribe'}
            </ButtonBusy>
            <span className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>
              Scans the last 3 days of TelephonyProvider CDR for this customer, imports new calls, transcribes + summarizes them.
            </span>
          </div>
          {!canMutate && (
            <div className="ty-caption" style={{ marginTop: 4, color: 'var(--brand-text-muted)' }}>
              Your role is read-only — fetching calls needs a mutating role.
            </div>
          )}
          {fetchCalls.phase === 'running' && (
            <div style={{ marginTop: 6, display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <PhaseWait
                phase={FETCH_STAGE_LABELS[fetchCalls.stage] ?? fetchCalls.stage}
                showElapsed
                since={fetchCalls.startedAt}
                size="compact"
              />
              {fetchCalls.counts?.rows_matched != null && fetchCalls.counts.rows_matched > 0 && (
                <span className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>
                  — {fetchCalls.counts.rows_matched} call{fetchCalls.counts.rows_matched === 1 ? '' : 's'} matched so far
                </span>
              )}
            </div>
          )}
          {fetchCalls.phase === 'done' && (
            <div className="ty-caption" style={{ marginTop: 6, color: 'var(--brand-green-deep)' }}>
              {fetchCalls.counts?.transcribed ?? 0} call{(fetchCalls.counts?.transcribed ?? 0) === 1 ? '' : 's'} transcribed — showing now
              {' '}({fetchCalls.counts?.rows_matched ?? 0} matched · {fetchCalls.counts?.rows_imported ?? 0} new ·{' '}
              {fetchCalls.counts?.summarized ?? 0} summarized
              {(fetchCalls.counts?.case_summary_refired ?? 0) > 0 ? ' · case summary refreshed' : ''}).
            </div>
          )}
          {fetchCalls.phase === 'failed' && (
            <div className="ty-caption" style={{ marginTop: 6, color: 'var(--sla-red)' }}>
              {fetchCalls.message} You can press the button again to retry — re-running is safe.
            </div>
          )}
          {fetchCalls.phase === 'conflict' && (
            <div className="ty-caption" style={{ marginTop: 6, color: 'var(--brand-orange-deep)', display: 'flex', alignItems: 'center', gap: 6 }}>
              <span style={{ width: 6, height: 6, borderRadius: 999, background: 'var(--brand-orange)', flexShrink: 0 }} />
              {fetchCalls.message}
            </div>
          )}
        </div>
      )}

      {/* Known recording URLs (auto-collected from answered UCID calls) ·
          Mohan 2026-05-18 "call has to have who called also" — attribute each
          url to its agent + duration from case_signals.ucids when known. */}
      <div className="field-label" style={{ marginBottom: 6 }}>Recording URL(s)</div>
      {extraUrls.map((u, i) => {
        // Lookup the originating UCID-call for this recording_url, if any.
        const meta = (signalUcids ?? []).find(s => s.recording_url === u)
          ?? attempts.find(a => a.recording_url === u)
          ?? null
        const agent = meta && 'agent_name' in meta ? meta.agent_name : null
        const status = meta && 'call_status' in meta ? meta.call_status : null
        const talk = meta && 'talk_time_s' in meta ? meta.talk_time_s : null
        return (
          <div key={i} style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 6 }}>
            <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
              {(agent || status) && (
                <div className="ty-caption" style={{ font: '500 11px/1.2 var(--font)', color: 'var(--brand-text-soft)' }}>
                  {agent ? <strong style={{ color: 'var(--brand-text)' }}>{agent}</strong> : 'unknown agent'}
                  {status ? <> · {status}</> : null}
                  {(talk ?? 0) > 0 ? <> · {talk}s</> : null}
                </div>
              )}
              <span className="ty-mono" style={{ font: '500 11px var(--font-mono)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', color: 'var(--brand-text-soft)' }}>{u}</span>
            </div>
            <button className="btn btn--ghost btn--sm" onClick={() => setExtraUrls(extraUrls.filter((_, j) => j !== i))}>
              <Icon name="x" size={11} />
            </button>
          </div>
        )
      })}
      {/* Attach & transcribe — Stage 3 §12. Submits to the orchestrator
          attach-recording endpoint; the STT + paraphrase chain runs server-side
          in BackgroundTasks and is polled via the idempotent re-POST. */}
      {queueRes.phase === 'unavailable' ? (
        <div className="ty-caption" style={{ marginTop: 6, color: 'var(--brand-text-muted)' }}>{queueRes.reason}</div>
      ) : (
        <>
          <div style={{ display: 'flex', gap: 6 }}>
            <input value={newUrl} onChange={e => setNewUrl(e.target.value)}
              onKeyDown={e => e.key === 'Enter' && attachUrl()}
              placeholder="https://s3.ap-south-1.amazonaws.com/3m-pu.TelephonyProvider.com/NorthstarOps/….mp3"
              disabled={attach.phase === 'submitting' || attach.phase === 'active'}
              style={{ flex: 1, height: 34, padding: '0 10px', border: '1px solid var(--brand-border)', borderRadius: 8, font: '500 12px var(--font-mono)', color: 'var(--brand-text)' }} />
            <button
              className="btn btn--primary btn--sm"
              onClick={attachUrl}
              disabled={!S3_URL_RE.test(newUrl.trim()) || queueRes.phase === 'loading' || attach.phase === 'submitting' || attach.phase === 'active' || !canMutate}
            >
              {attach.phase === 'submitting' ? 'Attaching…' : 'Attach & transcribe'}
            </button>
          </div>
          {newUrl.trim() && !S3_URL_RE.test(newUrl.trim()) && (
            <div className="ty-caption" style={{ marginTop: 4, color: 'var(--brand-text-muted)' }}>
              Must be an TelephonyProvider recording URL: https://s3.ap-south-1.amazonaws.com/3m-pu.TelephonyProvider.com/NorthstarOps/….mp3
            </div>
          )}
          {!canMutate && (
            <div className="ty-caption" style={{ marginTop: 4, color: 'var(--brand-text-muted)' }}>
              Your role is read-only — attaching a recording needs a mutating role.
            </div>
          )}
          {attach.phase === 'active' && (
            <div style={{ marginTop: 8 }}>
              <StepWait
                steps={ATTACH_STEPS}
                active={attach.stage === 'transcribed' ? 'paraphrasing' : attach.stage}
                labels={RECORDING_STAGE_LABELS}
              />
              <PhaseWait
                phase={`${RECORDING_STAGE_LABELS[attach.stage] ?? attach.stage} — transcript appears after the STT + paraphrase pass (usually 1–3 min)`}
                showElapsed
                size="compact"
                style={{ marginTop: 6 }}
              />
            </div>
          )}
          {attach.phase === 'done' && (
            <div className="ty-caption" style={{ marginTop: 6, color: 'var(--brand-green-deep)' }}>
              Recording attached — transcription + paraphrase complete. The paraphrase is written to the case's investigation notes.
            </div>
          )}
          {attach.phase === 'failed' && (
            <div className="ty-caption" style={{ marginTop: 6, color: 'var(--sla-red)' }}>
              Transcription chain failed at “{attach.stage.replace(/^failed_/, '')}”. The backend keeps this case idempotent — re-attaching from here will not restart the chain.
            </div>
          )}
          {attach.phase === 'error' && (
            <div className="ty-caption" style={{ marginTop: 6, color: 'var(--sla-red)' }}>{attach.message}</div>
          )}
        </>
      )}
    </div>
  )
}


function ReadyToCallGate({ vocCaseId, onAttempted, onSkipCalled }: {
  vocCaseId?: number
  onAttempted?: () => void
  onSkipCalled?: () => void
}) {
  const { email, canMutate } = useTier()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)
  const [dialable, setDialable] = useState(true)
  // Separate from `busy` so the dial button can show its own "Dialling…"
  // state distinct from "Ready to call" logging (wait-UX handoff Pass 1).
  const [dialBusy, setDialBusy] = useState(false)
  const dialRequestRef = useRef(0)

  useEffect(() => {
    dialRequestRef.current += 1
    setBusy(false)
    setDialBusy(false)
    setError(null)
    setSuccess(null)
    setDialable(true)
  }, [vocCaseId])

  const fire = async (notes: string | null) => {
    if (!vocCaseId || busy) return
    setBusy(true); setError(null); setSuccess(null)
    try {
      await apiPost(
        `/voc-complaints/v1/voc/case/${vocCaseId}/call-attempt`,
        notes != null ? { notes } : {},
        { actorEmail: email ?? undefined },
      )
      setSuccess(notes ? 'Marked as already called — fetching that call from TelephonyProvider now' : 'Call attempt logged — dial customer now')
      onAttempted?.()
      // Skip ("already called offline") = the call exists in TelephonyProvider CDR —
      // auto kick the on-demand fetch+transcribe for this case (Mohan 2026-07-23).
      if (notes != null) onSkipCalled?.()
    } catch (e) {
      setError(e instanceof ApiPostError ? `${e.status}: ${e.message}` : String((e as Error)?.message ?? e))
    } finally {
      setBusy(false)
    }
  }

  const dialViaTelephonyProvider = async () => {
    if (!vocCaseId || busy || !email) return
    const requestCaseId = vocCaseId
    const requestToken = ++dialRequestRef.current
    setBusy(true); setDialBusy(true); setError(null); setSuccess(null)
    try {
      const res = await apiPost<
        { agent_id: string },
        {
          dry_run?: boolean; dialable?: boolean; ucid?: string | null; status?: string | null
          // TelephonyProvider refusal surfaces as HTTP 200 + {"error": reason, "message": "..."}
          // (routes_mutations._audit_and_return) — NOT a non-2xx. Check before success.
          error?: string; message?: string
        }
      >(
        `/voc-complaints/v1/voc/case/${requestCaseId}/click-to-call`,
        { agent_id: email.split('@')[0].toLowerCase() },
        { actorEmail: email },
      )
      if (dialRequestRef.current !== requestToken) return
      if (res.error) {
        setError(res.message || `Dial refused: ${res.error}`)
      } else if (res.dialable === false) {
        setDialable(false)
        setSuccess('No phone on file — TelephonyProvider dial unavailable')
      } else if (res.dry_run) {
        setSuccess('Dial queued (dry-run — push disabled)')
      } else {
        setSuccess(res.ucid ? `TelephonyProvider dial queued · UCID ${res.ucid}` : 'TelephonyProvider dial queued')
      }
    } catch (e) {
      if (dialRequestRef.current !== requestToken) return
      setError(e instanceof ApiPostError ? `${e.status}: ${e.message}` : String((e as Error)?.message ?? e))
    } finally {
      if (dialRequestRef.current === requestToken) { setBusy(false); setDialBusy(false) }
    }
  }

  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 16, padding: 4, flexWrap: 'wrap' }}>
      <div style={{ width: 44, height: 44, borderRadius: 12, background: 'var(--brand-orange-15)', border: '1px solid var(--brand-orange-30)', color: 'var(--brand-orange)', display: 'grid', placeItems: 'center' }}>
        <Icon name="phone" size={20} />
      </div>
      <div style={{ flex: 1 }}>
        <h2 className="ty-h2" style={{ fontSize: 16 }}>Pre-call enrichment complete</h2>
        <div className="ty-caption">
          {error
            ? <span style={{ color: 'var(--sla-red)' }}>{error}</span>
            : success
              ? <span style={{ color: 'var(--brand-green-deep)' }}>{success}</span>
              : 'Ready to dial. Paste the TelephonyProvider S3 URL after the call.'}
        </div>
      </div>
      <button
        className="btn btn--ghost btn--sm"
        onClick={() => fire('Skipped — already called offline')}
        disabled={!vocCaseId || busy || !canMutate || !email}
      >
        Skip — already called
      </button>
      <ButtonBusy
        className="btn btn--green btn--sm"
        onClick={dialViaTelephonyProvider}
        busy={dialBusy}
        busyLabel="Dialling…"
        disabled={!vocCaseId || busy || !canMutate || !email || !dialable}
      >
        <Icon name="phone" size={13} /> Dial via TelephonyProvider
      </ButtonBusy>
      <button
        className="btn btn--primary btn--lg"
        onClick={() => fire(null)}
        disabled={!vocCaseId || busy || !canMutate || !email}
      >
        <Icon name="play" size={14} /> {busy ? 'Logging…' : 'Ready to call customer'}
      </button>
    </div>
  )
}

export function S2CasePage({ journeyAt = 'pre_call', vocCaseId, onBack }: {
  journeyAt?: string; vocCaseId?: number; onBack?: () => void
}) {
  // 2026-05-18 PII reveal — audit-logged via POST /case/{id}/reveal.
  // Backend masks customer_name → '[CUSTOMER]', customer_phone → last4 only,
  // test_name → '[TEST]'. Reveal response replaces with real values in local state.
  const [revealed, setRevealed] = useState<{
    customer_name?: string
    customer_phone?: string
    test_names?: Map<number, string>  // test_id → real name
  }>({})
  const [revealedAt, setRevealedAt] = useState<Date | null>(null)
  const [verdictSeed, setVerdictSeed] = useState<CapaVerdictSeed | null>(null)
  const [rcaCompletionOverride, setRcaCompletionOverride] = useState<RcaCompletionOverride | null>(null)
  // Bump on "Skip — already called" → CallAttemptsPanel auto-starts fetch-calls.
  const [skipFetchTrigger, setSkipFetchTrigger] = useState(0)

  useEffect(() => {
    setVerdictSeed(null)
    setRcaCompletionOverride(null)
  }, [vocCaseId])

  const reveal = async (fields: Array<'customer_name' | 'customer_phone' | 'test_names'>) => {
    if (!vocCaseId) return
    const r = await fetch(`/voc-complaints/v1/voc/case/${vocCaseId}/reveal`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      redirect: 'manual',
      body: JSON.stringify({ fields, reason: 'voc-associate-review' }),
    })
    if (!r.ok) { console.error('reveal failed', r.status); return }
    const data = await r.json()
    setRevealed(prev => ({
      customer_name: data.customer_name ?? prev.customer_name,
      customer_phone: data.customer_phone ?? prev.customer_phone,
      test_names: data.test_names
        ? new Map([
            ...(prev.test_names ?? new Map()),
            ...(data.test_names as { test_id: number; test_name: string }[]).map(
              t => [t.test_id, t.test_name] as [number, string]
            ),
          ])
        : prev.test_names,
    }))
    setRevealedAt(new Date())
  }

  const [extraUrls, setExtraUrls] = useState<string[]>([])

  // Live data — each panel exposes loading + error + retry; failures surface a banner instead of silently
  // falling back to demo fixtures (per audit S2-P0-02).
  const fullUrl     = vocCaseId ? `/voc-complaints/v1/voc/case/${vocCaseId}/full` : null

  const testsUrl    = vocCaseId ? `/voc-complaints/v1/voc/case/${vocCaseId}/tests` : null
  // include_transcript=true surfaces raw_text_redacted + duration_s per attempt
  // (mig 097 cdr.call_transcript + cdr.call_summary_llm). Investigator gets
  // both the LLM summary + the actual turns without a second round-trip.
  const callsUrl    = vocCaseId ? `/voc-complaints/v1/voc/case/${vocCaseId}/call-attempts?include_transcript=true` : null

  const fullReq  = useApi<CasePanel>(fullUrl)
  const lastGoodFullRef = useRef<CasePanel | null>(null)
  const testsReq = useApi<TestsResp>(testsUrl)
  const callsReq = useApi<CallAttemptsResp>(callsUrl)

  // Auto-add recording_urls from ANSWERED UCID calls — Mohan 2026-05-18:
  // "what about answered unanswered" — only Answered + talk_time > 0 calls
  // carry conversation worth transcribing. Unanswered rings / voicemails
  // produce noise that costs LLM credits for nothing. De-duped by URL.
  useEffect(() => {
    const urls = (fullReq.data?.case_signals?.ucids ?? [])
      .filter(u => u.call_status === 'Answered' && (u.talk_time_s ?? 0) > 0)
      .map(u => u.recording_url)
      .filter((u): u is string => !!u && u.length > 0)
    if (urls.length === 0) return
    setExtraUrls(prev => {
      const seen = new Set(prev)
      const additions = urls.filter(u => !seen.has(u))
      return additions.length ? [...prev, ...additions] : prev
    })
  }, [fullReq.data])

  useEffect(() => {
    if (fullReq.data) lastGoodFullRef.current = fullReq.data
  }, [fullReq.data])

  const candidatePanel = fullReq.data ?? lastGoodFullRef.current
  const livePanel = scopePanelToCase(candidatePanel, vocCaseId)
  const rcaCaseRecord = livePanel && rcaCompletionOverride?.vocCaseId === vocCaseId
    ? {
        ...livePanel.case,
        rca_complete_at: rcaCompletionOverride.at,
        rca_disposition: rcaCompletionOverride.disposition,
      }
    : livePanel?.case
  const liveTests  = testsReq.data?.tests ?? null
  const callAttempts = callsReq.data ?? null

  // Merged call counts — union of /call-attempts (NPS-callback queue subset)
  // and case_signals.ucids (full OMS.LOGS UCID list). Deduped by UCID.
  // Both surfaces (header pill + §8b hint) read this so the case-page never
  // disagrees with itself on "how many calls were made".
  const callCounts = (() => {
    const seen = new Set<string>()
    let total = 0, answered = 0
    const push = (id: string | null | undefined, status: string | null | undefined, talk: number | null | undefined) => {
      if (!id || seen.has(id)) return
      seen.add(id); total++
      if (status === 'Answered' && (talk ?? 0) > 0) answered++
    }
    for (const a of callAttempts?.attempts ?? []) push(a.cdr_call_id, a.call_status, a.talk_time_s)
    for (const u of fullReq.data?.case_signals?.ucids ?? []) push(u.ucid, u.call_status ?? null, u.talk_time_s ?? null)
    return { total, answered }
  })()

  const specialistId = livePanel?.specialist_360?.identity?.specialist_id
  // Peer-percentile fetch dropped 2026-05-19 — Mohan: "peer profile is of no
  // use in s2". Deprecated _SpecialistProfile component removed in the same pass.

  // Mohan 2026-05-17: embed the FieldSpecialist stats card (E2 ChipStrip-style) inside §5.
  // Needs the specialist-360 /profile + age-mix endpoints — same source as E2Profile.
  const specialistProfileUrl = specialistId ? `/specialist-360/v2/specialist/${specialistId}/profile` : null
  const specialistProfileReq = useApi<import('../api/types').SpecialistProfileResponse>(specialistProfileUrl)
  const specialistProfile    = specialistProfileReq.data

  const caseData: CaseHeader | null = livePanel ? panelToCaseHeader(livePanel) : null
  const headerId = caseData?.id ?? (vocCaseId != null ? `VOC-${vocCaseId}` : 'Case')
  const headerCapa = livePanel?.linkages?.capa_bridge
  const breadcrumbs: React.ReactNode[] = ['Kanban', 'All open', <strong key="id" style={{ color: 'var(--brand-text)' }}>{headerId}</strong>]

  // Page-level loading / error / empty when the case spine itself isn't yet rendered.
  const showCaseLoading = fullReq.loading && !livePanel
  const showCaseError   = !!fullReq.error && !livePanel
  const showStaleCaseError = !!fullReq.error && !!livePanel
  const showNoVocId     = !vocCaseId && !livePanel

  // When the case spine fails OR is loading OR no vocCaseId was provided, the
  // ID + source + category chips have no real values. The header strip renders
  // a "loading…" placeholder rather than fixture content.
  // 2026-05-18: revealed.customer_name overrides the masked '[CUSTOMER]' after reveal.
  const displayCustomerName = revealed.customer_name ?? caseData?.customer ?? '[CUSTOMER]'
  const customerFull = revealed.customer_name ?? caseData?.customerFull ?? 'Customer'
  const customerInitials = customerFull.split(' ').map(w => w[0]).join('').slice(0, 2).toUpperCase() || '··'
  // Phone: use revealed full number when available; else show last4 mask from API.
  const displayPhone = revealed.customer_phone
    ?? (caseData?.mobile_last4 && caseData.mobile_last4 !== '—' ? `••• ••• ${caseData.mobile_last4}` : '•••')

  return (
    <AppShell active="kanban" breadcrumbs={breadcrumbs} dense>
      {/* Case header strip */}
      <div style={{ padding: '16px 24px', background: '#fff', borderBottom: '1px solid var(--brand-border)', position: 'sticky', top: 56, zIndex: 5 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap' }}>
          <span style={{ width: 8, height: 8, borderRadius: 999, background: caseData ? 'var(--sla-amber)' : 'var(--brand-border)' }} />
          <span
            className="ty-mono"
            style={{
              font: '700 17px var(--font-mono)',
              color: 'var(--brand-orange)',
              letterSpacing: '-0.01em',
            }}
            title="VOC case id"
          >
            {headerId}
          </span>
          {caseData && caseData.request_id && caseData.request_id !== '—' && (
            <>
              <span style={{ color: 'var(--brand-text-disabled)' }}>·</span>
              <span
                className="ty-mono"
                style={{
                  font: '700 17px var(--font-mono)',
                  color: 'var(--brand-green)',
                  letterSpacing: '-0.01em',
                }}
                title="Source request_id — Snowflake join key for the originating draw"
              >
                {caseData.request_id}
              </span>
            </>
          )}
          <span style={{ color: 'var(--brand-text-disabled)' }}>·</span>
          <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
            {caseData ? (
              <>
                <SourceChip source={caseData.source} />
                <span className="chip chip--outline" title="Complaint channel">
                  {livePanel.case.complaint_source_label ?? livePanel.case.source}
                </span>
                <span className="chip chip--outline">{caseData.category}</span>
                {livePanel.case.sheet_presence === 'writer' && (
                  <span className="chip chip--green" title="Written by the canonical sheet writer">✓ sheet</span>
                )}
                {livePanel.case.sheet_presence === 'manual' && (
                  <span className="chip chip--amber" title="Present in sheet through a manual entry">✓ sheet (manual)</span>
                )}
                {livePanel.case.sheet_presence === 'absent' && (
                  <span className="chip chip--outline" title="Not found in the complaint sheet">✗ not in sheet</span>
                )}
                {livePanel.case.rca_disposition === 'needs_detailed_capa' && (
                  <span className="chip" style={{ color: '#5f3aa8', background: '#f4efff', borderColor: '#d8caef' }}>
                    needs detailed CAPA
                  </span>
                )}
                {livePanel.case.rca_disposition === 'rca_sufficient' && (
                  <span className="chip chip--green">RCA sufficient</span>
                )}
                {headerCapa?.linked && headerCapa.link && (
                  <span className="chip chip--green" title={`Linked CAPA ${headerCapa.link.capa_number}`}>
                    <Icon name="shield-check" size={10} aria-hidden="true" /> CAPA · {headerCapa.link.capa_number}
                  </span>
                )}
              </>
            ) : showCaseLoading ? (
              <Skeleton width={120} height={20} />
            ) : (
              <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>(awaiting case data)</span>
            )}
          </div>
          <div className="spacer" />
          {caseData && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
              <div
                className="avatar avatar--orange"
                role="img"
                aria-label={customerFull !== 'Customer' ? `Customer: ${customerFull}` : 'Customer name masked'}
              >
                {customerFull !== 'Customer' ? customerInitials : '··'}
              </div>
              <div>
                {/* 2026-05-18: displayCustomerName shows revealed.customer_name when available,
                    else falls back to '[CUSTOMER]' (backend default after PII mask). */}
                <div style={{ font: '600 14px/1.2 var(--font)' }}>{displayCustomerName}</div>
                <div className="ty-caption tnum" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                  <Icon name="phone" size={11} aria-hidden="true" />
                  {/* displayPhone: full number when revealed, else last4 mask from customer_360 */}
                  <span aria-label={revealed.customer_phone ? `Mobile ${revealed.customer_phone}` : 'Mobile number masked'}>
                    {displayPhone}
                  </span>
                  <span style={{ color: 'var(--brand-text-disabled)' }} aria-hidden="true">·</span>
                  <Icon name="map-pin" size={11} aria-hidden="true" /> {caseData.city}
                  <span style={{ color: 'var(--brand-text-disabled)' }} aria-hidden="true">·</span>
                  <span style={{ color: 'var(--brand-text-soft)' }}>{caseData.hub}</span>
                </div>
              </div>
            </div>
          )}
          {caseData && !revealed.customer_name && (
            // F-022/F-023 2026-05-19: Reveal PII is audit-logged (high
            // consequence). Previously matched navigation buttons (Queue,
            // Open FieldSpecialist 360) in visual weight, encouraging absent-minded
            // clicks. Now dashed amber border + "audit-logged" sub-label
            // signal "intentional click, on the record" without shouting.
            <button
              className="btn btn--ghost btn--sm"
              onClick={() => reveal(['customer_name', 'customer_phone'])}
              title="Reveal customer name and phone — recorded in audit log"
              aria-label="Reveal customer PII — audit logged"
              style={{
                borderStyle: 'dashed',
                borderColor: 'var(--brand-orange-deep, #B86A00)',
                color: 'var(--brand-orange-deep, #B86A00)',
              }}
            >
              <Icon name="eye" size={13} aria-hidden="true" /> Reveal PII
              <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)', marginLeft: 4 }}>· audit-logged</span>
            </button>
          )}
          {/* F-008 2026-05-19: hide pill entirely when total=0 — "0/0 calls" reads as broken.
              When ≥1, label is "{answered} of {total} answered" with tooltip clarifying the denominator. */}
          {callCounts.total > 0 && (
            <span
              className={`chip ${callCounts.answered > 0 ? 'chip--green' : 'chip--amber'}`}
              title={`${callCounts.answered} answered of ${callCounts.total} dial attempts`}
            >
              <Icon name="phone" size={10} /> {callCounts.answered} of {callCounts.total} answered
            </span>
          )}
          {caseData && (
            <>
              <div className="divider-v" style={{ height: 24 }} />
              <div className="hstack" style={{ gap: 6 }}>
                <span className="ty-caption">Owner</span>
                <AgentAvatar id={caseData.agent} />
                {vocCaseId && livePanel?.case?.assigned_to && (
                  <>
                    <button
                      className="btn btn--ghost btn--sm"
                      title="Unclaim — remove yourself from this case"
                      onClick={async () => {
                        if (!confirm('Unclaim this case? It returns to the unassigned queue.')) return
                        try {
                          const r = await fetch(`/voc-complaints/v1/voc/case/${vocCaseId}/unassign`, {
                            method: 'POST', credentials: 'include',
                            headers: { 'Content-Type': 'application/json' },
                            // UnassignRequest schema is extra='forbid' with NO fields
                            body: JSON.stringify({}),
                          })
                          if (r.ok) { fullReq.retry(); } else {
                            const txt = await r.text().catch(() => '')
                            alert('Unclaim failed: ' + r.status + ' ' + txt.slice(0, 200))
                          }
                        } catch (e) { alert('Unclaim error: ' + e) }
                      }}
                    >
                      <Icon name="x" size={11} /> Unclaim
                    </button>
                    <button
                      className="btn btn--ghost btn--sm"
                      title="Transfer to another investigator"
                      onClick={async () => {
                        const target = prompt('Transfer to email (e.g. teammate@ops.example.org)')?.trim()
                        if (!target || !target.includes('@')) return
                        try {
                          const r = await fetch(`/voc-complaints/v1/voc/case/${vocCaseId}/assign`, {
                            method: 'POST', credentials: 'include',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ actor_email: target }),
                          })
                          if (r.ok) { fullReq.retry(); } else { alert('Transfer failed: ' + r.status) }
                        } catch (e) { alert('Transfer error: ' + e) }
                      }}
                    >
                      <Icon name="arrow-right" size={11} /> Transfer
                    </button>
                  </>
                )}
                {vocCaseId && livePanel?.case && livePanel.case.pipeline_status !== 'closed' && (
                  <button
                    className="btn btn--ghost btn--sm"
                    style={{
                      borderStyle: 'dashed',
                      borderColor: 'var(--sla-red, #C03939)',
                      color: 'var(--sla-red, #C03939)',
                    }}
                    title="Archive as R&R — case routed to R&R workflow. Customer NOT called yet; complaint verdict pending. Closes the case without claiming defect/non-defect."
                    onClick={async () => {
                      const note = prompt(
                        'R&R archive note — case is being routed to R&R workflow. Customer has NOT been called; complaint verdict pending. Add context if any:',
                        ''
                      )
                      if (note === null) return  // cancelled
                      try {
                        // R&R archive = pure state transition to closed, no verdict
                        // claims. Mohan 2026-05-18: 'we just don't know · not a
                        // complaint has to come in verdict as we would have called
                        // the customer'. Use generic /transition, NOT
                        // /finalize-verdict (which would stamp clarity_verdict).
                        const r = await fetch(`/voc-complaints/v1/voc/case/${vocCaseId}/transition`, {
                          method: 'POST', credentials: 'include',
                          headers: { 'Content-Type': 'application/json' },
                          body: JSON.stringify({
                            target_status: 'closed',
                            actor_email: 'r_and_r_archive',
                            note: 'R&R archive · routed to R&R workflow · customer not called · verdict pending' + (note ? ' · ' + note : ''),
                          }),
                        })
                        if (!r.ok) {
                          const t = await r.text().catch(() => '')
                          alert('R&R archive failed: ' + r.status + ' ' + t.slice(0, 200))
                          return
                        }
                        fullReq.retry()
                      } catch (e) { alert('R&R error: ' + e) }
                    }}
                  >
                    <Icon name="archive" size={11} /> R&R archive
                  </button>
                )}
              </div>
            </>
          )}
          {onBack && <button className="btn btn--ghost btn--sm" onClick={onBack}><Icon name="arrow-left" size={13} /> Queue</button>}
          {/* Dead "more" menu removed (audit S2-105). Reintroduce only when
              the per-case actions are spec'd — Reassign / Mark duplicate /
              Reopen all have dedicated routes; a top-bar overflow menu
              should compose those, not stub them. */}
        </div>
      </div>

      <div style={{ padding: '16px 24px 48px', maxWidth: 1100, margin: '0 auto' }}>
        {/* PII reveal badge — shown after operator clicks Reveal PII or Reveal masked.
            Persists until page refresh (local state only — backend audit trail is permanent). */}
        {revealedAt && (
          <div className="chip chip--amber" style={{ marginBottom: 12, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <Icon name="eye" size={12} aria-hidden="true" /> PII revealed — refresh to re-mask
          </div>
        )}

        {/* No case id supplied — likely deep-link without state */}
        {showNoVocId && (
          <EmptyState
            icon="message-square"
            title="No case selected"
            hint="Open a case from the triage queue to investigate it here."
          />
        )}

        {/* API failure on the case spine — banner + retry, NO fixture content below */}
        {showCaseError && (
          <ErrorBanner
            size="full"
            message="Live case data unavailable"
            detail={fullReq.error ?? undefined}
            onRetry={fullReq.retry}
          />
        )}
        {showStaleCaseError && (
          <ErrorBanner
            size="full"
            message="Case refresh failed"
            detail={`Showing the last loaded case state. ${fullReq.error ?? ''}`}
            onRetry={fullReq.retry}
          />
        )}

        {vocCaseId && livePanel?.case.source === 'social' && !livePanel.case.request_id && (
          <SocialRequestLinkPanel vocCaseId={vocCaseId} onLinked={fullReq.retry} />
        )}

        {/* Stepper auto-advances ONLY when an ANSWERED UCID call carries
            transcript or recording_url (Mohan 2026-05-18). Unanswered rings
            don't move the case forward — agent reached out but no conversation
            captured. §11 "Skip — already called" / "Ready to call customer"
            buttons set call_attempted_at but DO NOT advance the stepper. */}
        <div style={{ marginBottom: 16 }}>
          <JourneyStepper
            activeId={
              (livePanel?.case_signals?.ucids ?? []).some(
                u => u.call_status === 'Answered'
                  && (u.talk_time_s ?? 0) > 0
                  && (u.has_transcript || !!u.recording_url)
              )
                ? 'investigate'
                : journeyAt
            }
          />
        </div>

        {/* Panel order locked 2026-05-18 by Mohan:
              §5 Customer Signal → §7 Timeline → §8 Tests → §8b Calls →
              §11 Ready-to-call gate → §9 Customer record → §6 FreshDesk →
              §10 FieldSpecialist profile (preserved at end). */}

        <Section accent>
          <SectionHead
            num="§5"
            title="Customer Signal"
            hint="BLUF · pre-call synthesis"
            action={caseData ? <span className="ty-caption">received {caseData.age} ago</span> : null}
          />
          <BlufPanel
            panel={livePanel ?? undefined}
            profile={specialistProfile ?? null}
            loading={showCaseLoading}
            error={fullReq.error}
            onRetry={fullReq.retry}
          />
        </Section>

        <Section>
          <SectionHead
            num="§5b"
            title="FieldSpecialist track record"
            hint="violations last 90 days — SOP · VPP(painful proxy) · MPP(grooming) · behaviour · penalties"
          />
          <SpecialistViolationsPanel vocCaseId={vocCaseId} />
        </Section>

        {/* Spec 217 V2-COMPLAINT (W14) — guest panel; reads only, host bootstrap untouched. */}
        <Section>
          <SectionHead
            num="§5c"
            title="Complaint → source"
            hint="INV-5 · route · steward"
          />
          <ComplaintSourcePanel vocCaseId={vocCaseId} />
        </Section>

        <Section>
          <SectionHead
            num="§7"
            title="Order timeline"
            hint={caseData?.request_id && caseData.request_id !== '—'
              ? caseData.request_id
              : undefined} />
          <OrderTimeline
            journey={livePanel?.request_journey ?? undefined}
            caseSignals={livePanel?.case_signals ?? undefined}
            loading={showCaseLoading}
            error={fullReq.error}
            onRetry={fullReq.retry}
          />
          {/* 2026-05-18: §7 Failure Signals — anomalies under the stepper.
              Pure derivation, no SF pull. Empty = happy path (no card). */}
          <FailureSignals signals={livePanel?.failure_signals ?? []} />
          {/* 2026-05-18: §7 Scheduled-vs-Actual strip — per-milestone
              | (sched) + ● (actual). Pure derivation, no SF pull. */}
          <JourneyScheduledVsActual rows={livePanel?.journey_sla_strip ?? []} />
          {/* Call log lives in §8b, not here (Mohan 2026-05-18). */}
        </Section>

        <Section>
          <SectionHead num="§8" title="Tests ordered"
            hint={testsReq.loading && !liveTests
              ? 'loading…'
              : liveTests
                ? `${liveTests.length} ordered · ${liveTests.filter(t => t.reported).length} reported`
                : undefined}
            action={!revealed.test_names
              ? (
                // 2026-05-18: Reveal masked test names — POST /case/{id}/reveal with fields=['test_names'].
                // Dates (reported_at, completed_at) and status badge always visible — never masked.
                <button
                  className="btn btn--ghost btn--sm"
                  onClick={() => reveal(['test_names'])}
                  title="Reveal masked test names — logged to audit trail"
                  aria-label="Reveal masked test names — audit logged"
                >
                  <Icon name="eye" size={13} aria-hidden="true" /> Reveal masked
                </button>
              )
              : undefined} />
          <TestsPanel
            liveTests={liveTests}
            revealedTestNames={revealed.test_names}
            loading={testsReq.loading}
            error={testsReq.error}
            onRetry={testsReq.retry}
          />
        </Section>

        {/* §11 — Ready to call? — moved up per Mohan 2026-05-19 reorder
            (1=signal · 2=timeline · 3=tests · 4=ready-to-call · 5=calls ·
            6=investigation · 7=promises · 8=verdict · 9=customer · 10=FD). */}
        <Section accent>
          <SectionHead num="§11" title="Ready to call?" hint="pre-call gate" />
              <ReadyToCallGate vocCaseId={vocCaseId} onAttempted={callsReq.retry} onSkipCalled={() => setSkipFetchTrigger(t => t + 1)} />
        </Section>

        <Section id="call-attempts">
          <SectionHead num="§8b" title="Call attempts"
            hint={callsReq.loading && !callAttempts
              ? 'loading CDR history…'
              : callCounts.total > 0
                ? `${callCounts.total} total · ${callCounts.answered} answered`
                : undefined}
          />
          <CallAttemptsPanel
            data={callAttempts}
            signalUcids={livePanel?.case_signals?.ucids ?? []}
            phoneMatchedCalls={livePanel?.cdr_calls_by_phone ?? []}
            extraUrls={extraUrls}
            setExtraUrls={setExtraUrls}
            vocCaseId={vocCaseId}
            sourcePk={livePanel?.case?.source_pk ?? null}
            loading={callsReq.loading}
            error={callsReq.error}
            onRetry={callsReq.retry}
            onFetched={() => { callsReq.retry(); fullReq.retry() }}
            autoFetchTrigger={skipFetchTrigger}
          />
        </Section>

        {/* §13 Investigation — inline replacement for S3 + S4 routes (Mohan
            2026-05-18 "ideally they should get collapsed to one sheet").
            Renders investigation_notes from voc_complaints.case (legacy
            backfilled via mig 115) + live transcript from case_signals.ucids
            + LLM summary cards from cdr.call_summary_llm. */}
        <Section>
          <SectionHead num="§13" title="Investigation"
            hint={(() => {
              const u = livePanel?.case_signals?.ucids ?? []
              const tx = u.filter(x => x.has_transcript).length
              const sm = u.filter(x => x.has_summary).length
              const parts: string[] = []
              if (livePanel?.case?.investigation_notes) parts.push('notes')
              if (tx) parts.push(`${tx} transcript${tx > 1 ? 's' : ''}`)
              if (sm) parts.push(`${sm} LLM summary`)
              return parts.length ? parts.join(' · ') : undefined
            })()}
          />
          <InvestigationPanel
            notes={livePanel?.case?.investigation_notes ?? null}
            ucids={livePanel?.case_signals?.ucids ?? []}
            loading={showCaseLoading}
          />
        </Section>

        <Section>
          <SectionHead num="§13c" title="Root cause (RCA)" hint="ordered why-chain · evidence-backed factor tags" />
          {rcaCaseRecord && (
            <RcaPanel
              vocCaseId={vocCaseId}
              caseRecord={rcaCaseRecord}
              onChanged={fullReq.retry}
              onCompleted={setRcaCompletionOverride}
            />
          )}
        </Section>

        {/* §13d — Customer promises (Mohan 2026-05-19 ONE-LONG-SCROLL doctrine).
            Lifted inline from S6Promise; standalone #s6 route still works for
            dev-jumper. */}
        <Section>
          <SectionHead num="§13d" title="Customer promises"
            hint="capture promises made to customer; persists as customer_promise_items JSONB on close" />
          <S6Promise
            key={vocCaseId}
            vocCaseId={vocCaseId}
            initialItems={livePanel?.case?.customer_promise_items}
            onSaved={fullReq.retry}
            inline
          />
        </Section>

        {/* §14 — Verdict & close (Mohan 2026-05-19 ONE-LONG-SCROLL doctrine).
            Lifted inline from S5Resolve; standalone #s5 route still works for
            dev-jumper. Skips AppShell + JourneyStepper + summary cells (S2
            already shows case header + stepper + signals).

            Collapse only when canonical verdict fields exist. Legacy and
            resolved/closed cases without those fields remain recoverable;
            the backend explicitly permits verdict finalization there. */}
        <Section>
        {(() => {
          const src = livePanel?.case?.source
          const ps  = livePanel?.case?.pipeline_status
          const isLegacy = src === 'legacy_sheet'
          const isClosed = ps === 'resolved' || ps === 'closed'
          const hasSavedVerdict = Boolean(
            livePanel?.case?.clarity_verdict
            && livePanel.case.capa_summary?.trim(),
          )
          if (hasSavedVerdict) {
            const reason = isLegacy
              ? 'Legacy case · verdict recorded offline pre-system'
              : isClosed
                ? `Case ${ps} · verdict already issued`
                : 'Verdict saved · CAPA routing status appears below'
            return (
              <>
                <SectionHead num="§14" title="Verdict" hint="saved on case" />
                <div style={{ padding: '14px 16px', background: 'var(--brand-bg-softer)', borderRadius: 10, border: '1px solid var(--brand-border-soft)', display: 'flex', alignItems: 'flex-start', gap: 10 }}>
                  <Icon name="check-circle" size={16} style={{ color: 'var(--brand-text-soft)' }} />
                  <div>
                    <div className="ty-body" style={{ color: 'var(--brand-text-soft)' }}>{reason}</div>
                    {livePanel?.case?.capa_summary && (
                      <div className="ty-body" style={{ marginTop: 6 }}>{livePanel.case.capa_summary}</div>
                    )}
                    {livePanel?.case?.clarity_verdict && (
                      <span className="chip chip--outline" style={{ marginTop: 8 }}>Clarity · {livePanel.case.clarity_verdict}</span>
                    )}
                  </div>
                </div>
              </>
            )
          }
          return (
            <>
              <SectionHead num="§14" title="Verdict"
                hint="pick clarity + penalty tier + verdict summary → POST /finalize-verdict" />
              <S5Resolve
                key={vocCaseId}
                vocCaseId={vocCaseId}
                inline
                onSaved={(_result, payload) => {
                  setVerdictSeed({
                    penaltyAmountInr: payload.penalty_amount_inr,
                    penaltyPoints: payload.penalty_points,
                  })
                  fullReq.retry()
                }}
              />
            </>
          )
        })()}
          {rcaCaseRecord && (
            <RcaCaseResolutionAction
              vocCaseId={vocCaseId}
              caseRecord={rcaCaseRecord}
              onClosed={fullReq.retry}
            />
          )}
        </Section>

        <Section>
          <SectionHead
            num="§14b"
            title="CAPA bridge"
            hint="export closure context once; track CAPA state here read-only"
          />
          <CapaBridgePanel
            key={vocCaseId}
            vocCaseId={vocCaseId}
            panel={livePanel}
            verdictSeed={verdictSeed}
            onLinked={fullReq.retry}
            recordingUrl={
              livePanel?.case_signals?.ucids.find((call) => call.call_status === 'Answered' && call.recording_url)?.recording_url
              ?? livePanel?.cdr_calls_by_phone?.find((call) => call.call_status === 'Answered' && call.recording_url)?.recording_url
              ?? null
            }
          />
        </Section>

        <Section>
          <SectionHead num="§9" title="Customer record"
            hint={fullReq.loading && !livePanel
              ? 'loading…'
              : livePanel?.customer_360?.customer?.total_orders_seen
                ? `${livePanel.customer_360.customer.total_orders_seen} prior orders`
                : livePanel?.customer_nps_history?.order_count
                  ? `${livePanel.customer_nps_history.order_count} prior orders`
                  : undefined} />
          <CustomerRecord
            history={livePanel?.customer_nps_history ?? undefined}
            customer360={livePanel?.customer_360 ?? undefined}
            loading={fullReq.loading && !livePanel}
            error={fullReq.error}
            onRetry={fullReq.retry}
          />
          <div style={{ marginTop: 16 }}>
            <CustomerHistoryPanel vocCaseId={vocCaseId} owner={livePanel?.case?.assigned_to} />
          </div>
        </Section>

        <Section>
          <SectionHead num="§6" title="Prior FreshDesk threads"
            hint={fullReq.loading && !livePanel
              ? 'loading…'
              : livePanel?.freshdesk_recent
                ? `${livePanel.freshdesk_recent.length} in last 90 days`
                : undefined} />
          <FdPanel
            liveThreads={livePanel?.freshdesk_recent ?? undefined}
            loading={fullReq.loading && !livePanel}
            error={fullReq.error}
            onRetry={fullReq.retry}
          />
        </Section>

        {/* §10 FieldSpecialist profile lives on E2 — removed from S2 (Mohan 2026-05-18).
            S2 §5 still surfaces the FieldSpecialist ChipStrip + "Open FieldSpecialist 360" link. */}
      </div>
    </AppShell>
  )
}

/* ════════════════════════════════════════
   S3 — Post-call paste pipeline
════════════════════════════════════════ */

type PipelineState = 'idle' | 'fetching' | 'transcribing' | 'paraphrasing' | 'done'
const PHASE_ORDER: PipelineState[] = ['idle', 'fetching', 'transcribing', 'paraphrasing', 'done']

function phaseFor(cur: PipelineState, step: PipelineState): 'done' | 'running' | 'pending' {
  const ci = PHASE_ORDER.indexOf(cur), si = PHASE_ORDER.indexOf(step)
  return ci > si ? 'done' : ci === si ? 'running' : 'pending'
}

function PipelineStep({ icon, label, detail, state, last }: { icon: string; label: string; detail: string; state: string; last?: boolean }) {
  const isDone = state === 'done', isRun = state === 'running'
  return (
    <div style={{ display: 'flex', gap: 14, alignItems: 'flex-start', paddingBottom: last ? 0 : 14, position: 'relative' }}>
      <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', flexShrink: 0 }}>
        <div style={{ width: 32, height: 32, borderRadius: 999, background: isDone ? 'var(--brand-green)' : isRun ? 'var(--brand-orange)' : 'var(--brand-bg-soft)', color: isDone || isRun ? '#fff' : 'var(--brand-text-soft)', display: 'grid', placeItems: 'center', border: `2px solid ${isDone ? 'var(--brand-green-15)' : isRun ? 'var(--brand-orange-15)' : 'var(--brand-border)'}`, boxShadow: isRun ? '0 0 0 4px var(--brand-orange-15)' : 'none', transition: 'all .3s' }}>
          {isDone ? <Icon name="check" size={14} stroke={2.5} /> : <Icon name={icon} size={14} />}
        </div>
        {!last && <div style={{ width: 2, flex: 1, background: isDone ? 'var(--brand-green)' : 'var(--brand-border)', marginTop: 4, minHeight: 24 }} />}
      </div>
      <div style={{ flex: 1, paddingTop: 4 }}>
        <div className="hstack" style={{ gap: 8 }}>
          <h3 className="ty-h3" style={{ fontSize: 14, color: isRun ? 'var(--brand-orange-deep)' : isDone ? 'var(--brand-text)' : 'var(--brand-text-soft)' }}>{label}</h3>
          {isRun && <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, font: '600 10px/1 var(--font)', color: 'var(--brand-orange)', letterSpacing: '.06em', textTransform: 'uppercase' }}><span style={{ width: 5, height: 5, borderRadius: 999, background: 'var(--brand-orange)' }} />In progress</span>}
          {isDone && <span className="chip chip--green" style={{ height: 18, fontSize: 9, padding: '0 6px' }}>Done</span>}
        </div>
        <div className="ty-caption" style={{ marginTop: 2 }}>{detail}</div>
        {isRun && <div style={{ marginTop: 8, height: 4, background: 'var(--brand-border-soft)', borderRadius: 999, overflow: 'hidden' }}><div style={{ height: '100%', background: 'linear-gradient(90deg, var(--brand-orange-50), var(--brand-orange))', borderRadius: 999, width: '40%', animation: 'indet 1.6s ease-in-out infinite' }} /></div>}
      </div>
    </div>
  )
}

export function S3Paste() {
  const [url, setUrl] = useState('https://s3.ap-south-1.amazonaws.com/3m-pu.TelephonyProvider.com/NorthstarOps/2026-05-15/BLR1007556-call-001.mp3')
  const [phase, setPhase] = useState<PipelineState>('fetching')
  const [submitted, setSubmitted] = useState(true)

  useEffect(() => {
    if (!submitted) return
    // S3 is a demo-only screen. The interval walks a fixed phase sequence
    // independent of the current `phase` value — using functional setState
    // avoids closing over `phase` (silences exhaustive-deps without
    // re-firing the timer on every phase tick).
    const sequence: PipelineState[] = ['fetching', 'transcribing', 'paraphrasing', 'done']
    const timer = setInterval(() => {
      setPhase(prev => {
        const next = sequence.indexOf(prev) + 1
        if (next >= sequence.length) {
          clearInterval(timer)
          return prev
        }
        return sequence[next]
      })
    }, 2200)
    return () => clearInterval(timer)
  }, [submitted])

  return (
    <AppShell active="kanban" breadcrumbs={['Kanban', DEMO_CASE_REF.id, <strong key="s" style={{ color: 'var(--brand-text)' }}>Post-call</strong>]} dense>
      <MiniCaseStrip />
      <div style={{ padding: '16px 24px', maxWidth: 1100, margin: '0 auto' }}>
        <div style={{ marginBottom: 16 }}><JourneyStepper activeId="call" /></div>
        <div className="card" style={{ padding: 24, borderLeft: '3px solid var(--brand-orange)' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 4 }}>
            {/* §12 inline numbering dropped 2026-05-19 per Mohan */}
            <h2 className="ty-h1" style={{ margin: 0, fontSize: 20 }}>Post customer call · attach recording</h2>
          </div>
          <div className="ty-caption" style={{ marginBottom: 20 }}>Customer call complete. Paste the TelephonyProvider S3 recording URL — backend fetches, transcribes, and paraphrases.</div>

          <div className="field-label">TelephonyProvider S3 URL</div>
          <div style={{ position: 'relative' }}>
            <input value={url} onChange={e => setUrl(e.target.value)} disabled={submitted} style={{ width: '100%', height: 44, padding: '0 110px 0 40px', border: `1px solid ${submitted ? 'var(--brand-green)' : 'var(--brand-border)'}`, borderRadius: 10, background: submitted ? 'var(--brand-green-15)' : '#fff', font: '500 13px/1 var(--font-mono)', color: 'var(--brand-text)', opacity: submitted ? 0.85 : 1 }} />
            <Icon name="clipboard-paste" size={16} style={{ position: 'absolute', left: 14, top: 14, color: 'var(--brand-text-soft)' }} />
            {submitted
              ? <span style={{ position: 'absolute', right: 12, top: 11, height: 22, padding: '0 8px', background: 'var(--brand-green)', color: '#fff', borderRadius: 999, display: 'flex', alignItems: 'center', gap: 4, font: '700 10px/1 var(--font)', textTransform: 'uppercase' }}><Icon name="check" size={11} stroke={3} /> Valid</span>
              : <span className="ty-caption tnum" style={{ position: 'absolute', right: 14, top: 14, color: 'var(--brand-text-soft)' }}>regex · *.mp3</span>}
          </div>

          <div style={{ marginTop: 14, display: 'flex', gap: 8 }}>
            <button className="btn btn--primary" onClick={() => { setSubmitted(true); setPhase('fetching') }} disabled={submitted}><Icon name="send" size={14} /> Attach &amp; transcribe</button>
            <button className="btn btn--ghost" disabled={!submitted || phase === 'done'} onClick={() => { setSubmitted(false); setPhase('idle') }}>Cancel</button>
          </div>

          {submitted && (
            <div style={{ marginTop: 24, padding: 16, background: 'var(--brand-bg-softer)', borderRadius: 10, border: '1px solid var(--brand-border-soft)' }}>
              <div className="field-label" style={{ marginBottom: 12 }}>Pipeline</div>
              <PipelineStep icon="download"  label="Fetching audio"  detail="3m42s · 3.6 MB · ap-south-1"              state={phaseFor(phase, 'fetching')} />
              <PipelineStep icon="mic"       label="Transcribing"    detail="en-IN + kn-IN · speaker-diarised"          state={phaseFor(phase, 'transcribing')} />
              <PipelineStep icon="sparkles"  label="Paraphrasing"    detail="claude-sonnet-4.6 · 6-card synthesis"      state={phaseFor(phase, 'paraphrasing')} last />
            </div>
          )}

          {phase === 'done' && (
            <div style={{ marginTop: 16, padding: 14, background: 'var(--brand-green-15)', border: '1px solid var(--brand-green)', borderRadius: 10, display: 'flex', gap: 12, alignItems: 'flex-start' }}>
              <Icon name="check-circle" size={20} style={{ color: 'var(--brand-green)' }} />
              <div style={{ flex: 1 }}>
                <div className="ty-micro" style={{ color: 'var(--brand-green-deep)' }}>Pipeline complete</div>
                <div className="ty-body" style={{ marginTop: 4 }}>Transcript attached. Investigation revealed below.</div>
              </div>
              <button className="btn btn--green btn--sm">Continue to Investigation <Icon name="arrow-right" size={12} /></button>
            </div>
          )}
        </div>
      </div>
    </AppShell>
  )
}

/* ════════════════════════════════════════
   S4 — Investigation
════════════════════════════════════════ */

export function S4Investigation({ confidence = 'high' }: { confidence?: string }) {
  const [editing, setEditing] = useState<string | null>(null)
  // 2026-05-16 fixture-rip pass-3 — default empty; investigator types fresh.
  // Hardcoded "Ravi Kumar (E-1234)" template was leaking across every real case.
  const [notes, setNotes] = useState('')
  const [promises, setPromises] = useState([
    { id: 'p1', text: 'Refund of ₹420',                   category: 'refund',      sla: 'Same day' },
    { id: 'p2', text: 'Replacement sample collection',     category: 'replacement', sla: '48 hours' },
    { id: 'p3', text: 'Senior HMO call-back',              category: 'callback',    sla: '24 hours' },
  ])

  const cards = LLM_CARDS[confidence] ?? LLM_CARDS.high

  return (
    <AppShell active="kanban" breadcrumbs={['Kanban', DEMO_CASE_REF.id, <strong key="s" style={{ color: 'var(--brand-text)' }}>Investigation</strong>]} dense>
      <MiniCaseStrip extra="call 3m42s · 14m ago" />
      <div style={{ padding: '16px 24px 48px', maxWidth: 1232, margin: '0 auto' }}>
        <div style={{ marginBottom: 16 }}><JourneyStepper activeId="investigate" /></div>

        {/* §13a LLM Understanding */}
        <section className="card" style={{ padding: 20, marginBottom: 16, borderLeft: '3px solid var(--brand-orange)' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 14, flexWrap: 'wrap' }}>
            {/* §13a inline numbering dropped 2026-05-19 */}
            <Icon name="sparkles" size={16} style={{ color: 'var(--brand-orange)' }} />
            <h2 className="ty-h1" style={{ margin: 0, fontSize: 18 }}>LLM understanding</h2>
            <span className="chip chip--amber">Model draft · verify</span>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 12 }}>
            {cards.map(card => {
              const isEditing = editing === card.key
              return (
                <div key={card.key} style={{ background: '#fff', border: `1px solid ${isEditing ? 'var(--brand-orange)' : 'var(--brand-border)'}`, borderRadius: 10, padding: 14, boxShadow: isEditing ? 'var(--sh-ring-orange)' : 'none', transition: 'all .15s', display: 'flex', flexDirection: 'column', gap: 10, minHeight: 116 }}>
                  <div className="hstack" style={{ alignItems: 'flex-start' }}>
                    <div style={{ flex: 1 }}>
                      <div className="ty-micro" style={{ color: 'var(--brand-text-soft)' }}>{card.label}</div>
                      {isEditing
                        ? <input defaultValue={card.value} autoFocus onBlur={() => setEditing(null)} onKeyDown={e => e.key === 'Enter' && setEditing(null)} style={{ width: '100%', marginTop: 4, padding: '4px 8px', border: '1px solid var(--brand-orange)', borderRadius: 6, font: '600 15px var(--font)' }} />
                        : <div style={{ font: '700 16px/1.3 var(--font)', marginTop: 4 }}>{card.value}</div>}
                    </div>
                    <PencilBtn onClick={() => setEditing(isEditing ? null : card.key)} />
                  </div>
                </div>
              )
            })}
          </div>
        </section>

        {/* §13b Transcript */}
        <section className="card" style={{ padding: 20, marginBottom: 16 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 14 }}>
            {/* §13b inline numbering dropped 2026-05-19 */}
            <Icon name="volume-2" size={16} style={{ color: 'var(--brand-text-muted)' }} />
            <h3 className="ty-h2" style={{ margin: 0 }}>Transcript</h3>
            <span className="ty-caption">3m 42s · en-IN + kn-IN</span>
            <div className="spacer" />
            <span className="chip chip--outline" style={{ height: 22 }}>Edited · 1 line</span>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, padding: 12, borderRadius: 10, background: 'var(--brand-bg-softer)', border: '1px solid var(--brand-border-soft)', marginBottom: 14 }}>
            <button style={{ width: 36, height: 36, borderRadius: 999, background: 'var(--brand-orange)', color: '#fff', border: 0, display: 'grid', placeItems: 'center' }}><Icon name="play" size={14} /></button>
            <div className="ty-mono tnum" style={{ font: '600 12px var(--font-mono)' }}>01:18</div>
            <div style={{ flex: 1, height: 6, background: 'var(--brand-border)', borderRadius: 999, position: 'relative', overflow: 'hidden' }}>
              <div style={{ position: 'absolute', inset: 0, width: '34%', background: 'var(--brand-orange)', borderRadius: 999 }} />
            </div>
            <div className="ty-mono tnum" style={{ font: '600 12px var(--font-mono)', color: 'var(--brand-text-soft)' }}>03:42</div>
            <button className="btn btn--ghost btn--sm" style={{ padding: '0 8px' }}>1.0×</button>
          </div>
          <div style={{ background: 'var(--brand-bg-softer)', border: '1px solid var(--brand-border-soft)', borderRadius: 10, padding: '10px 14px', maxHeight: 240, overflowY: 'auto' }}>
            {TRANSCRIPT.map((line, i) => (
              <div key={i} style={{ display: 'flex', gap: 12, padding: '8px 0', borderBottom: i < TRANSCRIPT.length - 1 ? '1px dashed var(--brand-border-soft)' : 'none' }}>
                <span className="ty-mono tnum" style={{ font: '500 11px var(--font-mono)', color: 'var(--brand-text-disabled)', minWidth: 42, paddingTop: 2 }}>{line.t}</span>
                <span style={{ font: '700 11px/1.5 var(--font)', letterSpacing: '.04em', textTransform: 'uppercase', color: line.who === 'customer' ? 'var(--brand-green-deep)' : 'var(--brand-orange-deep)', minWidth: 70, paddingTop: 2 }}>{line.who}</span>
                <span className="ty-body" style={{ flex: 1 }}>{line.text}{line.edited && <span className="chip chip--amber" style={{ marginLeft: 8, height: 16, fontSize: 9, padding: '0 6px' }}>EDITED</span>}</span>
              </div>
            ))}
          </div>
        </section>

        {/* §13c Note */}
        <section className="card" style={{ padding: 20, marginBottom: 16 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 12 }}>
            {/* §13c inline numbering dropped 2026-05-19 */}
            <Icon name="edit-3" size={16} style={{ color: 'var(--brand-text-muted)' }} />
            <h3 className="ty-h2" style={{ margin: 0 }}>Investigation note</h3>
            <div className="spacer" />
            <span className="ty-caption" style={{ display: 'flex', gap: 6, alignItems: 'center' }}><Icon name="shield-check" size={12} /> visible to reviewer + HMO</span>
            <span className="ty-caption tnum" style={{ color: 'var(--brand-text-soft)' }}>{notes.length} chars</span>
          </div>
          <textarea value={notes} onChange={e => setNotes(e.target.value)} placeholder="What did the customer report? What did the transcript reveal? What's your recommendation?" style={{ width: '100%', minHeight: 120, border: '1px solid var(--brand-border)', borderRadius: 10, padding: '12px 14px', font: '400 14px/1.6 var(--font)', color: 'var(--brand-text)', resize: 'vertical' }} />
          <div className="ty-caption" style={{ marginTop: 6, color: 'var(--brand-green-deep)', display: 'flex', gap: 6, alignItems: 'center' }}>
            <Icon name="check" size={11} stroke={2.5} /> Saved just now · auto-save every 800 ms
          </div>
        </section>

        {/* §13d Promises */}
        <section className="card" style={{ padding: 20, marginBottom: 16 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 12 }}>
            {/* §13d inline numbering dropped 2026-05-19 */}
            <Icon name="list-checks" size={16} style={{ color: 'var(--brand-text-muted)' }} />
            <h3 className="ty-h2" style={{ margin: 0 }}>Customer promise</h3>
            <span className="ty-caption">{promises.length} items</span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {promises.map(p => (
              <div key={p.id} style={{ display: 'grid', gridTemplateColumns: '1fr 160px 130px 32px', gap: 12, alignItems: 'center', padding: '10px 14px', borderRadius: 10, background: 'var(--brand-bg-softer)', border: '1px solid var(--brand-border-soft)' }}>
                <div className="hstack" style={{ gap: 8 }}><span style={{ width: 6, height: 6, borderRadius: 999, background: 'var(--brand-orange)' }} /><span className="ty-body" style={{ fontWeight: 500 }}>{p.text}</span></div>
                <span className="chip chip--outline">{p.category}</span>
                <span className="ty-caption tnum" style={{ color: 'var(--brand-text-muted)', display: 'flex', gap: 6, alignItems: 'center' }}><Icon name="clock" size={11} /> SLA · {p.sla}</span>
                <button className="btn btn--ghost btn--sm" style={{ padding: 0, width: 28, justifyContent: 'center' }} onClick={() => setPromises(prev => prev.filter(x => x.id !== p.id))}><Icon name="x" size={13} /></button>
              </div>
            ))}
          </div>
          <button className="btn btn--ghost btn--sm" style={{ marginTop: 10 }}><Icon name="plus" size={13} /> Add promise item</button>
        </section>

        <div className="hstack" style={{ marginTop: 24, justifyContent: 'flex-end', gap: 8 }}>
          <button className="btn btn--ghost"><Icon name="arrow-left" size={14} /> Back to call</button>
          <button className="btn btn--primary btn--lg">Continue to verdict <Icon name="arrow-right" size={14} /></button>
        </div>
      </div>
    </AppShell>
  )
}

/* ════════════════════════════════════════
   S5 — Verdict & close (§14 — wired to /finalize-verdict)
════════════════════════════════════════ */

// Locked enums — mirror src/services/voc_complaints_api/schemas_mutations.py
// (ALLOWED_CLARITY_VALUES + ALLOWED_PENALTY_TYPES). The backend re-validates,
// so this is the UI fail-fast surface — keep in sync with mig 102 NOT NULL.
// VerdictClarity is type-only — no runtime iteration needed in this file, so
// no const-array companion (kept as a literal union to avoid dead-code lint).
type VerdictClarity = 'clear' | 'unclear'

const VERDICT_PENALTY_TYPES = ['Integrity', 'Attitude', 'Fatal', 'Non-Fatal'] as const
type VerdictPenaltyType = typeof VERDICT_PENALTY_TYPES[number]

interface FinalizeVerdictRequest {
  clarity: VerdictClarity
  verdict_summary: string
  penalty_type: VerdictPenaltyType | null
  penalty_amount_inr: number | null
  penalty_points: number | null
  evidence_excerpt: string | null
}

interface FinalizeVerdictResponse {
  voc_case_id: number
  clarity_verdict: string | null
  capa_handoff_id: string | null
  capa_handoff_at: string | null
  capa_summary: string | null
  pipeline_status: string
}

/** Verdict form. Maps UI fields → /finalize-verdict payload; CAPA export is
 * handled separately by the same-page CAPA bridge. */
export function S5Resolve({ vocCaseId, inline = false, onSaved }: {
  vocCaseId?: number
  inline?: boolean
  onSaved?: (result: FinalizeVerdictResponse, payload: FinalizeVerdictRequest) => void
} = {}) {
  const { email, canMutate } = useTier()
  // 2026-05-19 inline=true — S2 case page embeds the verdict form as §14
  // (one-long-scroll doctrine). Inline mode skips the AppShell wrapper,
  // MiniCaseStrip, JourneyStepper, and summary cells (S2 already shows
  // case header + stepper + signals); renders just the success/error banners
  // + the dark-hero verdict form.
  // Live data — when vocCaseId is real, fetch /full so the summary cells +
  // dark hero (FieldSpecialist name, ID, hub, category, prior CAPAs) reflect the
  // actual case instead of hardcoded fixture strings.
  // 2026-05-16 fixture-rip pass-3 — removed `[ANANYA K]` / `Ravi Kumar` /
  // `E-1234` / `BLR Hub-2` / `Multi-prick` literal leakage from this screen.
  const fullUrl = vocCaseId ? `/voc-complaints/v1/voc/case/${vocCaseId}/full` : null
  const fullReq = useApi<CasePanel>(fullUrl)
  const livePanel = fullReq.data

  // Form state — keyed off vocCaseId via React's key prop at render-time so
  // the parent can force a remount when the case changes (no stale closure).
  // All defaults are EMPTY — the investigator types fresh on every real case.
  const [clarity, setClarity] = useState<VerdictClarity>('clear')
  const [verdictSummary, setVerdictSummary] = useState<string>('')
  const [penaltyType, setPenaltyType] = useState<VerdictPenaltyType | ''>('')
  const [penaltyAmountInr, setPenaltyAmountInr] = useState<string>('')
  const [penaltyPoints, setPenaltyPoints] = useState<string>('')
  const [evidenceExcerpt, setEvidenceExcerpt] = useState<string>('')

  // Submit lifecycle: idle → submitting → success | error.
  const [submitting, setSubmitting] = useState(false)
  const [success, setSuccess] = useState<FinalizeVerdictResponse | null>(null)
  const [error, setError] = useState<{ status: number | null; message: string; fieldErrors?: Record<string, string> } | null>(null)

  // Per-field validation (mirrors backend Pydantic constraints).
  function validate(): Record<string, string> {
    const errs: Record<string, string> = {}
    if (!verdictSummary.trim()) errs.verdict_summary = 'Required: 1-2 line summary'
    if (verdictSummary.length > 4000) errs.verdict_summary = 'Too long (max 4000 chars)'
    if (penaltyType && !VERDICT_PENALTY_TYPES.includes(penaltyType)) {
      errs.penalty_type = `Must be one of ${VERDICT_PENALTY_TYPES.join(', ')}`
    }
    if (penaltyAmountInr) {
      const n = Number(penaltyAmountInr)
      if (!Number.isInteger(n) || n < 0 || n > 1_000_000) {
        errs.penalty_amount_inr = 'Must be integer 0-1,000,000'
      }
    }
    if (penaltyPoints) {
      const n = Number(penaltyPoints)
      if (!Number.isInteger(n) || n < 0 || n > 1000) {
        errs.penalty_points = 'Must be integer 0-1000'
      }
    }
    if (evidenceExcerpt && evidenceExcerpt.length > 4000) {
      errs.evidence_excerpt = 'Too long (max 4000 chars)'
    }
    return errs
  }

  async function handleSubmit() {
    // Per stress-test Q1: debounce double-click — submitting flag is the lock.
    if (submitting) return
    if (!canMutate || !email) {
      setError({ status: 403, message: 'Read-only account. A VoC agent or admin must save the verdict.' })
      return
    }

    const fieldErrors = validate()
    if (Object.keys(fieldErrors).length > 0) {
      setError({ status: 422, message: 'Please fix the highlighted fields.', fieldErrors })
      return
    }

    // No vocCaseId → standalone preview screen, don't POST. Backend would 404.
    if (!vocCaseId) {
      setError({
        status: null,
        message: 'No case selected — preview mode. Open this screen from a real case to enable submit.',
      })
      return
    }

    setSubmitting(true)
    setError(null)

    const payload: FinalizeVerdictRequest = {
      clarity,
      verdict_summary: verdictSummary.trim(),
      penalty_type: penaltyType || null,
      penalty_amount_inr: penaltyAmountInr ? Number(penaltyAmountInr) : null,
      penalty_points: penaltyPoints ? Number(penaltyPoints) : null,
      evidence_excerpt: evidenceExcerpt.trim() || null,
    }

    try {
      const res = await apiPost<FinalizeVerdictRequest, FinalizeVerdictResponse>(
        `/voc-complaints/v1/voc/case/${vocCaseId}/finalize-verdict`,
        payload,
        { actorEmail: email },
      )
      setSuccess(res)
      onSaved?.(res, payload)
    } catch (e) {
      if (e instanceof ApiPostError) {
        // 422 → field errors; 403 → tier upgrade; 409 → state-machine block; 5xx → retryable.
        if (e.status === 422) {
          setError({ status: 422, message: `Validation failed: ${e.message}` })
        } else if (e.status === 403) {
          setError({ status: 403, message: 'You do not have permission to issue a verdict. Ask an admin to upgrade your tier to voc_agent.' })
        } else if (e.status === 409) {
          setError({ status: 409, message: `Case cannot be finalized in its current state: ${e.message}` })
        } else if (e.status >= 500) {
          setError({ status: e.status, message: `Server error (${e.status}). Try again — the row will not double-enqueue.` })
        } else {
          setError({ status: e.status, message: e.message })
        }
      } else {
        setError({ status: null, message: `Network error: ${e instanceof Error ? e.message : String(e)}` })
      }
    } finally {
      setSubmitting(false)
    }
  }

  // 2026-05-19 inline=true — S2 case page embeds the verdict form as §14
  // (one-long-scroll doctrine). Inline mode skips: AppShell wrapper, breadcrumbs,
  // MiniCaseStrip, JourneyStepper, summary cells (S2 already shows case header
  // + stepper + signals). Renders only the banners + dark-hero verdict form.
  const Wrap = inline
    ? ({ children }: { children: React.ReactNode }) => <>{children}</>
    : ({ children }: { children: React.ReactNode }) => (
        <AppShell active="kanban" breadcrumbs={[vocCaseId ? `VOC-${vocCaseId}` : DEMO_CASE_REF.id, <strong key="s" style={{ color: 'var(--brand-text)' }}>Verdict</strong>]} dense>
          <MiniCaseStrip extra="investigation complete" />
          <div style={{ padding: '16px 24px 48px', maxWidth: 1100, margin: '0 auto' }}>
            {children}
          </div>
        </AppShell>
      )
  return (
    <Wrap>
      {!inline && (
        <div style={{ marginBottom: 16 }}><JourneyStepper activeId="resolve" /></div>
      )}

      {!inline && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 12, marginBottom: 20 }}>
          {(() => {
            const npsScore = livePanel?.case?.nps_score
            const city = livePanel?.case?.city ?? '—'
            const specialistName = livePanel?.specialist_360?.identity?.name_canonical ?? null
            const empId = livePanel?.specialist_360?.identity?.emp_id ?? null
            const vocCategory = livePanel?.case?.voc_category ?? null
            const cells = [
              {
                label: 'Customer',
                value: '[CUSTOMER]',
                sub: npsScore != null ? `NPS ${npsScore} · ${city}` : city !== '—' ? city : 'PII masked',
                tone: '',
              },
              {
                label: 'FieldSpecialist',
                value: specialistName ?? (fullReq.loading ? 'Loading…' : '—'),
                sub: empId ? `${empId}` : (specialistName ? '' : 'FieldSpecialist not yet linked'),
                tone: '',
              },
              {
                label: 'Verdict (LLM)',
                value: vocCategory ?? (fullReq.loading ? 'Loading…' : '—'),
                sub: vocCategory ? 'Auto-classified · adjust below' : 'Awaiting classification',
                tone: 'orange',
              },
              {
                label: 'Prior CAPAs',
                value: '—',
                sub: 'Tracked in CAPA Wizard',
                tone: '',
              },
            ]
            return cells.map(c => (
              <div key={c.label} className="card" style={{ padding: '12px 14px' }}>
                <div className="ty-micro" style={{ color: 'var(--brand-text-soft)' }}>{c.label}</div>
                <div style={{ font: '700 17px/1.3 var(--font)', color: c.tone === 'red' ? 'var(--sla-red)' : c.tone === 'orange' ? 'var(--brand-orange-deep)' : 'var(--brand-text)', marginTop: 4 }}>{c.value}</div>
                <div className="ty-caption" style={{ marginTop: 2 }}>{c.sub}</div>
              </div>
            ))
          })()}
        </div>
      )}

        {/* Post-submit success banner — replaces the form to prevent double-submit. */}
        {success && (
          <div role="status" aria-live="polite" style={{ padding: 20, marginBottom: 20, borderRadius: 14, background: 'var(--brand-green-15)', border: '1px solid var(--brand-green-30)', display: 'flex', gap: 12, alignItems: 'flex-start' }}>
            <Icon name="check-circle" size={20} style={{ color: 'var(--brand-green)', flexShrink: 0, marginTop: 2 }} />
            <div style={{ flex: 1 }}>
              <div style={{ font: '700 14px/1.3 var(--font)', color: 'var(--brand-green-deep, #0E7250)' }}>Verdict saved</div>
              <div className="ty-body" style={{ marginTop: 4 }}>
                Case <code style={{ font: '500 12px var(--font-mono)' }}>VOC-{success.voc_case_id}</code> verdict is recorded.
              </div>
              <div className="ty-caption" style={{ marginTop: 4, color: 'var(--brand-text-muted)' }}>
                Case state: <strong>{success.pipeline_status}</strong> · CAPA routing status appears below after the case reloads.
              </div>
            </div>
            <span className="chip chip--green" style={{ flexShrink: 0 }}>Saved</span>
          </div>
        )}

        {/* Top-level error banner for 403/409/5xx — keeps the form visible so the
            associate can retry without re-entering everything. */}
        {error && !error.fieldErrors && (
          <ErrorBanner
            size="full"
            message={error.status === 403 ? 'Insufficient permissions' : error.status === 409 ? 'Case not finalizable yet' : 'Verdict submission failed'}
            detail={error.message}
            onRetry={error.status && error.status >= 500 ? handleSubmit : undefined}
          />
        )}

        {/* Dark hero — hidden after success (replaced by the green banner above). */}
        {!success && (
        <section style={{ padding: 28, borderRadius: 16, background: 'linear-gradient(180deg, #14181D 0%, #0B0D10 100%)', color: '#E8ECF1', border: '1px solid #2F3640', boxShadow: '0 24px 60px rgba(0,0,0,.18)', position: 'relative', overflow: 'hidden' }}>
          <div style={{ position: 'absolute', top: -120, right: -120, width: 400, height: 400, borderRadius: 999, background: 'radial-gradient(circle, rgba(247,148,29,.18) 0%, transparent 60%)', pointerEvents: 'none' }} />

          <div className="hstack" style={{ gap: 10, marginBottom: 6, position: 'relative' }}>
            <span style={{ display: 'inline-flex', gap: 6, alignItems: 'center', padding: '5px 9px', borderRadius: 999, background: 'rgba(247,148,29,.15)', border: '1px solid rgba(247,148,29,.35)', color: '#FFB653', font: '700 10px/1 var(--font)', letterSpacing: '.06em', textTransform: 'uppercase' }}>
              <Icon name="check-circle" size={11} /> Verdict decision
            </span>
            <span className="ty-caption" style={{ color: '#9AA3AE' }}>terminal verdict</span>
          </div>

          <div style={{ position: 'relative', marginBottom: 18 }}>
            {(() => {
              const specialistName = livePanel?.specialist_360?.identity?.name_canonical
              const empId = livePanel?.specialist_360?.identity?.emp_id
              const targetLabel = specialistName
                ? `${specialistName}${empId ? ` (${empId})` : ''}`
                : (fullReq.loading ? 'loading FieldSpecialist…' : 'unassigned FieldSpecialist')
              return (
                <h1 style={{ font: '700 34px/1.2 var(--font)', letterSpacing: '-0.02em', margin: 0, color: '#fff', maxWidth: 720 }}>
                  Save verdict<br />for <span style={{ color: '#F7941D' }}>{targetLabel}</span>
                </h1>
              )
            })()}
            <p style={{ font: '400 15px/1.6 var(--font)', color: '#B7BFC9', marginTop: 14, maxWidth: 680 }}>
              Pick the penalty tier, write a 1-2 line verdict summary, and (optionally) cite 1-3 representative quotes. The standard CAPA playbook is investigator-defined — there is no fixed recommendation.
            </p>
          </div>

          {/* Verdict summary — investigator-locked 1-2 line summary (required) */}
          <div style={{ position: 'relative', marginBottom: 16 }}>
            <label htmlFor="vp-verdict-summary" style={{ display: 'block', font: '600 11px/1 var(--font)', color: '#9AA3AE', letterSpacing: '.08em', textTransform: 'uppercase', marginBottom: 6 }}>
              Verdict summary <span style={{ color: '#FFB653' }}>*</span>
            </label>
            <textarea
              id="vp-verdict-summary"
              value={verdictSummary}
              onChange={e => setVerdictSummary(e.target.value)}
              maxLength={4000}
              aria-required="true"
              aria-invalid={!!error?.fieldErrors?.verdict_summary}
              aria-describedby={error?.fieldErrors?.verdict_summary ? 'vp-verdict-summary-err' : undefined}
              rows={2}
              style={{ width: '100%', padding: '10px 12px', borderRadius: 8, background: 'rgba(255,255,255,.04)', border: `1px solid ${error?.fieldErrors?.verdict_summary ? '#F58A80' : 'rgba(255,255,255,.16)'}`, color: '#E8ECF1', font: '400 13px/1.5 var(--font)', resize: 'vertical' }}
            />
            {error?.fieldErrors?.verdict_summary && (
              <div id="vp-verdict-summary-err" role="alert" style={{ font: '500 11px/1.4 var(--font)', color: '#FFB1AD', marginTop: 4 }}>
                {error.fieldErrors.verdict_summary}
              </div>
            )}
          </div>

          {/* Penalty triple — type / amount / points */}
          <div style={{ position: 'relative', marginBottom: 16, display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: 10 }}>
            <div>
              <label htmlFor="vp-penalty-type" style={{ display: 'block', font: '600 11px/1 var(--font)', color: '#9AA3AE', letterSpacing: '.08em', textTransform: 'uppercase', marginBottom: 6 }}>
                Penalty tier
              </label>
              <select
                id="vp-penalty-type"
                value={penaltyType}
                onChange={e => setPenaltyType(e.target.value as VerdictPenaltyType | '')}
                aria-invalid={!!error?.fieldErrors?.penalty_type}
                aria-describedby={error?.fieldErrors?.penalty_type ? 'verdict-field-errors' : undefined}
                style={{ width: '100%', padding: '10px 12px', borderRadius: 8, background: 'rgba(255,255,255,.04)', border: `1px solid ${error?.fieldErrors?.penalty_type ? '#F58A80' : 'rgba(255,255,255,.16)'}`, color: '#E8ECF1', font: '400 13px var(--font)' }}
              >
                <option value="" style={{ color: '#000' }}>— not classified —</option>
                {VERDICT_PENALTY_TYPES.map(t => (
                  <option key={t} value={t} style={{ color: '#000' }}>{t}</option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="vp-penalty-amount" style={{ display: 'block', font: '600 11px/1 var(--font)', color: '#9AA3AE', letterSpacing: '.08em', textTransform: 'uppercase', marginBottom: 6 }}>
                Amount (₹)
              </label>
              <input
                id="vp-penalty-amount"
                type="number"
                min={0}
                max={1_000_000}
                step={50}
                value={penaltyAmountInr}
                onChange={e => setPenaltyAmountInr(e.target.value)}
                aria-invalid={!!error?.fieldErrors?.penalty_amount_inr}
                aria-describedby={error?.fieldErrors?.penalty_amount_inr ? 'verdict-field-errors' : undefined}
                style={{ width: '100%', padding: '10px 12px', borderRadius: 8, background: 'rgba(255,255,255,.04)', border: `1px solid ${error?.fieldErrors?.penalty_amount_inr ? '#F58A80' : 'rgba(255,255,255,.16)'}`, color: '#E8ECF1', font: '400 13px var(--font-mono)' }}
              />
            </div>
            <div>
              <label htmlFor="vp-penalty-points" style={{ display: 'block', font: '600 11px/1 var(--font)', color: '#9AA3AE', letterSpacing: '.08em', textTransform: 'uppercase', marginBottom: 6 }}>
                Points
              </label>
              <input
                id="vp-penalty-points"
                type="number"
                min={0}
                max={1000}
                step={1}
                value={penaltyPoints}
                onChange={e => setPenaltyPoints(e.target.value)}
                aria-invalid={!!error?.fieldErrors?.penalty_points}
                aria-describedby={error?.fieldErrors?.penalty_points ? 'verdict-field-errors' : undefined}
                style={{ width: '100%', padding: '10px 12px', borderRadius: 8, background: 'rgba(255,255,255,.04)', border: `1px solid ${error?.fieldErrors?.penalty_points ? '#F58A80' : 'rgba(255,255,255,.16)'}`, color: '#E8ECF1', font: '400 13px var(--font-mono)' }}
              />
            </div>
          </div>

          {/* Evidence excerpt — 1-3 representative quotes */}
          <div style={{ position: 'relative', marginBottom: 18 }}>
            <label htmlFor="vp-evidence" style={{ display: 'block', font: '600 11px/1 var(--font)', color: '#9AA3AE', letterSpacing: '.08em', textTransform: 'uppercase', marginBottom: 6 }}>
              Evidence excerpt
            </label>
            <textarea
              id="vp-evidence"
              value={evidenceExcerpt}
              onChange={e => setEvidenceExcerpt(e.target.value)}
              maxLength={4000}
              aria-invalid={!!error?.fieldErrors?.evidence_excerpt}
              rows={2}
              placeholder="1-3 representative quotes from the investigation synthesis…"
              aria-describedby={error?.fieldErrors?.evidence_excerpt ? 'verdict-field-errors' : undefined}
              style={{ width: '100%', padding: '10px 12px', borderRadius: 8, background: 'rgba(255,255,255,.04)', border: '1px solid rgba(255,255,255,.16)', color: '#E8ECF1', font: '400 13px/1.5 var(--font)', resize: 'vertical' }}
            />
          </div>

          {/* Clarity radio */}
          <div style={{ position: 'relative', marginBottom: 20 }}>
            <div style={{ font: '600 12px/1 var(--font)', color: '#9AA3AE', letterSpacing: '.08em', textTransform: 'uppercase', marginBottom: 10 }}>How confident are you in the verdict?</div>
            <div role="radiogroup" aria-label="Verdict confidence" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
              {[
                { id: 'clear' as const,   icon: 'check-circle', title: 'Clear',   sub: 'Ready for standard CAPA export', accent: '#17A578', disabled: false },
                { id: 'unclear' as const, icon: 'help-circle',  title: 'Unclear', sub: 'Capture a root-cause seed in the CAPA bridge', accent: '#9AA3AE', disabled: false  },
              ].map(opt => (
                <button key={opt.id} type="button" onClick={() => setClarity(opt.id)} disabled={opt.disabled} aria-pressed={clarity === opt.id} style={{ textAlign: 'left', padding: '14px 16px', borderRadius: 12, background: clarity === opt.id ? 'rgba(255,255,255,.06)' : 'transparent', border: `1px solid ${clarity === opt.id ? opt.accent : 'rgba(255,255,255,.1)'}`, color: opt.disabled ? '#5C6470' : '#E8ECF1', cursor: opt.disabled ? 'not-allowed' : 'pointer', display: 'flex', gap: 12, alignItems: 'flex-start', opacity: opt.disabled ? 0.6 : 1 }}>
                  <div style={{ width: 18, height: 18, borderRadius: 999, border: `2px solid ${clarity === opt.id ? opt.accent : 'rgba(255,255,255,.2)'}`, background: clarity === opt.id ? opt.accent : 'transparent', flexShrink: 0, marginTop: 2, display: 'grid', placeItems: 'center' }}>
                    {clarity === opt.id && <span style={{ width: 6, height: 6, borderRadius: 999, background: '#fff' }} />}
                  </div>
                  <div>
                    <div className="hstack" style={{ gap: 6 }}><Icon name={opt.icon} size={14} style={{ color: clarity === opt.id ? opt.accent : '#9AA3AE' }} /><span style={{ font: '600 14px/1 var(--font)' }}>{opt.title}</span></div>
                    <div className="ty-caption" style={{ color: opt.disabled ? '#5C6470' : '#9AA3AE', marginTop: 4 }}>{opt.sub}</div>
                  </div>
                </button>
              ))}
            </div>
            {clarity === 'unclear' && (
              <div role="status" style={{ marginTop: 10, padding: '10px 12px', borderRadius: 8, background: 'rgba(255,177,83,.08)', border: '1px solid rgba(255,177,83,.25)', color: '#FFD9A1', font: '500 12px/1.5 var(--font)' }}>
                <Icon name="info" size={12} /> Save this verdict, then record the working root cause and evidence in the CAPA bridge.
              </div>
            )}
          </div>

          {/* CAPA bridge preview */}
          <div style={{ position: 'relative', padding: '12px 14px', borderRadius: 10, background: 'rgba(247,148,29,.08)', border: '1px solid rgba(247,148,29,.25)', display: 'flex', gap: 10, alignItems: 'flex-start', marginBottom: 18 }}>
            <Icon name="alert-octagon" size={16} style={{ color: '#FFB653', marginTop: 2 }} />
            <div style={{ flex: 1 }}>
              <div style={{ font: '700 11px/1 var(--font)', color: '#FFB653', letterSpacing: '.06em', textTransform: 'uppercase', marginBottom: 4 }}>Verdict first · CAPA bridge next</div>
              <div className="ty-body" style={{ color: '#E8ECF1' }}>Saving records the verdict. Review the prefilled CAPA context below, then export manually when the bridge is enabled.</div>
            </div>
          </div>

          {/* Action row */}
          <div className="hstack" style={{ gap: 10, position: 'relative', justifyContent: 'flex-end', flexWrap: 'wrap' }}>
            <button
              type="button"
              onClick={handleSubmit}
              disabled={submitting || !canMutate || !email}
              aria-busy={submitting}
              aria-disabled={submitting || !canMutate || !email}
              aria-label="Save verdict"
              className="btn btn--primary btn--lg"
            >
              <Icon name={submitting ? 'refresh-cw' : 'check-circle'} size={14} />
              {submitting ? ' Saving…' : ' Save verdict '}
              <Icon name="arrow-right" size={14} />
            </button>
          </div>

          {/* Field errors block — only shown when validate() found issues */}
          {error?.fieldErrors && Object.keys(error.fieldErrors).length > 0 && (
            <div id="verdict-field-errors" role="alert" style={{ marginTop: 14, padding: '10px 12px', borderRadius: 8, background: 'rgba(245,138,128,.10)', border: '1px solid rgba(245,138,128,.32)', color: '#FFB1AD', font: '500 12px/1.5 var(--font)' }}>
              <div style={{ fontWeight: 700, marginBottom: 4 }}>Fix these fields before submitting:</div>
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                {Object.entries(error.fieldErrors).map(([field, msg]) => (
                  <li key={field}><code style={{ font: '500 11px var(--font-mono)' }}>{field}</code>: {msg}</li>
                ))}
              </ul>
            </div>
          )}
        </section>
        )}
    </Wrap>
  )
}

/* ════════════════════════════════════════
   S6 — Customer promise list
════════════════════════════════════════ */

export function S6Promise({ vocCaseId, initialItems, onSaved, inline = false }: {
  vocCaseId?: number
  initialItems?: import('../api/types').CustomerPromiseItem[] | null
  onSaved?: (caseRecord: CasePanel['case']) => void
  inline?: boolean
} = {}) {
  const caseLabel = vocCaseId ? `VOC-${vocCaseId}` : DEMO_CASE_REF.id
  const fullUrl = vocCaseId && initialItems === undefined
    ? `/voc-complaints/v1/voc/case/${vocCaseId}/full`
    : null
  const fullReq = useApi<CasePanel>(fullUrl)
  const hydratedItems = initialItems === undefined
    ? fullReq.data?.case.customer_promise_items
    : initialItems

  const outer: React.CSSProperties = inline
    ? { padding: 0 }
    : { background: 'var(--brand-bg-soft)', minHeight: '100vh', padding: 24 }
  const card: React.CSSProperties = inline
    ? { padding: 0, maxWidth: 'none', margin: 0, background: 'transparent', border: 'none', boxShadow: 'none' }
    : { padding: 22, maxWidth: 980, margin: '0 auto' }

  return (
    <div style={outer}>
      <div className="card" style={card}>
        {!inline && (
        <div className="hstack" style={{ marginBottom: 4 }}>
          <Icon name="list-checks" size={18} style={{ color: 'var(--brand-text-muted)' }} />
          <h2 className="ty-h1" style={{ margin: 0, fontSize: 18 }}>Customer promise · {caseLabel}</h2>
          <span className="chip chip--outline">Live case data</span>
        </div>
        )}
        {fullReq.error && initialItems === undefined && <ErrorBanner size="full" message="Customer promises unavailable" detail={fullReq.error} onRetry={fullReq.retry} />}
        <CustomerPromiseEditor
          vocCaseId={vocCaseId}
          initialItems={hydratedItems}
          onSaved={(caseRecord) => {
            fullReq.retry()
            onSaved?.(caseRecord)
          }}
        />
      </div>
    </div>
  )
}
