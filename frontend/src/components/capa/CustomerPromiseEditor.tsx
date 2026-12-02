import { useEffect, useRef, useState } from 'react'
import { apiPatch, ApiPostError } from '../../api/client'
import type { CasePanel, CustomerPromiseItem } from '../../api/types'
import { useTier } from '../../lib/tier'
import { ErrorBanner } from '../UXStates'
import { Icon } from '../Icon'
import { normalisePromiseItems, promiseItemsFingerprint } from './promiseModel'

const EMPTY_PROMISE: CustomerPromiseItem = {
  type: 'follow_up',
  description: '',
  text: '',
  amount: null,
  sla_hours: 24,
  due_at: null,
  status: 'promised',
  delivered_at: null,
}

function errorDetail(error: unknown): string {
  if (error instanceof ApiPostError) {
    if (error.status === 403) return 'Read-only account. Ask a VoC admin for mutation access.'
    if (error.status === 422) return `Promise data rejected: ${error.message}`
    return `Save failed (${error.status}): ${error.message}`
  }
  return error instanceof Error ? error.message : String(error)
}

interface CustomerPromiseEditorProps {
  vocCaseId?: number
  initialItems?: CustomerPromiseItem[] | null
  onSaved?: (caseRecord: CasePanel['case']) => void
}

