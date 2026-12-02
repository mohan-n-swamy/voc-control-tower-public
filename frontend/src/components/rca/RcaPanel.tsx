import { useEffect, useState } from 'react'
import { apiPost, apiPut, ApiPostError, useApi } from '../../api/client'
import type { CasePanel } from '../../api/types'
import { useTier } from '../../lib/tier'
import { fmtIST } from '../../lib/time'
import { ErrorBanner, SkeletonRows } from '../UXStates'
import { isRcaComplete } from './rcaModel'

const FACTOR_TAGS = [
  'process',
  'training',
  'people',
  'equipment',
  'communication',
  'external',
  'systemic',
] as const

type FactorTag = typeof FACTOR_TAGS[number]
type RcaDisposition = 'rca_sufficient' | 'needs_detailed_capa'
type RcaCaseRecord = CasePanel['case']

export interface RcaCompletionOverride {
  vocCaseId: number
  at: string
  disposition: RcaDisposition
}

interface RcaStep {
  rca_id?: number
  voc_case_id?: number
  seq: number
  why_question: string
  answer: string
  factor_tag: FactorTag | null
  created_by?: string
  created_at?: string
  updated_at?: string
}

interface RcaResp {
  voc_case_id: number
  steps: RcaStep[]
}

interface RcaCompleteResp {
  voc_case_id: number
  rca_complete_at: string
  rca_disposition: RcaDisposition
  step_count: number
}

interface ResolveRequest {
  corrective_action: string
  preventive_action: string | null
  immediate_corrective_action: string | null
  summary: string | null
}

const inputStyle = {
  width: '100%',
  marginTop: 5,
} as const

function mutationError(error: unknown, action: string): string {
  if (error instanceof ApiPostError) {
    if (error.status === 422) return `${action} blocked: ${error.message}`
    if (error.status === 409) return `Case changed since this page loaded. Refresh and retry: ${error.message}`
    if (error.status === 403) return `Permission denied. A VoC agent or admin must ${action.toLowerCase()}.`
    if (error.status >= 500) return `Server error (${error.status}). Retry; duplicate submission is locked while this request runs.`
    return `${action} failed (${error.status}): ${error.message}`
  }
  return `${action} failed: ${error instanceof Error ? error.message : String(error)}`
}

function dispositionLabel(disposition: RcaDisposition | null | undefined): string {
  if (disposition === 'rca_sufficient') return 'RCA sufficient'
  if (disposition === 'needs_detailed_capa') return 'Needs detailed CAPA'
  return 'RCA complete'
}

