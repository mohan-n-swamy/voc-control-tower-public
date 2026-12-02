import { useRef, useState } from 'react'
import { useApi } from '../../api/client'
import { configureWaveCourse, coursesUrl, type CoursesResponse, type WaveRow } from '../../api/waves'

// Reuses the course selection and sheet from the existing wave create flow.
export function WaveCourseSheet({ wave, onClose, onSaved }: {
  wave: WaveRow; onClose: () => void; onSaved: () => void
}): React.JSX.Element {
  const courses = useApi<CoursesResponse>(coursesUrl)
  const [name, setName] = useState(wave.course_name ?? '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const savingRef = useRef(false)
  const options = courses.data?.courses.filter(c => c.delivery_mode === wave.delivery_mode) ?? []
  const valid = options.some(c => c.course_name === name) && name !== wave.course_name
  const close = () => { if (!savingRef.current) onClose() }
  async function save() {
    if (!valid || savingRef.current) return
    savingRef.current = true
    setSaving(true)
    setError(null)
    try {
      await configureWaveCourse(wave.wave_id, name)
      onSaved()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      savingRef.current = false
      setSaving(false)
    }
  }
  return <>
    <div className="wv-overlay" onClick={close} />
    <aside className="wv-sheet" role="dialog" aria-labelledby="wave-course-title">
      <h2 id="wave-course-title">Configure course</h2>
      <label className="ui-field">
        <span className="ui-field__label">Course (TrainingAcademy)</span>
        <select className="ui-input" value={name} disabled={saving} onChange={e => setName(e.target.value)}>
          <option value="">Choose a course</option>
          {options.map(c => <option key={c.course_name} value={c.course_name}>{c.course_name}</option>)}
        </select>
      </label>
      <p className="wv-note">Delivery: {wave.delivery_mode === 'in_person' ? 'In person' : 'Online (MPLE)'}. The course cannot change after a training session is saved.</p>
      {courses.loading && <p className="wv-note">Loading courses…</p>}
      {!courses.loading && courses.data && options.length === 0 && <p className="wv-note">No compatible courses configured. Add one in TrainingAcademy Course config.</p>}
      {(error || courses.error) && <p className="wv-error" role="alert">{error || courses.error}</p>}
      <div className="wv-sheet-actions">
        <button type="button" className="ui-btn ui-btn--secondary" disabled={saving} onClick={close}>Cancel</button>
        <button type="button" className="ui-btn ui-btn--primary" disabled={!valid || saving} onClick={save}>Save course</button>
      </div>
    </aside>
  </>
}
