import { useCallback, useEffect, useRef, useState } from 'react'
import { apiFetch, apiPost, ApiPostError } from '../../api/client'
import type {
  CapaDepartment,
  CapaExportRequest,
  CapaExportResponse,
  CapaFallbackResponse,
  CapaReadResponse,
  CapaRetryResponse,
  CapaRootCauseDepth,
  CasePanel,
} from '../../api/types'
import { useTier } from '../../lib/tier'
import { fmtIST } from '../../lib/time'
import { ErrorBanner, SkeletonRows } from '../UXStates'
import { Icon } from '../Icon'
import {
  draftFromCase,
  parseEvidenceLinks,
  validateCapaDraft,
  type CapaDraft,
  type CapaVerdictSeed,
} from './capaModel'

const DEPARTMENTS: CapaDepartment[] = ['Logistics', 'Lab', 'Phlebotomy', 'Tech', 'Billing', 'Other']
const DEPTHS: CapaRootCauseDepth[] = ['SURFACE', 'OPERATIONAL', 'SYSTEMIC']
const PHASES = ['IDENTIFY', 'INVESTIGATE', 'FIVE_WHYS', 'ACTIONS', 'VERIFY'] as const
const ACTION_PAGE_SIZE = 25

function absoluteHttpUrl(value?: string | null): string | null {
  if (!value) return null
  try {
    const url = new URL(value)
    return url.protocol === 'http:' || url.protocol === 'https:' ? value : null
  } catch {
    return null
  }
}

type SubmitErrorAction = 'submit' | 'retry' | 'fallback' | 'refresh' | null

function mutationError(error: unknown, fallbackAction: Exclude<SubmitErrorAction, 'refresh' | null>): {
  message: string
  action: SubmitErrorAction
} {
  if (error instanceof ApiPostError) {
    if (error.status === 403) return {
      message: fallbackAction === 'fallback'
        ? 'Read-only account or insufficient Pending CAPA fallback permission.'
        : 'Read-only account or insufficient CAPA export permission.',
      action: null,
    }
    if (error.status === 409) return {
      message: fallbackAction === 'fallback'
        ? `Legacy fallback is unavailable for this case. ${error.message}`
        : `Export intent conflicts with the already-frozen payload. ${error.message}`,
      action: 'refresh',
    }
    if (error.status === 422) return { message: `Export inputs rejected. ${error.message}`, action: null }
    return { message: `CAPA bridge returned ${error.status}. ${error.message}`, action: fallbackAction }
  }
  return { message: error instanceof Error ? error.message : String(error), action: fallbackAction }
}

function statusTone(state: string): string {
  if (state === 'delivered') return 'chip--green'
  if (state === 'dead') return 'chip--red'
  if (state === 'retry') return 'chip--amber'
  return 'chip--outline'
}

function mergeExportResponse(previous: CapaReadResponse | null, response: CapaExportResponse): CapaReadResponse {
  return {
    voc_case_id: response.voc_case_id,
    linked: Boolean(response.link),
    delivery_enabled: response.delivery_enabled,
    delivery_message: response.delivery_message,
    export: response.export,
    link: response.link,
    snapshot: previous?.snapshot ?? null,
    snapshot_stale: previous?.snapshot_stale ?? false,
    snapshot_age_seconds: previous?.snapshot_age_seconds ?? null,
    snapshot_synced_at: previous?.snapshot_synced_at ?? null,
    snapshot_error: previous?.snapshot_error ?? null,
    snapshot_error_at: previous?.snapshot_error_at ?? null,
    fallback_available: false,
    fallback_queued: previous?.fallback_queued ?? false,
  }
}

interface CapaBridgePanelProps {
  vocCaseId?: number
  panel?: CasePanel | null
  recordingUrl?: string | null
  verdictSeed?: CapaVerdictSeed | null
  onLinked?: () => void
}

