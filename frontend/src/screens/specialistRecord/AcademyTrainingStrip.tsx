/** Supplied LMS v3: training standing below the identity, before operational panels. */
import { useApi } from '../../api/client'
import { learnerProfileUrl, type CourseEnrollment, type LearnerProfileResponse } from '../../lib/academy-api'
import { formatLastSynced } from '../../lib/academy-sync'
import { LADDER_LABEL, LADDER_COLOR } from '../../lib/ladder-levels'
import { validityStateForEnrollment, validityExpiryForEnrollment } from '../academy/learnerProfileHelpers'
import { fmtDate } from './recordHelpers'
import './training-strip.css'

function risk(course: CourseEnrollment) {
  const validity = validityStateForEnrollment(course)
  return validity === 'Expired' ? 0 : validity === 'Expiring Soon' ? 1 : ['incomplete', 'not_started'].includes(course.ladder_level) ? 2 : 3
}

export function AcademyTrainingStrip({ specialistId, employeeCode, identityLoading = false, identityUnavailable = false, onRetryIdentity }: { specialistId: number; employeeCode?: string | null; identityLoading?: boolean; identityUnavailable?: boolean; onRetryIdentity?: () => void }) {
  const { data, loading, error, retry } = useApi<LearnerProfileResponse>(employeeCode ? learnerProfileUrl(employeeCode) : null)
  // A mismatched identity must never display another person's training.
  const profile = data && employeeCode && data.employee_code === employeeCode && (data.specialist_id == null || data.specialist_id === specialistId) ? data : null
  const pending = identityLoading || (!!employeeCode && (loading || (!data && !error)))
  const unmatched = !pending && !identityUnavailable && (!employeeCode || /^API 404:/.test(error ?? '') || (!!data && !profile))
  const failed = !pending && !unmatched && (identityUnavailable || !!error)
  const courses = profile ? [...profile.enrollments_completed, ...profile.enrollments_in_progress, ...profile.enrollments_not_started] : []
  const total = courses.reduce((sum, course) => sum + course.module_count, 0)
  const done = courses.reduce((sum, course) => sum + course.scores.filter(score => score.completed).length, 0)
  const percent = total > 0 ? Math.round(done / total * 100) : null
  const completed = profile?.enrollments_completed.length ?? 0
  const empty = !!profile && courses.length === 0
  const state = pending ? 'loading' : unmatched ? 'unmatched' : failed ? 'error' : empty ? 'empty' : 'content'
  const href = employeeCode ? `#TrainingAcademy/learner/${encodeURIComponent(employeeCode)}` : '#TrainingAcademy/learner'

  return <section className="er-training-strip" data-state={state} aria-label="TrainingAcademy training">
    <div className="er-training-head">
      <h2>TrainingAcademy training</h2>
      <span className="er-training-source">MPLE · online · {profile?.last_synced_at ? `Synced ${formatLastSynced(profile.last_synced_at)}` : 'Sync time unavailable'}</span>
      {unmatched || failed || empty ? <span className="er-training-flag">{unmatched ? 'Records not linked' : failed ? 'Service unavailable' : 'No training assigned'}</span> : null}
      <a href={unmatched ? '#TrainingAcademy/learner' : href}>{unmatched ? 'Search TrainingAcademy' : 'Open in TrainingAcademy'} ›</a>
    </div>
    {pending ? <p role="status">Loading TrainingAcademy training…</p> : unmatched ? <div className="er-training-message">
      <h3>We could not link this profile to a TrainingAcademy learner</h3>
      <p>This says nothing about this person's training. They may have completed courses that we cannot show until the records are linked.</p>
      <p>{employeeCode ? 'No matching learner was returned for this employee code.' : 'This FieldSpecialist record has no employee code to look up.'}</p>
    </div> : failed ? <div className="er-training-message" role="status">
      <h3>TrainingAcademy training is unavailable</h3><p>{identityUnavailable ? 'The FieldSpecialist identity could not be loaded, so we cannot look up their training yet.' : "The request failed, so this person's training standing is unknown right now."}</p>
      <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" onClick={identityUnavailable ? onRetryIdentity : retry}>Retry now</button>
    </div> : empty ? <div className="er-training-message"><h3>No training assigned</h3><p>This FieldSpecialist is matched to a TrainingAcademy learner record with no courses assigned.</p></div> : profile ? <>
      <div className="er-training-summary">
        <div className="er-training-percent"><strong>{percent == null ? '—' : `${percent}%`}</strong><span>Complete</span></div>
        <div><progress max="100" value={percent ?? 0} aria-label="Online modules completed" /><p>{done} of {total} modules across {courses.length} assigned courses. <strong>{completed} of {courses.length} courses</strong> complete.</p></div>
      </div>
      <div className="er-training-courses">{courses.sort((a, b) => risk(a) - risk(b) || (b.completed_at ?? b.assigned_at).localeCompare(a.completed_at ?? a.assigned_at)).slice(0, 4).map(course => {
        const expiry = validityExpiryForEnrollment(course)
        const validity = validityStateForEnrollment(course)
        return <div className="er-training-course" key={course.training_id}>
          <i style={{ background: LADDER_COLOR[course.ladder_level] }} aria-hidden="true" />
          <div><strong>{course.training_name}</strong><p>{LADDER_LABEL[course.ladder_level] ?? course.ladder_level} · {course.scores.filter(score => score.completed).length} of {course.module_count} modules{course.due_date ? ` · Due ${fmtDate(course.due_date)}` : ''}</p></div>
          {expiry ? <span className="er-training-validity" data-validity={validity} title={`Valid until ${fmtDate(expiry)}`}>{validity}</span> : <span className="er-training-no-cert">{validity === 'Not attained' ? 'Not yet attained' : 'No certificate validity supplied'}</span>}
        </div>
      })}</div>
      {courses.length > 4 ? <p className="er-training-more">Showing 4 of {courses.length} courses, ordered by risk then recency. <a href={href}>View all courses</a></p> : null}
    </> : null}
    <p className="er-training-foot">Online assignments from TrainingAcademy. Module counts include content and assessments. In-person attempts remain in Training record below.</p>
  </section>
}