export function RcaPanel({ vocCaseId, caseRecord, onChanged, onCompleted }: {
  vocCaseId: number
  caseRecord: RcaCaseRecord
  onChanged: () => void
  onCompleted: (completion: RcaCompletionOverride) => void
}) {
  const { email, canMutate, isLoading: tierLoading } = useTier()
  const request = useApi<RcaResp>(`/voc-complaints/v1/voc/case/${vocCaseId}/rca`)
  const [steps, setSteps] = useState<RcaStep[]>([])
  const [dirty, setDirty] = useState(false)
  const [saving, setSaving] = useState(false)
  const [completing, setCompleting] = useState(false)
  const [showCompleteChoice, setShowCompleteChoice] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const completedAt = caseRecord.rca_complete_at ?? null
  const disposition = caseRecord.rca_disposition ?? null
  const completionValid = Boolean(completedAt && disposition)
  const editorLocked = caseRecord.pipeline_status === 'closed' || completedAt !== null
  const taggedCount = steps.filter((step) => step.factor_tag !== null).length
  const completeReady = steps.length >= 3 && taggedCount === steps.length && !dirty

  useEffect(() => {
    setSteps([])
    setDirty(false)
    setSaved(false)
    setError(null)
    setShowCompleteChoice(false)
  }, [vocCaseId])

  useEffect(() => {
    if (request.data?.voc_case_id === vocCaseId && !dirty) setSteps(request.data.steps)
  }, [dirty, request.data, vocCaseId])

  function change(index: number, patch: Partial<RcaStep>) {
    setSteps((current) => current.map((step, i) => i === index ? { ...step, ...patch } : step))
    setDirty(true)
    setSaved(false)
    setError(null)
  }

  function addStep() {
    if (editorLocked || steps.length >= 7) return
    setSteps((current) => [...current, {
      seq: current.length + 1,
      why_question: '',
      answer: '',
      factor_tag: null,
    }])
    setDirty(true)
    setSaved(false)
  }

  function removeStep(index: number) {
    setSteps((current) => current
      .filter((_, i) => i !== index)
      .map((step, i) => ({ ...step, seq: i + 1 })))
    setDirty(true)
    setSaved(false)
    setError(null)
  }

  async function save() {
    if (editorLocked || saving || !canMutate || !email) return
    const invalid = steps.findIndex((step) => !step.why_question.trim() || !step.answer.trim())
    if (invalid >= 0) {
      setError(`Why step ${invalid + 1} needs both a question and an answer.`)
      return
    }
    setSaving(true)
    setError(null)
    try {
      const response = await apiPut<{ steps: RcaStep[] }, RcaResp>(
        `/voc-complaints/v1/voc/case/${vocCaseId}/rca`,
        { steps: steps.map((step, index) => ({
          seq: index + 1,
          why_question: step.why_question.trim(),
          answer: step.answer.trim(),
          factor_tag: step.factor_tag,
        })) },
        { actorEmail: email },
      )
      setSteps(response.steps)
      setDirty(false)
      setSaved(true)
      request.retry()
      onChanged()
    } catch (err) {
      setError(mutationError(err, 'Save RCA'))
    } finally {
      setSaving(false)
    }
  }

  async function complete(dispositionChoice: RcaDisposition) {
    if (!completeReady || completing || !canMutate || !email) return
    setCompleting(true)
    setError(null)
    try {
      const response = await apiPost<{ disposition: RcaDisposition }, RcaCompleteResp>(
        `/voc-complaints/v1/voc/case/${vocCaseId}/rca-complete`,
        { disposition: dispositionChoice },
        { actorEmail: email },
      )
      onCompleted({
        vocCaseId: response.voc_case_id,
        at: response.rca_complete_at,
        disposition: response.rca_disposition,
      })
      setShowCompleteChoice(false)
      request.retry()
      onChanged()
    } catch (err) {
      setError(mutationError(err, 'Complete RCA'))
      setShowCompleteChoice(false)
    } finally {
      setCompleting(false)
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {request.error && <ErrorBanner size="full" message="RCA could not be loaded" detail={request.error} onRetry={request.retry} />}
      {error && <ErrorBanner size="full" message="RCA action failed" detail={error} onRetry={dirty && canMutate ? save : undefined} />}

      {completionValid && (
        <div role="status" style={{ padding: '10px 12px', borderRadius: 8, background: disposition === 'needs_detailed_capa' ? '#f4efff' : 'var(--brand-green-15)', border: '1px solid var(--brand-border-soft)' }}>
          <strong>{dispositionLabel(disposition)}</strong>
          <span className="ty-caption"> · completed {fmtIST(completedAt)}</span>
        </div>
      )}
      {completedAt && !disposition && (
        <div role="alert" className="ty-caption" style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--brand-amber-15)', border: '1px solid var(--brand-border-soft)' }}>
          RCA has a completion timestamp but no disposition. Closing requires a skip reason until the disposition is repaired.
        </div>
      )}
      {caseRecord.pipeline_status === 'resolved' && !completedAt && (
        <div role="status" className="ty-caption" style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--brand-bg-softer)', border: '1px solid var(--brand-border-soft)' }}>
          Close is blocked until RCA complete (or skip with reason from the close action).
        </div>
      )}
      {!tierLoading && !canMutate && caseRecord.pipeline_status !== 'closed' && !completionValid && (
        <div className="ty-caption">Read only · signed-in tier cannot edit or complete RCA.</div>
      )}

      {request.loading && <SkeletonRows count={3} height={68} gap={12} />}
      {!request.loading && !request.error && steps.length === 0 && editorLocked && (
        <div className="ty-caption">No RCA why-steps recorded.</div>
      )}
      {steps.map((step, index) => (
        <div key={step.rca_id ?? index} style={{ display: 'grid', gridTemplateColumns: 'minmax(150px, 0.8fr) minmax(220px, 1.4fr) minmax(135px, 0.5fr) auto', gap: 10, alignItems: 'end', padding: 12, border: '1px solid var(--brand-border-soft)', borderRadius: 10, background: '#fff' }}>
          <label className="ty-caption">
            Why {index + 1}
            <input
              value={step.why_question}
              onChange={(event) => change(index, { why_question: event.target.value })}
              disabled={editorLocked || !canMutate || saving || completing}
              maxLength={4000}
              placeholder="Why did this happen?"
              style={inputStyle}
            />
          </label>
          <label className="ty-caption">
            Answer
            <textarea
              value={step.answer}
              onChange={(event) => change(index, { answer: event.target.value })}
              disabled={editorLocked || !canMutate || saving || completing}
              maxLength={8000}
              rows={2}
              placeholder="Evidence-backed answer"
              style={{ ...inputStyle, resize: 'vertical' }}
            />
          </label>
          <label className="ty-caption">
            Factor
            <select
              value={step.factor_tag ?? ''}
              onChange={(event) => change(index, { factor_tag: (event.target.value || null) as FactorTag | null })}
              disabled={editorLocked || !canMutate || saving || completing}
              style={inputStyle}
            >
              <option value="">Select factor</option>
              {FACTOR_TAGS.map((tag) => <option key={tag} value={tag}>{tag}</option>)}
            </select>
          </label>
          {!editorLocked && (
            <button type="button" className="btn btn--ghost btn--sm" onClick={() => removeStep(index)} disabled={!canMutate || saving || completing} aria-label={`Remove why step ${index + 1}`}>
              Remove
            </button>
          )}
        </div>
      ))}

      {caseRecord.pipeline_status !== 'closed' && !completionValid && (
        <>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
            <div className="ty-caption">
              <strong>{steps.length}/3 steps · tags {taggedCount}/{steps.length}</strong>
              {dirty && completeReady === false && steps.length >= 3 && taggedCount === steps.length ? ' · save changes before completion' : ''}
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              {!editorLocked && <button type="button" className="btn btn--ghost btn--sm" onClick={addStep} disabled={!canMutate || saving || completing || steps.length >= 7}>+ Add why step</button>}
              {!editorLocked && <button type="button" className="btn btn--ghost btn--sm" onClick={save} disabled={!canMutate || !email || saving || completing || !dirty}>{saving ? 'Saving…' : saved ? 'Saved' : 'Save RCA'}</button>}
              <button type="button" className="btn btn--primary btn--sm" onClick={() => setShowCompleteChoice(true)} disabled={!canMutate || !email || saving || completing || !completeReady}>Complete RCA</button>
            </div>
          </div>
        </>
      )}

      {showCompleteChoice && (
        <div role="dialog" aria-modal="true" aria-labelledby="rca-complete-title" style={{ position: 'fixed', inset: 0, zIndex: 1000, display: 'grid', placeItems: 'center', padding: 20, background: 'rgba(20, 25, 30, 0.48)' }}>
          <div style={{ width: 'min(520px, 100%)', padding: 20, borderRadius: 12, background: '#fff', boxShadow: '0 18px 60px rgba(0,0,0,.24)' }}>
            <h3 id="rca-complete-title" style={{ margin: '0 0 6px' }}>Choose RCA disposition</h3>
            <p className="ty-caption" style={{ margin: '0 0 16px' }}>Completion locks this why-chain. Choice required.</p>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
              <button type="button" className="btn" style={{ color: '#fff', background: 'var(--brand-green)', borderColor: 'var(--brand-green)' }} onClick={() => complete('rca_sufficient')} disabled={completing}>RCA sufficient</button>
              <button type="button" className="btn" style={{ color: '#fff', background: '#7252b8', borderColor: '#7252b8' }} onClick={() => complete('needs_detailed_capa')} disabled={completing}>Needs detailed CAPA</button>
            </div>
            <button type="button" className="btn btn--ghost btn--sm" style={{ marginTop: 12 }} onClick={() => setShowCompleteChoice(false)} disabled={completing}>Cancel</button>
          </div>
        </div>
      )}
    </div>
  )
}

