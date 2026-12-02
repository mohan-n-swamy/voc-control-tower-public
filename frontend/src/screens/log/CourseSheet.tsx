import { useState } from 'react'
import { useCourses, type LogCourse } from '../../api/log'

export function CourseSheet({ onPick }: { onPick: (course: LogCourse) => void }) {
  const [q, setQ] = useState('')
  const { data, error, loading } = useCourses()
  const courses = (data?.courses ?? []).filter(c => c.course_name.toLowerCase().includes(q.toLowerCase()))
  const certifying = courses.filter(c => c.kind === 'certifying')
  const other = courses.filter(c => c.kind === 'non_certifying')
  return (
    <section className="log-step">
      <div className="log-label">Step 2 of 4 · Course</div>
      <input className="log-input" value={q} onChange={e => setQ(e.target.value)} placeholder="Search a course" />
      {error && <div className="log-error">{error}</div>}
      {loading && <div className="log-empty">—</div>}
      <div className="log-overline">Certifying · you are registered to facilitate these</div>
      {certifying.map(course => (
        <button className="log-row-button" type="button" key={course.course_name} onClick={() => onPick(course)}>
          <span><strong>{course.course_name}</strong><small>valid {course.validity_months ?? '—'} months · marks out of {course.max_score ?? '—'}</small></span>
        </button>
      ))}
      <div className="log-divider">Non-certifying · no validity</div>
      <div className="log-noncert-grid">
        {other.map(course => <button type="button" key={course.course_name} onClick={() => onPick(course)}>{course.course_name}</button>)}
      </div>
    </section>
  )
}