export function CapaBridgePanel({ vocCaseId, panel, recordingUrl, verdictSeed, onLinked }: CapaBridgePanelProps) {
  const { email, canMutate, isLoading: tierLoading } = useTier()
  const [draft, setDraft] = useState<CapaDraft>(() => draftFromCase(panel, email, verdictSeed))
  const [dirty, setDirty] = useState(false)
  const [readState, setReadState] = useState<CapaReadResponse | null>(null)
  const [readLoading, setReadLoading] = useState(Boolean(vocCaseId))
  const [readError, setReadError] = useState<string | null>(null)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [submitErrorAction, setSubmitErrorAction] = useState<SubmitErrorAction>(null)
  const [validationErrors, setValidationErrors] = useState<string[]>([])
  const [submitting, setSubmitting] = useState(false)
  const [retrying, setRetrying] = useState(false)
  const [fallbackBusy, setFallbackBusy] = useState(false)
  const [visibleActionCount, setVisibleActionCount] = useState(ACTION_PAGE_SIZE)
  const activeRead = useRef<AbortController | null>(null)
  const readGeneration = useRef(0)
  const linkedNotified = useRef(false)

  useEffect(() => {
    setReadState(null)
    setReadError(null)
    setSubmitError(null)
    setSubmitErrorAction(null)
    setValidationErrors([])
    setReadLoading(Boolean(vocCaseId))
    setDirty(false)
    setVisibleActionCount(ACTION_PAGE_SIZE)
    linkedNotified.current = false
  }, [vocCaseId])

  useEffect(() => {
    if (!readState?.linked || linkedNotified.current) return
    linkedNotified.current = true
    onLinked?.()
  }, [onLinked, readState?.linked])

  useEffect(() => {
    if (!dirty && !readState?.export) setDraft(draftFromCase(panel, email, verdictSeed))
  }, [dirty, email, panel, readState?.export, verdictSeed])

  const refresh = useCallback(async (quiet = false) => {
    if (!vocCaseId) return
    const generation = readGeneration.current + 1
    readGeneration.current = generation
    activeRead.current?.abort()
    const controller = new AbortController()
    activeRead.current = controller
    if (!quiet) setReadLoading(true)
    try {
      const response = await apiFetch<CapaReadResponse>(
        `/voc-complaints/v1/voc/case/${vocCaseId}/capa`,
        controller.signal,
      )
      if (generation !== readGeneration.current) return
      setReadState(response)
      setReadError(null)
    } catch (error) {
      if ((error as { name?: string })?.name === 'AbortError') return
      if (generation !== readGeneration.current) return
      setReadError(error instanceof Error ? error.message : String(error))
    } finally {
      if (generation === readGeneration.current) {
        activeRead.current = null
        if (!quiet) setReadLoading(false)
      }
    }
  }, [vocCaseId])

  useEffect(() => {
    void refresh()
    return () => {
      readGeneration.current += 1
      activeRead.current?.abort()
      activeRead.current = null
    }
  }, [refresh])

  useEffect(() => {
    const state = readState?.export?.state
    const shouldPoll = Boolean(
      readState?.linked
      || state === 'pending'
      || state === 'delivering'
      || state === 'retry',
    )
    if (!shouldPoll) return
    let cancelled = false
    let timer: number | undefined
    const pollAfterCompletion = async () => {
      await refresh(true)
      if (!cancelled) timer = window.setTimeout(pollAfterCompletion, 30_000)
    }
    timer = window.setTimeout(pollAfterCompletion, 30_000)
    return () => {
      cancelled = true
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [readState?.export?.state, readState?.linked, refresh])

  function update<K extends keyof CapaDraft>(field: K, value: CapaDraft[K]) {
    setDraft((current) => ({ ...current, [field]: value }))
    setDirty(true)
    setSubmitError(null)
    setSubmitErrorAction(null)
    setValidationErrors([])
  }

  const verdictReady = Boolean(
    panel?.case.clarity_verdict
    && panel.case.capa_summary?.trim(),
  )
  const manualExportReady = readState?.delivery_enabled === true && verdictReady

  async function exportCapa() {
    if (!vocCaseId || !canMutate || !email || !manualExportReady || submitting || readState?.export) return
    const errors = validateCapaDraft(draft)
    if (errors.length) {
      setValidationErrors(errors)
      return
    }
    const evidence = parseEvidenceLinks(draft.evidenceText)
    const payload: CapaExportRequest = {
      department: draft.department,
      is_systemic: draft.isSystemic,
      corrective_action_taken: draft.correctiveActionTaken.trim(),
      preventive_action_proposed: draft.preventiveActionProposed.trim() || null,
      root_cause_draft: draft.rootCauseDraft.trim() || null,
      root_cause_depth: draft.rootCauseDepth || null,
      supporting_evidence_links: evidence.links,
      // No stable, service-readable, audit-safe transcript permalink exists.
      // Recording and explicit evidence links still flow; never invent a URL.
      transcript_url: null,
      recording_url: absoluteHttpUrl(recordingUrl),
      capa_owner_email: draft.ownerEmail.trim().toLowerCase(),
      capa_due_date: draft.dueDate,
      customers_affected: Number(draft.customersAffected),
      monetary_impact: draft.monetaryImpact ? Number(draft.monetaryImpact) : null,
      sla_breaches: draft.slaBreaches.trim(),
      iap_action_applied: draft.iapActionApplied || null,
      penalty_points_applied: draft.penaltyPointsApplied ? Number(draft.penaltyPointsApplied) : null,
      // Compatibility field only. This UI intentionally implements an honest
      // manual two-step; no background/automatic export is claimed.
      auto_export_capa: false,
    }
    setSubmitting(true)
    setSubmitError(null)
    setSubmitErrorAction(null)
    try {
      const response = await apiPost<CapaExportRequest, CapaExportResponse>(
        `/voc-complaints/v1/voc/case/${vocCaseId}/capa-export`,
        payload,
        { actorEmail: email },
      )
      setReadState((current) => mergeExportResponse(current, response))
      setDirty(false)
      void refresh(true)
    } catch (error) {
      // Draft stays in local state on failure: no re-entry before correction/retry.
      const failure = mutationError(error, 'submit')
      setSubmitError(failure.message)
      setSubmitErrorAction(failure.action)
    } finally {
      setSubmitting(false)
    }
  }

  async function retryExport() {
    if (!vocCaseId || !canMutate || !email || retrying) return
    setRetrying(true)
    setSubmitError(null)
    setSubmitErrorAction(null)
    try {
      const response = await apiPost<Record<string, never>, CapaRetryResponse>(
        `/voc-complaints/v1/voc/case/${vocCaseId}/capa-export/retry`,
        {},
        { actorEmail: email },
      )
      setReadState((current) => current ? {
        ...current,
        delivery_enabled: response.delivery_enabled,
        delivery_message: response.delivery_message,
        export: response.export,
      } : current)
      void refresh(true)
    } catch (error) {
      const failure = mutationError(error, 'retry')
      setSubmitError(failure.message)
      setSubmitErrorAction(failure.action)
    } finally {
      setRetrying(false)
    }
  }

  async function queueFallback() {
    if (!vocCaseId || !canMutate || !email || fallbackBusy || !readState?.fallback_available) return
    setFallbackBusy(true)
    setSubmitError(null)
    setSubmitErrorAction(null)
    try {
      await apiPost<Record<string, never>, CapaFallbackResponse>(
        `/voc-complaints/v1/voc/case/${vocCaseId}/capa-fallback`,
        {},
        { actorEmail: email },
      )
      setReadState((current) => current ? {
        ...current,
        fallback_available: false,
        fallback_queued: true,
      } : current)
      void refresh(true)
    } catch (error) {
      const failure = mutationError(error, 'fallback')
      setSubmitError(failure.message)
      setSubmitErrorAction(failure.action)
    } finally {
      setFallbackBusy(false)
    }
  }

  if (!vocCaseId) return <div className="ty-caption">Open a real case to use the CAPA bridge.</div>

  const exportState = readState?.export?.state
  const linked = Boolean(readState?.linked && readState.link)
  const snapshot = readState?.snapshot
  const actionItems = snapshot?.action_items ?? []
  const visibleActions = actionItems.slice(0, visibleActionCount)
  const inputStyle = { width: '100%', marginTop: 5 }
  const correctiveError = validationErrors.find((error) => error.startsWith('Corrective source context'))
  const ownerError = validationErrors.find((error) => error.startsWith('A valid CAPA owner'))
  const dueError = validationErrors.find((error) => error.startsWith('CAPA due date'))
  const rootCauseError = validationErrors.find((error) => error.startsWith('Root-cause seed'))
  const evidenceError = validationErrors.find((error) => error.startsWith('Evidence link'))
  const customersError = validationErrors.find((error) => error.startsWith('Customers affected'))
  const submitErrorRetry = submitErrorAction === 'refresh'
    ? async () => {
        await refresh()
        setSubmitError(null)
        setSubmitErrorAction(null)
      }
    : submitErrorAction === 'retry'
      ? retryExport
      : submitErrorAction === 'fallback'
        ? queueFallback
      : submitErrorAction === 'submit'
        ? exportCapa
        : undefined

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {readLoading && !readState && <SkeletonRows count={3} />}
      {readError && (
        <ErrorBanner size="full" message="CAPA bridge state unavailable" detail={readError} onRetry={() => void refresh()} />
      )}
      {submitError && (
        <ErrorBanner size="full" message="CAPA handoff failed" detail={submitError} onRetry={submitErrorRetry} />
      )}

      {readState?.export && (
        <div role="status" style={{ padding: 14, borderRadius: 10, border: '1px solid var(--brand-border-soft)', background: 'var(--brand-bg-softer)', display: 'flex', gap: 12, alignItems: 'flex-start', flexWrap: 'wrap' }}>
          <Icon name={linked ? 'check-circle' : exportState === 'dead' ? 'alert-triangle' : 'refresh-cw'} size={17} style={{ color: linked ? 'var(--brand-green)' : 'var(--brand-orange-deep)' }} />
          <div style={{ flex: 1 }}>
            <div className="hstack" style={{ gap: 8 }}>
              <strong>{linked ? 'CAPA linked' : exportState === 'dead' ? 'CAPA export stopped' : 'CAPA export queued'}</strong>
              <span className={`chip ${statusTone(exportState ?? '')}`}>{exportState}</span>
            </div>
            <div className="ty-caption" style={{ marginTop: 4 }}>
              {linked ? 'Canonical CAPA link established.' : readState.delivery_message}
            </div>
            {readState.export.last_error && <div className="ty-caption" style={{ color: 'var(--sla-red)', marginTop: 4 }}>{readState.export.last_error}</div>}
            <div className="ty-caption" style={{ marginTop: 4 }}>Attempts: {readState.export.attempts}{readState.export.next_attempt_at ? ` · next ${fmtIST(readState.export.next_attempt_at)}` : ''}</div>
          </div>
          {!linked && <button type="button" className="btn btn--ghost btn--sm" onClick={() => void refresh()}><Icon name="refresh-cw" size={12} /> Refresh</button>}
          {exportState === 'dead' && canMutate && (
            <button type="button" className="btn btn--ghost btn--sm" onClick={retryExport} disabled={retrying} aria-busy={retrying}>{retrying ? 'Retrying…' : 'Retry export'}</button>
          )}
        </div>
      )}

      {!readState?.export && !readLoading && canMutate && !readError && manualExportReady && (
        <div style={{ padding: 16, border: '1px solid var(--brand-border)', borderRadius: 12, background: '#fff' }}>
          <div className="hstack" style={{ gap: 10, marginBottom: 14, flexWrap: 'wrap' }}>
            <Icon name="send" size={16} style={{ color: 'var(--brand-green)' }} />
            <div>
              <div style={{ font: '700 14px/1.3 var(--font)' }}>Manual CAPA export · step 2 of 2</div>
              <div className="ty-caption">Review maximum prefill, then export once. No background export runs from this screen.</div>
            </div>
          </div>

          <label style={{ display: 'flex', gap: 9, alignItems: 'flex-start', padding: 11, borderRadius: 9, background: 'var(--brand-orange-15)', marginBottom: 14 }}>
            <input type="checkbox" checked={draft.isSystemic} onChange={(event) => update('isSystemic', event.target.checked)} disabled={submitting} />
            <span><strong>Systemic pattern</strong><span className="ty-caption" style={{ display: 'block', marginTop: 2 }}>Uses guided review mode downstream.</span></span>
          </label>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 12, marginBottom: 12 }}>
            <label className="ty-caption" htmlFor="capa-department">Department
              <select id="capa-department" value={draft.department} onChange={(event) => update('department', event.target.value as CapaDepartment)} disabled={submitting} style={inputStyle} aria-required="true">
                {DEPARTMENTS.map((department) => <option key={department}>{department}</option>)}
              </select>
            </label>
            <label className="ty-caption" htmlFor="capa-iap-action">IAP action applied
              <select id="capa-iap-action" value={draft.iapActionApplied} onChange={(event) => update('iapActionApplied', event.target.value)} disabled={submitting} style={inputStyle}>
                <option value="">None recorded</option><option>Termination</option><option>BIP</option><option>PIP</option><option value="none">None</option>
              </select>
            </label>
          </div>

          <label className="ty-caption" htmlFor="capa-corrective-action">Corrective action taken · source context
            <textarea id="capa-corrective-action" value={draft.correctiveActionTaken} onChange={(event) => update('correctiveActionTaken', event.target.value)} disabled={submitting} rows={3} maxLength={8000} placeholder="What was already done for this complaint?" style={{ ...inputStyle, resize: 'vertical' }} aria-required="true" aria-invalid={Boolean(correctiveError)} aria-describedby={correctiveError ? 'capa-corrective-error' : undefined} />
            <span style={{ display: 'block', marginTop: 3 }}>Recorded as source context; never converted into a new CAPA action.</span>
            {correctiveError && <span id="capa-corrective-error" role="alert" style={{ display: 'block', color: 'var(--sla-red)', marginTop: 3 }}>{correctiveError}</span>}
          </label>

          <label className="ty-caption" htmlFor="capa-preventive-action" style={{ display: 'block', marginTop: 12 }}>Preventive action proposal
            <textarea id="capa-preventive-action" value={draft.preventiveActionProposed} onChange={(event) => update('preventiveActionProposed', event.target.value)} disabled={submitting} rows={2} maxLength={8000} placeholder="What should prevent recurrence?" style={{ ...inputStyle, resize: 'vertical' }} />
          </label>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 12, marginTop: 12 }}>
            <label className="ty-caption" htmlFor="capa-root-cause">Working root-cause seed
              <textarea id="capa-root-cause" value={draft.rootCauseDraft} onChange={(event) => update('rootCauseDraft', event.target.value)} disabled={submitting} rows={2} maxLength={500} placeholder="Hypothesis only; deeper analysis happens downstream." style={{ ...inputStyle, resize: 'vertical' }} aria-invalid={Boolean(rootCauseError)} aria-describedby={rootCauseError ? 'capa-root-cause-error' : undefined} />
              {rootCauseError && <span id="capa-root-cause-error" role="alert" style={{ display: 'block', color: 'var(--sla-red)', marginTop: 3 }}>{rootCauseError}</span>}
            </label>
            <label className="ty-caption" htmlFor="capa-root-depth">Root-cause depth
              <select id="capa-root-depth" value={draft.rootCauseDepth} onChange={(event) => update('rootCauseDepth', event.target.value as CapaRootCauseDepth | '')} disabled={submitting} style={inputStyle} aria-invalid={Boolean(rootCauseError)} aria-describedby={rootCauseError ? 'capa-root-cause-error' : undefined}>
                <option value="">Not assessed</option>{DEPTHS.map((depth) => <option key={depth}>{depth}</option>)}
              </select>
            </label>
          </div>

          <label className="ty-caption" htmlFor="capa-evidence-links" style={{ display: 'block', marginTop: 12 }}>Supporting evidence links · one URL per line
            <textarea id="capa-evidence-links" value={draft.evidenceText} onChange={(event) => update('evidenceText', event.target.value)} disabled={submitting} rows={3} placeholder="https://…" style={{ ...inputStyle, fontFamily: 'var(--font-mono)', resize: 'vertical' }} aria-invalid={Boolean(evidenceError)} aria-describedby={evidenceError ? 'capa-evidence-error' : undefined} />
            {absoluteHttpUrl(recordingUrl) && <span style={{ display: 'block', marginTop: 3 }}>Answered-call recording will also be included.</span>}
            {evidenceError && <span id="capa-evidence-error" role="alert" style={{ display: 'block', color: 'var(--sla-red)', marginTop: 3 }}>{evidenceError}</span>}
          </label>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 12, marginTop: 12 }}>
            <label className="ty-caption" htmlFor="capa-owner-email">CAPA owner email
              <input id="capa-owner-email" type="email" value={draft.ownerEmail} onChange={(event) => update('ownerEmail', event.target.value)} disabled={submitting} style={inputStyle} aria-required="true" aria-invalid={Boolean(ownerError)} aria-describedby={ownerError ? 'capa-owner-error' : undefined} />
              {ownerError && <span id="capa-owner-error" role="alert" style={{ display: 'block', color: 'var(--sla-red)', marginTop: 3 }}>{ownerError}</span>}
            </label>
            <label className="ty-caption" htmlFor="capa-due-date">Due date
              <input id="capa-due-date" type="date" value={draft.dueDate} onChange={(event) => update('dueDate', event.target.value)} disabled={submitting} style={inputStyle} aria-required="true" aria-invalid={Boolean(dueError)} aria-describedby={dueError ? 'capa-due-error' : undefined} />
              {dueError && <span id="capa-due-error" role="alert" style={{ display: 'block', color: 'var(--sla-red)', marginTop: 3 }}>{dueError}</span>}
            </label>
            <label className="ty-caption" htmlFor="capa-monetary-impact">Verdict monetary impact ₹ · read-only
              <input id="capa-monetary-impact" type="number" min={0} value={draft.monetaryImpact} readOnly aria-readonly="true" style={{ ...inputStyle, background: 'var(--brand-bg-softer)' }} />
            </label>
            <label className="ty-caption" htmlFor="capa-penalty-points">Verdict penalty points · read-only
              <input id="capa-penalty-points" type="number" min={0} step={1} value={draft.penaltyPointsApplied} readOnly aria-readonly="true" style={{ ...inputStyle, background: 'var(--brand-bg-softer)' }} />
            </label>
            <label className="ty-caption" htmlFor="capa-customers-affected">Customers affected
              <input id="capa-customers-affected" type="number" min={1} max={100_000} step={1} value={draft.customersAffected} onChange={(event) => update('customersAffected', event.target.value)} disabled={submitting} style={inputStyle} aria-required="true" aria-invalid={Boolean(customersError)} aria-describedby={customersError ? 'capa-customers-error' : undefined} />
              {customersError && <span id="capa-customers-error" role="alert" style={{ display: 'block', color: 'var(--sla-red)', marginTop: 3 }}>{customersError}</span>}
            </label>
          </div>

          <label className="ty-caption" htmlFor="capa-sla-context" style={{ display: 'block', marginTop: 12 }}>SLA breaches / timing context
            <textarea id="capa-sla-context" value={draft.slaBreaches} onChange={(event) => update('slaBreaches', event.target.value)} disabled={submitting} rows={2} maxLength={2000} placeholder="Persisted breach context, if any" style={{ ...inputStyle, resize: 'vertical' }} />
          </label>

          <div className="ty-caption" style={{ marginTop: 8, color: 'var(--brand-text-soft)' }}>
            Transcript link omitted: no canonical audited permalink exists. Answered-call recording and explicit evidence links are included when available.
          </div>

          {validationErrors.length > 0 && (
            <div role="alert" style={{ marginTop: 12, padding: 10, borderRadius: 8, background: 'var(--sla-red-bg, #FDECEC)', color: 'var(--sla-red)' }}>
              <ul style={{ margin: 0, paddingLeft: 18 }}>{validationErrors.map((error) => <li key={error}>{error}</li>)}</ul>
            </div>
          )}

          <div className="hstack" style={{ marginTop: 16, gap: 10, flexWrap: 'wrap' }}>
            <span className="ty-caption">Manual export only · payload is frozen and idempotent.</span>
            <div className="spacer" />
            <button type="button" className="btn btn--primary" onClick={exportCapa} disabled={submitting || !email} aria-busy={submitting}>
              <Icon name={submitting ? 'refresh-cw' : 'send'} size={14} /> {submitting ? 'Queueing…' : 'Export to CAPA'}
            </button>
          </div>
        </div>
      )}

      {!readState?.export && !readLoading && !readError && readState?.delivery_enabled === false && readState.fallback_queued && (
        <div role="status" aria-live="polite" className="ty-caption" style={{ padding: 12, border: '1px solid var(--brand-green-30)', borderRadius: 9, background: 'var(--brand-green-15)' }}>
          <strong>Pending CAPA fallback queued.</strong> Verdict sent to the legacy Pending CAPA Sheet. No canonical CAPA export intent was created.
        </div>
      )}

      {!readState?.export && !readLoading && canMutate && !readError && readState?.delivery_enabled === false && readState.fallback_available && (
        <div style={{ padding: 12, border: '1px solid var(--brand-border-soft)', borderRadius: 9, background: 'var(--brand-bg-softer)', display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <div className="ty-caption" style={{ flex: '1 1 240px' }}>
            CAPA bridge disabled. Queue this saved verdict to the legacy Pending CAPA Sheet. This creates no canonical CAPA export intent.
          </div>
          <button type="button" className="btn btn--primary btn--sm" onClick={queueFallback} disabled={fallbackBusy} aria-busy={fallbackBusy}>
            <Icon name={fallbackBusy ? 'refresh-cw' : 'send'} size={12} aria-hidden="true" /> {fallbackBusy ? 'Queueing…' : 'Queue Pending CAPA fallback'}
          </button>
        </div>
      )}

      {!readState?.export && !readLoading && !canMutate && !readError && readState?.delivery_enabled === false && readState.fallback_available && (
        <div role="status" className="ty-caption" style={{ padding: 12, border: '1px solid var(--brand-border-soft)', borderRadius: 9, background: 'var(--brand-bg-softer)' }}>
          Saved verdict needs the legacy Pending CAPA Sheet fallback. A VoC agent or admin must queue it. No canonical CAPA export intent exists.
        </div>
      )}

      {!readState?.export && !readLoading && !readError && readState?.delivery_enabled === false && !readState.fallback_available && !readState.fallback_queued && !linked && (
        <div role="status" className="ty-caption" style={{ padding: 12, border: '1px solid var(--brand-border-soft)', borderRadius: 9, background: 'var(--brand-bg-softer)' }}>
          {verdictReady
            ? 'CAPA bridge disabled. Fallback status is not ready; refresh before acting. No canonical CAPA export intent exists.'
            : 'CAPA bridge disabled. Save the verdict first; then queue the legacy Pending CAPA Sheet fallback here. No canonical CAPA export intent exists.'}
        </div>
      )}

      {!readState?.export && !readLoading && canMutate && !readError && readState?.delivery_enabled === true && !verdictReady && (
        <div role="status" className="ty-caption" style={{ padding: 12, border: '1px solid var(--brand-border-soft)', borderRadius: 9, background: 'var(--brand-bg-softer)' }}>
          Manual step 1 of 2 · save a verdict first. CAPA export unlocks only after the saved verdict reloads from the case record.
        </div>
      )}

      {!tierLoading && !canMutate && !readLoading && !readError && !readState?.export && readState?.delivery_enabled === true && (
        <div className="ty-caption" style={{ padding: 12, border: '1px solid var(--brand-border-soft)', borderRadius: 9, background: 'var(--brand-bg-softer)' }}>
          Read only · no CAPA export has been created for this case.
        </div>
      )}

      {linked && readState?.link && (
        <details style={{ border: '1px solid var(--brand-green-30)', borderRadius: 12, background: 'var(--brand-green-15)', overflow: 'hidden' }}>
          <summary style={{ padding: 16, cursor: 'pointer' }}>
            <span style={{ display: 'flex', alignItems: 'center', gap: 9, flexWrap: 'wrap' }}>
              <Icon name="shield-check" size={17} style={{ color: 'var(--brand-green)' }} aria-hidden="true" />
              <strong style={{ overflowWrap: 'anywhere' }}>Linked CAPA · {readState.link.capa_number}</strong>
              <span className="chip chip--outline">read only</span>
              <span className="ty-caption">Expand tracker</span>
            </span>
          </summary>
          <div style={{ padding: '0 16px 16px' }}>
            {absoluteHttpUrl(readState.link.capa_url) && (
              <div style={{ display: 'flex', justifyContent: 'flex-end', flexWrap: 'wrap', marginBottom: 10 }}>
                <a className="btn btn--ghost btn--sm" href={readState.link.capa_url} target="_blank" rel="noreferrer">
                  Open in CAPA Wizard <Icon name="external-link" size={12} aria-hidden="true" />
                </a>
              </div>
            )}

            {readState.snapshot_stale && <div role="status" className="ty-caption" style={{ color: 'var(--brand-orange-deep)' }}>Snapshot stale{readState.snapshot_age_seconds != null ? ` · ${readState.snapshot_age_seconds}s old` : ''}. Showing last good data.</div>}
            {readState.snapshot_error && <div role="alert" className="ty-caption" style={{ marginTop: 6, color: 'var(--sla-red)' }}>Sync error: {readState.snapshot_error}</div>}

            {snapshot ? (
              <>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(92px, 1fr))', gap: 8, marginTop: 14 }} aria-label={`Normalized CAPA phase ${snapshot.phase_group}`}>
                  {PHASES.map((phase, index) => {
                    const activeIndex = PHASES.indexOf(snapshot.phase_group)
                    const completed = index < activeIndex
                    const active = index === activeIndex
                    return <div key={phase} style={{ borderTop: `4px solid ${completed ? 'var(--brand-green)' : active ? 'var(--brand-orange)' : 'var(--brand-border)'}`, paddingTop: 6, font: '600 10px/1.2 var(--font)', color: active ? 'var(--brand-text)' : 'var(--brand-text-soft)' }}>{phase.replace('_', ' ')}</div>
                  })}
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10, marginTop: 14 }}>
                  <div><div className="ty-micro">Status</div><strong>{snapshot.status}</strong><div className="ty-caption">native: {snapshot.native_status}</div></div>
                  <div><div className="ty-micro">Phase</div><strong>{snapshot.phase_group}</strong><div className="ty-caption">native: {snapshot.native_phase}</div></div>
                  <div><div className="ty-micro">Mode / author</div><strong>{snapshot.review_mode}</strong><div className="ty-caption">{snapshot.author_name ?? '—'}</div></div>
                  <div><div className="ty-micro">Due / updated</div><strong>{snapshot.due_date ?? '—'}</strong><div className="ty-caption">{fmtIST(snapshot.updated_at)}</div></div>
                </div>
                <div style={{ marginTop: 16 }}>
                  <div className="ty-micro" style={{ marginBottom: 7 }}>Action items · {actionItems.length}</div>
                  {actionItems.length === 0 ? (
                    <div className="ty-caption">No action items published yet.</div>
                  ) : (
                    <div role="list" aria-label={`Showing ${visibleActions.length} of ${actionItems.length} CAPA action items`}>
                      {visibleActions.map((action) => (
                        <div role="listitem" key={action.id} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: 10, padding: '9px 0', borderTop: '1px solid var(--brand-green-30)', overflowWrap: 'anywhere' }}>
                          <div>
                            <strong style={{ fontSize: 13 }}>{action.action}</strong>
                            <div className="ty-caption">{action.type} · {action.status}</div>
                            <div className="ty-caption">Evidence links are hidden by policy; reveal is unavailable.</div>
                          </div>
                          <div className="ty-caption">Owner<br /><strong>{action.owner_name ?? '—'}</strong></div>
                          <div className="ty-caption">{action.closed_date ? 'Closed' : 'Due'}<br /><strong>{action.closed_date ?? action.due_date ?? '—'}</strong></div>
                        </div>
                      ))}
                    </div>
                  )}
                  {visibleActions.length < actionItems.length && (
                    <button
                      type="button"
                      className="btn btn--ghost btn--sm"
                      style={{ marginTop: 10 }}
                      onClick={() => setVisibleActionCount((count) => Math.min(count + ACTION_PAGE_SIZE, actionItems.length))}
                    >
                      Show more actions · {visibleActions.length} of {actionItems.length}
                    </button>
                  )}
                </div>
                <div className="ty-caption" style={{ marginTop: 10 }}>Checks for CAPA updates every 30 seconds while linked.</div>
              </>
            ) : (
              <div className="ty-caption" style={{ marginTop: 12 }}>Linked. Waiting for first read-only CAPA snapshot.</div>
            )}
          </div>
        </details>
      )}
    </div>
  )
}
