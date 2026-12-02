// C5 — create-wave sheet (design state 2). Cohort type · scope · selection
// window (floor 1 Jan 2026) · training date. No measurement-exclusion field
// exists on this sheet or in the contract (R36); the note states it in the
// permitted negation-free form (PROMPT-AUDIT.md:66 — the copy carries no such token).
// Course + delivery are contract-required extras (POST /v1/waves needs
// delivery_mode; the wave's MPLE column needs a TrainingAcademy course) — a recorded
// deviation from the artboard, which draws neither.
import { useRef, useState } from 'react'
import { useApi } from '../../api/client'
import {
  coursesUrl,
  createWave,
  type CohortType,
  type CoursesResponse,
  type CreateWaveResponse,
  type DeliveryMode,
} from '../../api/waves'

const COHORT_OPTIONS: Array<{ value: CohortType; label: string }> = [
  { value: 'hematoma', label: 'Hematoma' },
  { value: 'paediatric', label: 'Pediatric' },
  { value: 'difficult_vein', label: 'Difficult vein' },
  { value: 'geriatric', label: 'Geriatric' },
  { value: 'post_induction_refresher', label: 'Post-induction refresher' },
  { value: 'painful_prick_vpp', label: 'Painful prick (VPP)' },
]

export function CreateWaveSheet({ city, onClose, onCreated, candidateIds = [], initialCohortType, initialSelectionRule = '', beforeCreate }: {
  city: string | null
  onClose: () => void
  onCreated: (r: CreateWaveResponse) => void
  candidateIds?: number[]
  initialCohortType?: CohortType | null
  initialSelectionRule?: string
  beforeCreate?: () => void
}): React.JSX.Element {
  const [cohortType, setCohortType] = useState<CohortType>(initialCohortType ?? 'hematoma')
  const [scope, setScope] = useState('national')
  const [since, setSince] = useState('2026-01-01')
  const [until, setUntil] = useState('')
  const [trainedOnPlanned, setTrainedOnPlanned] = useState('')
  const [selectionRule, setSelectionRule] = useState(initialSelectionRule)
  const [courseName, setCourseName] = useState('')
  const [deliveryMode, setDeliveryMode] = useState<DeliveryMode>('online')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const courses = useApi<CoursesResponse>(coursesUrl)
  const savingRef = useRef(false)

  const course = courses.data?.courses.find(c => c.course_name === courseName)
  const effectiveMode = course?.delivery_mode ?? deliveryMode

  const canCreate = !saving && (!courseName || !!course?.delivery_mode) && !!selectionRule.trim() && !!since && !!until && since >= '2026-01-01' && since <= until
  const close = () => { if (!savingRef.current) onClose() }

  async function create() {
    if (!canCreate || savingRef.current) return
    savingRef.current = true
    setSaving(true)
    setError(null)
    try {
      beforeCreate?.()
      const r = await createWave({
        cohort_type: cohortType,
        scope,
        delivery_mode: effectiveMode,
        course_name: courseName || null,
        selection_window_start: since,
        selection_window_end: until,
        selection_rule: selectionRule.trim(),
        trained_on_planned: trainedOnPlanned || null,
        candidate_specialist_ids: candidateIds,
      })
      onCreated(r)
    } catch (e) {
      setError(String((e as Error)?.message ?? e))
    } finally {
      savingRef.current = false
      setSaving(false)
    }
  }

  return (
    <>
      <div className="wv-overlay" onClick={close} />
      <aside className="wv-sheet" role="dialog" aria-labelledby="create-wave-title">
        <div>
          <div className="wv-sheet-overline">New wave</div>
          <h2 id="create-wave-title">Create a wave</h2>
          {candidateIds.length > 0 && <p className="wv-note">{candidateIds.length} reviewed candidates will be added as provisional members. Confirming membership and recording training are separate steps.</p>}
        </div>
        <div className="ui-field">
          <span className="ui-field__label">Cohort type</span>
          <select aria-label="Cohort type" className="ui-input" value={cohortType} disabled={saving || !!initialCohortType} onChange={e => setCohortType(e.target.value as CohortType)}>
            {COHORT_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </div>
        <div className="ui-field">
          <span className="ui-field__label">Scope</span>
          <select aria-label="Scope" className="ui-input" value={scope} disabled={saving} onChange={e => setScope(e.target.value)}>
            <option value="national">National</option>
            <option value={city ?? ''} disabled={!city}>{city ? `City · ${city}` : 'City · —'}</option>
          </select>
        </div>
        <div className="wv-field-row">
          <div className="ui-field">
            <span className="ui-field__label">Selection window, since</span>
            <input aria-label="Selection window, since" type="date" className="ui-input" min="2026-01-01" value={since} disabled={saving} onChange={e => setSince(e.target.value)} />
            <span className="ui-field__hint">Floor is 1 Jan 2026. Earlier dates are not selectable.</span>
          </div>
          <div className="ui-field">
            <span className="ui-field__label">Until</span>
            <input aria-label="Until" type="date" className="ui-input" min="2026-01-01" value={until} disabled={saving} onChange={e => setUntil(e.target.value)} />
          </div>
        </div>
        <div className="ui-field">
          <span className="ui-field__label">Planned training date (optional)</span>
          <input aria-label="Planned training date" type="date" className="ui-input" value={trainedOnPlanned} disabled={saving} onChange={e => setTrainedOnPlanned(e.target.value)} />
        </div>
        <div className="ui-field">
          <span className="ui-field__label">Selection rule</span>
          <input aria-label="Selection rule" className="ui-input" placeholder="Why these members were selected" value={selectionRule} disabled={saving} onChange={e => setSelectionRule(e.target.value)} />
          <span className="ui-field__hint">Describe the selection criteria. This is saved with the wave.</span>
        </div>
        <div className="wv-field-row">
          <div className="ui-field">
            <span className="ui-field__label">Course (TrainingAcademy)</span>
            <select aria-label="Course (TrainingAcademy)" className="ui-input" value={courseName} disabled={saving} onChange={e => setCourseName(e.target.value)}>
              <option value="">Choose later — required before recording training</option>
              {courses.data?.courses.map(c => <option key={c.course_name} value={c.course_name} disabled={!c.delivery_mode}>{c.course_name}</option>)}
            </select>
          </div>
          <div className="ui-field">
            <span className="ui-field__label">Delivery</span>
            <select aria-label="Delivery" className="ui-input" value={effectiveMode} disabled={saving || !!courseName} onChange={e => setDeliveryMode(e.target.value as DeliveryMode)}>
              <option value="online">Online (MPLE)</option>
              <option value="in_person">In person</option>
            </select>
          </div>
        </div>
        {courses.error && <p className="wv-error">{courses.error}</p>}
        <div className="wv-sheet-note">Nothing here withholds anyone for measurement. Everyone who qualifies can be trained; the not-selected candidates are the comparator.</div>
        {error && <p className="wv-error">{error}</p>}
        <div className="wv-sheet-actions">
          <button type="button" className="ui-btn ui-btn--secondary" disabled={saving} onClick={close}>Cancel</button>
          <button type="button" className="ui-btn ui-btn--primary" disabled={!canCreate} onClick={create}>Create</button>
        </div>
      </aside>
    </>
  )
}