export function CustomerPromiseEditor({ vocCaseId, initialItems, onSaved }: CustomerPromiseEditorProps) {
  const { email, canMutate, isLoading } = useTier()
  const [items, setItems] = useState<CustomerPromiseItem[]>(() => normalisePromiseItems(initialItems))
  const [dirty, setDirty] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const previousCaseId = useRef(vocCaseId)
  const savedLocally = useRef(false)
  const savedFingerprint = useRef<string | null>(null)

  useEffect(() => {
    if (previousCaseId.current === vocCaseId) return
    previousCaseId.current = vocCaseId
    savedLocally.current = false
    savedFingerprint.current = null
    setItems(normalisePromiseItems(initialItems))
    setDirty(false)
    setError(null)
    setSaved(false)
  }, [initialItems, vocCaseId])

  useEffect(() => {
    // After a successful PATCH, its response is authoritative for this mounted
    // case. Ignore the parent's older /full snapshot so it cannot roll back the
    // visible save while its refresh is in flight or failed. Release the guard
    // once /full echoes that exact normalized save; later server updates can
    // then hydrate normally.
    const incomingItems = normalisePromiseItems(initialItems)
    const incomingFingerprint = promiseItemsFingerprint(incomingItems)
    if (savedLocally.current) {
      if (incomingFingerprint === savedFingerprint.current) {
        savedLocally.current = false
        savedFingerprint.current = null
      }
      return
    }
    if (!dirty && incomingFingerprint !== promiseItemsFingerprint(items)) {
      setItems(incomingItems)
    }
  }, [dirty, initialItems, items])

  function change(index: number, patch: Partial<CustomerPromiseItem>) {
    setItems((current) => current.map((item, i) => i === index ? { ...item, ...patch } : item))
    setDirty(true)
    setSaved(false)
    setError(null)
  }

  function add() {
    setItems((current) => [...current, { ...EMPTY_PROMISE }])
    setDirty(true)
    setSaved(false)
  }

  function remove(index: number) {
    setItems((current) => current.filter((_, i) => i !== index))
    setDirty(true)
    setSaved(false)
    setError(null)
  }

  async function save() {
    if (!vocCaseId || !canMutate || !email || saving) return
    const invalid = items.findIndex((item) => !item.description.trim())
    if (invalid >= 0) {
      setError(`Promise ${invalid + 1} needs a description.`)
      return
    }
    setSaving(true)
    setError(null)
    try {
      const caseRecord = await apiPatch<{ customer_promise_items: CustomerPromiseItem[] }, CasePanel['case']>(
        `/voc-complaints/v1/voc/case/${vocCaseId}`,
        { customer_promise_items: items },
        { actorEmail: email },
      )
      const savedItems = normalisePromiseItems(caseRecord.customer_promise_items ?? items)
      savedLocally.current = true
      savedFingerprint.current = promiseItemsFingerprint(savedItems)
      setItems(savedItems)
      setDirty(false)
      setSaved(true)
      onSaved?.(caseRecord)
    } catch (err) {
      // Keep local edits intact. Investigator can correct/retry without re-entry.
      setError(errorDetail(err))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {error && <ErrorBanner size="full" message="Customer promises not saved" detail={error} onRetry={canMutate ? save : undefined} />}
      {!isLoading && !canMutate && (
        <div role="status" style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--brand-bg-softer)', border: '1px solid var(--brand-border-soft)' }}>
          <span className="ty-caption">Read only · signed-in tier cannot change customer promises.</span>
        </div>
      )}
      {items.length === 0 && (
        <div className="ty-caption" style={{ padding: '10px 0', color: 'var(--brand-text-muted)' }}>No customer promises captured.</div>
      )}
      {items.map((item, index) => (
        <div key={index} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: 10, alignItems: 'end', padding: 12, border: '1px solid var(--brand-border-soft)', borderRadius: 10, background: '#fff' }}>
          <label className="ty-caption">
            Promise
            <input
              value={item.description}
              onChange={(event) => change(index, { description: event.target.value, text: event.target.value })}
              disabled={!canMutate || saving}
              placeholder="What did we promise?"
              maxLength={1000}
              style={{ width: '100%', marginTop: 5 }}
            />
          </label>
          <label className="ty-caption">
            Type
            <select value={item.type} onChange={(event) => change(index, { type: event.target.value })} disabled={!canMutate || saving} style={{ width: '100%', marginTop: 5 }}>
              <option value="follow_up">Follow-up</option>
              <option value="refund">Refund</option>
              <option value="callback">Callback</option>
              <option value="recollection">Recollection</option>
              <option value="report">Report</option>
              <option value="other">Other</option>
            </select>
          </label>
          <label className="ty-caption">
            SLA hours
            <input
              type="number"
              min={1}
              max={8760}
              value={item.sla_hours ?? ''}
              onChange={(event) => change(index, { sla_hours: event.target.value ? Number(event.target.value) : null })}
              disabled={!canMutate || saving}
              style={{ width: '100%', marginTop: 5 }}
            />
          </label>
          <label className="ty-caption">
            Due
            <input
              type="datetime-local"
              value={item.due_at?.slice(0, 16) ?? ''}
              onChange={(event) => change(index, { due_at: event.target.value || null })}
              disabled={!canMutate || saving}
              style={{ width: '100%', marginTop: 5 }}
            />
          </label>
          <button type="button" className="btn btn--ghost btn--sm" onClick={() => remove(index)} disabled={!canMutate || saving} aria-label={`Delete promise ${index + 1}`} style={{ width: 34, padding: 0, justifyContent: 'center' }}>
            <Icon name="trash" size={13} />
          </button>
        </div>
      ))}
      <div className="hstack" style={{ gap: 8 }}>
        <button type="button" className="btn btn--ghost btn--sm" onClick={add} disabled={!vocCaseId || !canMutate || saving}>
          <Icon name="plus" size={13} /> Add promise
        </button>
        <div className="spacer" />
        {saved && <span role="status" className="ty-caption" style={{ color: 'var(--brand-green-deep)' }}>Saved</span>}
        <button type="button" className="btn btn--primary btn--sm" onClick={save} disabled={!vocCaseId || !canMutate || !email || !dirty || saving} aria-busy={saving}>
          <Icon name={saving ? 'refresh-cw' : 'save'} size={13} /> {saving ? 'Saving…' : 'Save promises'}
        </button>
      </div>
    </div>
  )
}
