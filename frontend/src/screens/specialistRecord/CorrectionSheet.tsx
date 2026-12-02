/**
 * V2-specialist C8a/C8b — CorrectionSheet: ITV-4 append-only supersession, void | re_attribute.
 * Uses the state-2 sheet pattern of specs/217-specialist-360-v2/design/V2-specialist.html.
 * design-gate: ignore — implements the vendored pack in specs/217-specialist-360-v2/design/.
 *
 * Re-attribute target comes from the LIVE FieldSpecialist search (the same
 * /v1/specialist/_search the shell search uses — reuse, no second search, C8b), never a
 * typed free-text id. Equal-self is blocked client-side AND 422s server-side.
 */
import { useEffect, useState } from 'react'
import { apiFetch } from '../../api/client'
import { correctIntervention, type CorrectMode, type InterventionRow } from '../../api/specialistRecord'
import { fmtDay } from './recordHelpers'
import { SheetShell } from './SheetShell'

interface PickerResult {
  specialist_id: number
  name: string | null
  emp_id: string | null
  hub_name: string | null
  status: string | null
}

export function CorrectionSheet({
  specialistId,
  row,
  onClose,
  onDone,
}: {
  specialistId: number
  row: InterventionRow
  onClose: () => void
  onDone: () => void
}) {
  const [mode, setMode] = useState<CorrectMode>('void')
  const [reason, setReason] = useState('')
  const [correctedOn, setCorrectedOn] = useState('')
  const [correctedType, setCorrectedType] = useState('')
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<PickerResult[]>([])
  const [target, setTarget] = useState<PickerResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (mode !== 're_attribute' || query.trim().length < 2) { setResults([]); return }
    const ac = new AbortController()
    const t = setTimeout(() => {
      apiFetch<{ results: PickerResult[] }>(`/specialist-360/v1/specialist/_search?q=${encodeURIComponent(query.trim())}`, ac.signal)
        .then(r => setResults((r.results ?? []).filter(x => x.specialist_id !== specialistId).slice(0, 8)))
        .catch(() => { /* picker search failure surfaces as an empty list */ })
    }, 250)
    return () => { clearTimeout(t); ac.abort() }
  }, [mode, query, specialistId])

  const submit = async () => {
    setError(null)
    if (!reason.trim()) { setError('A reason is required — the correction is dated, attributed and carries it.'); return }
    if (mode === 're_attribute' && !target) { setError('Pick the FieldSpecialist this intervention belongs to.'); return }
    setBusy(true)
    try {
      await correctIntervention(specialistId, row.intervention_id, {
        mode,
        void_reason: reason.trim(),
        corrected_occurred_on: mode === 'void' && correctedOn ? correctedOn : null,
        corrected_type: mode === 'void' && correctedType.trim() ? correctedType.trim() : null,
        target_specialist_id: mode === 're_attribute' ? target?.specialist_id ?? null : null,
      })
      onDone()
    } catch (e) {
      setError(String((e as Error)?.message ?? e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <SheetShell
      overline="Append-only correction · ITV-4"
      title="Correct this intervention"
      intro={`${row.type} · ${fmtDay(row.occurred_on)}. The original row stays, struck, with "corrected on …"; a superseding row is written. Nothing is edited in place.`}
      onClose={onClose}
      foot="Logging an intervention is not a sheet here. The Log intervention button opens the offline training record with this person pre-ticked, so every training write lands in one place."
    >
      <div className="er-mode" role="group" aria-label="Correction mode">
        <button type="button" aria-pressed={mode === 'void'} onClick={() => setMode('void')}>Void</button>
        <button type="button" aria-pressed={mode === 're_attribute'} onClick={() => setMode('re_attribute')}>Re-attribute</button>
      </div>
      <label className="ui-field">
        <span className="ui-field__label">Why is this corrected?</span>
        <textarea className="ui-input" rows={3} value={reason} onChange={e => setReason(e.target.value)} placeholder="Recorded against both rows and shown on hover" />
      </label>
      {mode === 'void' ? (
        <>
          <label className="ui-field">
            <span className="ui-field__label">Corrected date (optional)</span>
            <input className="ui-input" type="date" value={correctedOn} onChange={e => setCorrectedOn(e.target.value)} />
          </label>
          <label className="ui-field">
            <span className="ui-field__label">Corrected course / type (optional)</span>
            <input className="ui-input" value={correctedType} onChange={e => setCorrectedType(e.target.value)} placeholder={row.type} />
          </label>
        </>
      ) : (
        <div className="er-picker">
          <label className="ui-field">
            <span className="ui-field__label">Whose intervention is this?</span>
            <input className="ui-input" value={query} onChange={e => setQuery(e.target.value)} placeholder="Name, FieldSpecialist ID, emp ID — live search" />
            <span className="ui-field__hint">The target must resolve from the live register; a typed id alone is not accepted.</span>
          </label>
          <div className="er-picker-results">
            {results.map(r => (
              <button key={r.specialist_id} type="button" aria-pressed={target?.specialist_id === r.specialist_id} onClick={() => setTarget(r)}>
                {r.name ?? '—'} · <span className="er-mono-inline">{r.emp_id ?? '—'}</span> · {r.hub_name ?? '—'} · FieldSpecialist {r.specialist_id}
              </button>
            ))}
            {query.trim().length >= 2 && results.length === 0 ? <span className="er-cap">No live match.</span> : null}
          </div>
        </div>
      )}
      {error ? <span className="ui-field__error">{error}</span> : null}
      <div className="er-sheet-actions">
        <button type="button" className="ui-btn ui-btn--secondary" onClick={onClose} disabled={busy}>Cancel</button>
        <button type="button" className="ui-btn ui-btn--primary" onClick={submit} disabled={busy}>
          {mode === 'void' ? 'Supersede the row' : 'Re-attribute the row'}
        </button>
      </div>
    </SheetShell>
  )
}
