// V2-LOG C9d — Today at this place: sessions + attendees; superseded rows stay
// listed and struck (E5); Correct only on the current tip. CSV/PNG floor (C10).
// Design: specs/217-specialist-360-v2/design/V2-LOG.html states 1 and 4.
// design-gate: ignore — vendored pack in specs/217-specialist-360-v2/design/.
import { useRef, useState } from 'react'
import { downloadSessionsCsv, useTodaySessions, type CourseKind, type LogAttendee, type LogSession } from '../../api/log'
import { downloadElementAsPng } from '../../lib/export-utils'
import { fmtIST } from '../../lib/time'
import { CorrectSheet } from './CorrectSheet'

function attendeeLine(a: LogAttendee): string {
  const result = a.attended ? (a.result ?? '—') : 'absent'
  const score = a.score !== null ? ` · ${a.score}` : ''
  return `${a.name ?? '—'} · ${result}${score}`
}

export function TodaySessions({
  placeId,
  placeLabel,
  day,
  courseKind,
  maxScore,
  online,
}: {
  placeId: number
  placeLabel: string
  day: string
  courseKind: CourseKind
  maxScore: number | null
  online: boolean
}) {
  const { data, error, loading, reload } = useTodaySessions(placeId, day)
  const [correcting, setCorrecting] = useState<{ attendee: LogAttendee; session: LogSession } | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const sessions = data?.sessions ?? []

  const exportPng = () => {
    if (!listRef.current) return
    void downloadElementAsPng(listRef.current, `log-${placeId}-${day}.png`, { footer: false, asOf: data?.as_of ?? null })
  }

  return (
    <details className="log-today">
      <summary>
        Today at this place
        <span className="log-caption">{loading ? '—' : `${sessions.length} sessions`}</span>
      </summary>
      <div className="log-today-body" ref={listRef}>
        {error && <div className="log-error">{error}</div>}
        {!loading && !error && sessions.length === 0 && <div className="log-empty">No sessions logged here today.</div>}
        {sessions.map(s => (
          <div key={s.session_id}>
            <div className="log-session-head">
              <span>{fmtIST(s.occurred_at)} · {s.course_name}</span>
              <span className="log-chip">{s.state_alias}</span>
              <span className="log-caption" style={{ flexBasis: '100%' }}>
                attended {s.counts.attended} · passed {s.counts.passed} · failed {s.counts.failed}
                {' '}· {s.attendees.length} attendee rows below
              </span>
            </div>
            {s.attendees.map(a => {
              const struck = a.state_code === 4260
              const isTip = a.superseded_by_id === null && a.attendance_id !== null
              return (
                <div className="log-attendee-row" key={`${a.attendance_id ?? a.specialist_id}`}>
                  <span className={struck ? 'log-struck' : ''}>{attendeeLine(a)}</span>
                  {struck && (
                    <span className="log-caption">superseded by #{a.superseded_by_id} · {a.void_reason ?? '—'}</span>
                  )}
                  {isTip && (
                    <button
                      type="button"
                      className="log-correct-btn"
                      onClick={() => setCorrecting({ attendee: a, session: s })}
                    >
                      Correct
                    </button>
                  )}
                </div>
              )
            })}
          </div>
        ))}
        {/* PNG footer — place · as-of · course (C10). */}
        <div className="log-caption">
          {placeLabel} · data as of {data?.as_of ?? '—'}{sessions[0] ? ` · ${sessions[0].course_name}` : ''}
        </div>
        {notice && <div className="log-caption">{notice}</div>}
        <div className="log-export-row">
          <button type="button" onClick={() => downloadSessionsCsv(placeId, day)}>CSV</button>
          <button type="button" onClick={exportPng}>PNG</button>
        </div>
      </div>
      {correcting && (
        <CorrectSheet
          attendee={correcting.attendee}
          courseKind={courseKind}
          maxScore={maxScore}
          online={online}
          onClose={() => setCorrecting(null)}
          onDone={outcome => {
            setCorrecting(null)
            if (outcome === 'conflict') setNotice("Already corrected — here's the latest.")
            if (outcome === 'queued') setNotice('Correction queued on this device.')
            reload()
          }}
        />
      )}
    </details>
  )
}