export function RcaCaseResolutionAction({ vocCaseId, caseRecord, onClosed }: {
  vocCaseId: number
  caseRecord: RcaCaseRecord
  onClosed: () => void
}) {
  const { email, canMutate, isLoading } = useTier()
  const [correctiveAction, setCorrectiveAction] = useState(caseRecord.corrective_action ?? '')
  const [preventiveAction, setPreventiveAction] = useState(caseRecord.preventive_action ?? '')
  const [immediateCorrectiveAction, setImmediateCorrectiveAction] = useState(caseRecord.immediate_corrective_action ?? '')
  const [summary, setSummary] = useState(caseRecord.summary ?? '')
  const [skipRcaReason, setSkipRcaReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [resolved, setResolved] = useState(false)
  const [closed, setClosed] = useState(caseRecord.pipeline_status === 'closed')
  const [localStatus, setLocalStatus] = useState(caseRecord.pipeline_status)
  const [draftDirty, setDraftDirty] = useState(false)

  useEffect(() => {
    setSkipRcaReason('')
    setError(null)
    setResolved(false)
    setDraftDirty(false)
  }, [vocCaseId])

  useEffect(() => {
    setLocalStatus(caseRecord.pipeline_status)
    setClosed(caseRecord.pipeline_status === 'closed')
    if (draftDirty) return
    setCorrectiveAction(caseRecord.corrective_action ?? '')
    setPreventiveAction(caseRecord.preventive_action ?? '')
    setImmediateCorrectiveAction(caseRecord.immediate_corrective_action ?? '')
    setSummary(caseRecord.summary ?? '')
  }, [
    caseRecord.corrective_action,
    caseRecord.immediate_corrective_action,
    caseRecord.pipeline_status,
    caseRecord.preventive_action,
    caseRecord.summary,
    draftDirty,
  ])

  async function resolveCase() {
    if (busy || !canMutate || !email || !correctiveAction.trim()) return
    setBusy(true)
    setError(null)
    try {
      const payload: ResolveRequest = {
        corrective_action: correctiveAction.trim(),
        preventive_action: preventiveAction.trim() || null,
        immediate_corrective_action: immediateCorrectiveAction.trim() || null,
        summary: summary.trim() || null,
      }
      const response = await apiPost<ResolveRequest, RcaCaseRecord>(
        `/voc-complaints/v1/voc/case/${vocCaseId}/resolve`,
        payload,
        { actorEmail: email },
      )
      setLocalStatus(response.pipeline_status)
      setDraftDirty(false)
      setResolved(true)
      onClosed()
    } catch (err) {
      setError(mutationError(err, 'Resolve case'))
    } finally {
      setBusy(false)
    }
  }

  async function closeCase() {
    const rcaComplete = isRcaComplete(caseRecord)
    if (busy || !canMutate || !email || (!rcaComplete && !skipRcaReason.trim())) return
    setBusy(true)
    setError(null)
    try {
      await apiPost<{ skip_rca_reason: string | null }, RcaCaseRecord>(
        `/voc-complaints/v1/voc/case/${vocCaseId}/close`,
        { skip_rca_reason: rcaComplete ? null : skipRcaReason.trim() },
        { actorEmail: email },
      )
      setClosed(true)
      onClosed()
    } catch (err) {
      setError(mutationError(err, 'Close case'))
    } finally {
      setBusy(false)
    }
  }

  if (closed || localStatus === 'closed') {
    return <div role="status" style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--brand-green-15)', border: '1px solid var(--brand-border-soft)' }}><strong>Case closed.</strong> Resolution and RCA are read only.</div>
  }

  if (localStatus === 'new' || localStatus === 'reopened') {
    return <div role="status" className="ty-caption" style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--brand-bg-softer)', border: '1px solid var(--brand-border-soft)' }}>Claim and advance this case to investigation before resolving it.</div>
  }

  if (localStatus === 'triaged' || localStatus === 'investigating') {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10, paddingTop: 14, borderTop: '1px solid var(--brand-border-soft)' }}>
        <strong>Resolve case</strong>
        {error && <ErrorBanner size="full" message="Case not resolved" detail={error} onRetry={canMutate ? resolveCase : undefined} />}
        {resolved && <div role="status" className="ty-caption">Resolved. Refreshing case state for close…</div>}
        <label className="ty-caption">Corrective action · required<textarea value={correctiveAction} onChange={(event) => { setCorrectiveAction(event.target.value); setDraftDirty(true) }} disabled={!canMutate || busy} maxLength={8000} rows={3} style={{ ...inputStyle, resize: 'vertical' }} /></label>
        <label className="ty-caption">Preventive action · optional<textarea value={preventiveAction} onChange={(event) => { setPreventiveAction(event.target.value); setDraftDirty(true) }} disabled={!canMutate || busy} maxLength={8000} rows={2} style={{ ...inputStyle, resize: 'vertical' }} /></label>
        <label className="ty-caption">Immediate corrective action · optional<textarea value={immediateCorrectiveAction} onChange={(event) => { setImmediateCorrectiveAction(event.target.value); setDraftDirty(true) }} disabled={!canMutate || busy} maxLength={8000} rows={2} style={{ ...inputStyle, resize: 'vertical' }} /></label>
        <label className="ty-caption">Summary · optional<textarea value={summary} onChange={(event) => { setSummary(event.target.value); setDraftDirty(true) }} disabled={!canMutate || busy} maxLength={8000} rows={2} style={{ ...inputStyle, resize: 'vertical' }} /></label>
        {!isLoading && !canMutate && <div className="ty-caption">Read only · signed-in tier cannot resolve cases.</div>}
        <button type="button" className="btn btn--primary" onClick={resolveCase} disabled={!canMutate || !email || busy || !correctiveAction.trim()}>{busy ? 'Resolving…' : 'Resolve case'}</button>
      </div>
    )
  }

  if (localStatus === 'resolved') {
    const rcaComplete = isRcaComplete(caseRecord)
    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10, paddingTop: 14, borderTop: '1px solid var(--brand-border-soft)' }}>
        <strong>Close case</strong>
        {error && <ErrorBanner size="full" message="Case not closed" detail={error} onRetry={canMutate ? closeCase : undefined} />}
        {!rcaComplete && (
          <label className="ty-caption">
            RCA skip reason · required
            <textarea value={skipRcaReason} onChange={(event) => setSkipRcaReason(event.target.value)} disabled={!canMutate || busy} maxLength={4000} rows={3} placeholder="Why is this case closing without completed RCA?" style={{ ...inputStyle, resize: 'vertical' }} />
          </label>
        )}
        {rcaComplete && <div className="ty-caption">RCA complete · no bypass reason will be sent.</div>}
        {!isLoading && !canMutate && <div className="ty-caption">Read only · signed-in tier cannot close cases.</div>}
        <button type="button" className="btn btn--primary" onClick={closeCase} disabled={!canMutate || !email || busy || (!rcaComplete && !skipRcaReason.trim())}>{busy ? 'Closing…' : 'Close case'}</button>
      </div>
    )
  }

  return <div className="ty-caption">Case must be in investigation or resolved before this action is available.</div>
}
