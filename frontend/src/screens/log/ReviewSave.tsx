import { buildSessionBody, isCompleteAttendee } from "./logHelpers"
import { SummaryBullets } from '../../components/SummaryBullets'
import { summaryPoints } from '../../lib/summary'
import { useState } from 'react'
import { enqueueSession } from '../../lib/offlineOutbox'
import { composeLogSentence } from './composeLogSentence'
import { type AttendeeDraft } from './PeopleStep'
import type { CourseKind, PlaceKind } from '../../api/log'


export type ReviewSaveProps = {
  waveId?: number | null
  placeId: number
  placeKind: PlaceKind
  placeLabel: string
  courseName: string
  courseKind: CourseKind
  maxScore: number | null
  entryMode: 'field' | 'training_centre'
  occurredAt: string
  trainerSpecialistId: number | null
  trainerName: string
  trainerEmpId: string
  attendees: AttendeeDraft[]
  online: boolean
  onQueued: (clientRef: string) => void
}

export function ReviewSave(props: ReviewSaveProps) {
  const [queued, setQueued] = useState<string | null>(null)
  const selected = props.attendees.filter(a => a.ticked)
  const invalidDate = props.occurredAt < '2026-01-01'
  const incomplete = selected.filter(a => !isCompleteAttendee(a, props.courseKind, props.maxScore)).length
  const canSave = !queued && !invalidDate && incomplete === 0 && (props.waveId == null || selected.length > 0)
  const save = () => {
    if (!canSave) return
    const clientRef = crypto.randomUUID()
    enqueueSession(buildSessionBody({ ...props, attendees: selected }, clientRef))
    setQueued(clientRef)
    props.onQueued(clientRef)
  }
  return (
    <section className="log-step">
      <div className="log-label">Step 4 of 4 · Review and save</div>
      <SummaryBullets items={summaryPoints(props.online ? composeLogSentence('field', {
        'place-label': props.placeLabel,
        'occurred-label': props.occurredAt,
        'course-label': props.courseName,
        'trainer-name': props.trainerName,
        'trainer-emp-id': props.trainerEmpId,
        'present-n': selected.length,
        'tested-n': selected.filter(a => a.attended).length,
        'passed-n': selected.filter(a => a.result === 'pass').length,
        'failed-n': selected.filter(a => a.result === 'fail').length,
        'queued-n': '—',
        'synced-n': '—',
      }) : composeLogSentence('offline'))} />
      {invalidDate && <div className="log-error">occurred_at before 2026-01-01</div>}
      {incomplete > 0 && <div className="log-error">{incomplete} people still need a result</div>}
      {selected.map(a => <div className="log-review-row" key={a.specialist_id}>{a.name} · {a.attended ? (a.result ?? '—') : 'absent'} · {a.score ?? '—'}</div>)}
      <button className="log-save" type="button" disabled={!canSave} onClick={save}>{queued ? 'Queued on this device' : 'Save'}</button>
    </section>
  )
}
