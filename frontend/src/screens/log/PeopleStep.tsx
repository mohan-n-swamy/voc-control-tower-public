import { isCompleteAttendee } from "./logHelpers"
import { useEffect } from 'react'
import { usePlacePeople, type CourseKind, type LogPerson } from '../../api/log'

export type AttendeeDraft = LogPerson & {
  ticked: boolean
  attended: boolean
  result: 'pass' | 'fail' | 'done' | null
  score: number | null
  remark: string | null
}


function chipText(p: AttendeeDraft): string {
  if (p.due_state === 'valid' && p.expires_on) return `Valid to ${p.expires_on}`
  if (p.due_state === 'failed' && p.failed_on) return `Failed ${p.failed_on}`
  return p.due_state ?? '—'
}

export function PeopleStep({
  placeId,
  courseName,
  courseKind,
  maxScore,
  value,
  onChange,
  rosterSource,
  onPickAnotherPlace,
  onSearchFleet,
}: {
  placeId: number
  courseName: string
  courseKind: CourseKind
  maxScore: number | null
  entryMode: 'field' | 'training_centre'
  value: AttendeeDraft[]
  onChange: (next: AttendeeDraft[]) => void
  rosterSource: 'hub_specialists' | 'manual' | 'fleet_search'
  onPickAnotherPlace?: () => void
  onSearchFleet?: () => void
}) {
  const people = usePlacePeople(rosterSource === 'hub_specialists' ? placeId : null, courseName)
  useEffect(() => {
    if (rosterSource !== 'hub_specialists' || !people.data) return
    if (value.length > 0) return
    onChange(people.data.people.map(p => ({ ...p, ticked: true, attended: true, result: null, score: null, remark: null })))
  }, [people.data, onChange, rosterSource, value.length])

  const rows = value
  if (people.error) return <div className="log-error">{people.error}</div>
  if (!people.loading && rows.length === 0) return (
    <div className="log-empty">
      <p>{rosterSource === 'manual' ? 'No confirmed members in this wave.' : rosterSource === 'fleet_search' ? 'Search the fleet above to add people.' : 'No FieldSpecialist are at this hub today. Pick another place or search a name.'}</p>
      {rosterSource === 'hub_specialists' && <>
        <p className="log-caption">The hub lead owns today's scheduling.</p>
        {onPickAnotherPlace && <button type="button" className="log-row-button" onClick={onPickAnotherPlace}>Pick another place</button>}
        {onSearchFleet && <button type="button" className="log-row-button" onClick={onSearchFleet}>Search a name across the fleet</button>}
      </>}
    </div>
  )

  const setRow = (specialistId: number, patch: Partial<AttendeeDraft>) => {
    onChange(rows.map(r => r.specialist_id === specialistId ? { ...r, ...patch } : r))
  }

  return (
    <section className="log-step">
      <div>
        <div className="log-label">Step 3 of 4 · {rosterSource === 'manual' ? 'Confirmed wave members' : rosterSource === 'fleet_search' ? 'Selected people' : 'People here today'}</div>
        <div className="log-caption">{rosterSource === 'manual' ? 'Mark each member’s result or absence. Wave membership does not record attendance.' : rosterSource === 'fleet_search' ? 'Mark each selected person’s result or absence.' : 'Scheduler tasks, roster fallback'}</div>
      </div>
      {rows.map(row => {
        const complete = isCompleteAttendee(row, courseKind, maxScore)
        return (
          <article className={`log-person ${row.ticked ? 'is-ticked' : ''} ${!complete ? 'needs-result' : ''}`} key={row.specialist_id}>
            <button
              type="button"
              className="log-person-main"
              onClick={() => setRow(row.specialist_id, row.ticked ? { ticked: false, attended: false, result: null, score: null, remark: null } : { ticked: true, attended: true })}
            >
              <span>
                <strong>{row.name}</strong> <code>{row.emp_id}</code>
                <span className="log-chip-row">
                  <span className="log-chip">{chipText(row)}</span>
                  {row.is_hmo && <span className="log-chip is-info">HMO</span>}
                </span>
              </span>
              <span className="log-tick">{row.ticked ? '✓' : '+'}</span>
            </button>
            {row.ticked && (
              <div className="log-controls">
                <button type="button" className={!row.attended ? 'is-selected' : ''} onClick={() => setRow(row.specialist_id, { attended: false, result: null, score: null, remark: null })}>Absent</button>
                {courseKind === 'certifying' ? (
                  <>
                    <button type="button" className={row.result === 'pass' ? 'is-pass' : ''} onClick={() => setRow(row.specialist_id, { attended: true, result: 'pass' })}>Pass</button>
                    <button type="button" className={row.result === 'fail' ? 'is-fail' : ''} onClick={() => setRow(row.specialist_id, { attended: true, result: 'fail' })}>Fail</button>
                  </>
                ) : (
                  <button type="button" className={row.result === 'done' ? 'is-pass' : ''} onClick={() => setRow(row.specialist_id, { attended: true, result: 'done' })}>Done</button>
                )}
                <label className="log-score">marks out of {maxScore ?? '—'}<input type="number" min={0} max={maxScore ?? undefined} value={row.score ?? ''} onChange={e => setRow(row.specialist_id, { score: e.target.value === '' ? null : Number(e.target.value) })} /></label>
                <textarea placeholder="Remark" value={row.remark ?? ''} onChange={e => setRow(row.specialist_id, { remark: e.target.value })} />
              </div>
            )}
          </article>
        )
      })}
    </section>
  )
}
