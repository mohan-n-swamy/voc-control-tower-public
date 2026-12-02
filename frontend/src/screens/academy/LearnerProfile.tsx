// LearnerProfile.tsx — TrainingAcademy learner view (section id="learner")
//
// Renders one learner's profile: identity card (9 facts) + 6 aggregate tiles
// + completion bar + ladder legend, then four course sections (not started,
// incomplete, completed, assignment history), each with a 9-column table and
// module-detail expanders.
//
// Structure extracted directly from the design mock's renderLearner() function.
// Data shapes taken from the API contract (academy-api.ts).
// Ladder states are keyed by id, never compared by string (states-as-numbers
// tenet: mig-177 rename broke 41 predicates that did the latter).

import { useRef, useState } from 'react'
import { useApi } from '../../api/client'
import FreshnessLabel from '../../components/FreshnessLabel'
import { useSyncFreshness } from '../../lib/useSyncFreshness'
import { CopyExportButtons } from '../../components/CopyExportButtons'
import { SummaryBullets } from '../../components/SummaryBullets'
import { formatLastSynced } from '../../lib/academy-sync'
import { LADDER_LABEL } from '../../lib/ladder-levels'
import { LearnerSearchControl } from './LearnerSearchControl'
import { AcademyShell, GKAvatar, GKLoading, useLadderColorMap } from './academyKit'
import { TrainingRecordBlock } from '../specialistRecord/TrainingRecordBlock'
import './academy-design.css'
import '../specialistRecord/app-ds.css'
import '../specialistRecord/record.css'
import type {
  LearnerProfileResponse,
  CourseEnrollment,
  OrgKPI,
} from '../../lib/academy-api'
import {
  learnerProfileUrl,
  summaryUrl,
  fmtDoj,
  displayOrDash,
} from '../../lib/academy-api'
import {
  LEARNER_PROFILE_EXPORT_HEADERS,
  completedModulesCount,
  learnerProfileExportRows,
  hasAnyEnrollments,
  validityExpiryForEnrollment,
  validityStateForEnrollment,
} from './learnerProfileHelpers'

/** Mock's health(p) function — maps completion % to meter class. */
function health(pct: number): 0 | 1 | 2 {
  if (pct > 90) return 2
  if (pct > 70) return 1
  return 0
}

/** Mock's NA sentinel. */
const NA = 'Not available'

function pctOf(part: number, whole: number): number {
  return whole > 0 ? Math.round((part / whole) * 100) : 0
}

/** Wraps text at @ to prevent overflow (golden rule 2). */
function WrapAt({ value }: { value: string | null | undefined }): JSX.Element {
  const text = displayOrDash(value)
  const at = text.indexOf('@')
  if (at < 0) return <>{text}</>
  return (
    <>
      {text.slice(0, at)}
      <wbr />
      {text.slice(at)}
    </>
  )
}

/** Numeric cell from the mock's template. */
function NumCell({ value }: { value: number | null | undefined }): JSX.Element {
  if (value === null || value === undefined) {
    return <td className="c cnum na" title={NA}>NA</td>
  }
  return <td className="c cnum num">{value}</td>
}

/** One course row + module expander (mock's courseRows L1366). */
function CourseRow({ course, rowId }: { course: CourseEnrollment; rowId: string }): JSX.Element {
  const [open, setOpen] = useState(false)
  const ladderColors = useLadderColorMap()
  const rung = course.ladder_level
  const colour = ladderColors[rung] ?? ladderColors.not_started
  const label = LADDER_LABEL[rung] ?? rung
  const done = completedModulesCount(course)
  const pct = Math.max(0, Math.min(100, course.completion_pct))
  const validity = validityStateForEnrollment(course)
  const expiry = validityExpiryForEnrollment(course)
  const validityText = expiry ? `${validity}, expires ${fmtDoj(expiry)}` : validity
  const isValid = validity === 'Valid' || validity === 'Permanent'
  const completedOn = course.completed_at ? fmtDoj(course.completed_at) : null
  const moduleCount = course.scores.length

  return (
    <>
      <tr>
        <td>
          <div className="cname">
            <i style={{ background: colour }} />
            <div>
              <b>{course.training_name}</b>
              <u className="num">{done} of {course.module_count} modules completed</u>
            </div>
          </div>
        </td>
        <td><span className="lad" style={{ color: colour }}>{label}</span></td>
        <td className="c num">{fmtDoj(course.assigned_at)}</td>
        <td><span className={`val ${isValid ? 'ok' : 'no'}`}>{validityText}</span></td>
        {completedOn
          ? <td className="c cnum num">{completedOn}</td>
          : <td className="c cnum na" title="Not completed yet">Not completed</td>}
        <td className="c">
          <div className="cpct">
            <b className="num">{pct}%</b>
            <div className="meter" role="progressbar" aria-label={`Completion ${pct}%`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}>
              <i className={`h${health(pct)}`} style={{ width: `${pct}%` }} />
            </div>
          </div>
        </td>
        <NumCell value={course.avg_score} />
        <NumCell value={course.attempts} />
        <td className="c">
          {moduleCount ? (
            <button
              type="button"
              className={`modbtn${open ? ' on' : ''}`}
              aria-expanded={open}
              aria-controls={`mods-${rowId}`}
              title={`${open ? 'Hide' : 'Show'} module by module progress`}
              onClick={() => setOpen((v) => !v)}
            >
              {open ? 'Hide' : 'Show'} <b>{moduleCount}</b> modules <span className="cv" aria-hidden="true">▾</span>
            </button>
          ) : (
            <span className="cnum na" title={NA}>NA</span>
          )}
        </td>
      </tr>
      <tr className={`mrow${open ? ' open' : ''}`} id={`mods-${rowId}`}>
        <td colSpan={9}>
          <div className="mlist">
            {course.scores.map((score, i) => (
              <div className="mitem" key={`${rowId}-m${i}`}>
                <span>{score.module_name}</span>
                <em className={score.completed ? 'done' : 'pending'}>
                  {score.completed ? 'Done' : 'Pending'}
                </em>
              </div>
            ))}
          </div>
        </td>
      </tr>
    </>
  )
}

const COURSE_HEAD = (
  <thead>
    <tr>
      <th>Course</th>
      <th>Ladder</th>
      <th className="c">Assigned on</th>
      <th>Certificate validity</th>
      <th className="c">Completed on</th>
      <th className="c">Completion</th>
      <th className="c">Avg score</th>
      <th className="c">Attempts</th>
      <th className="c">Modules</th>
    </tr>
  </thead>
)

/** Course section — omitted if empty (mock's sect L1378). */
function Section({
  title,
  note,
  courses,
  keyPrefix,
}: {
  title: string
  note: string
  courses: CourseEnrollment[]
  keyPrefix: string
}): JSX.Element | null {
  if (!courses.length) return null
  const headingId = `lp-sec-${keyPrefix}`
  return (
    <div className="card sec">
      <div className="sech">
        <h2 id={headingId}>{title} ({courses.length})</h2>
        <em>{note}</em>
      </div>
      {keyPrefix === 'ah' && (
        <div className="sub" style={{ padding: '3px 15px 0' }}>
          Status and completion above use only each course&apos;s latest wave. Courses are
          reassigned as a refresher six months after the previous wave.
        </div>
      )}
      <div className="cdwrap">
        <table className="ctab" aria-labelledby={headingId}>
          {COURSE_HEAD}
          <tbody>
            {courses.map((course, i) => (
              <CourseRow
                key={`${keyPrefix}-${course.training_id}-${course.assigned_at}-${i}`}
                course={course}
                rowId={`${keyPrefix}-${i}`}
              />
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

/** One aggregate tile — always pairs % with absolute count (rule 9). */
function Tile({
  label,
  value,
  sub,
  suffix,
  subColor,
}: {
  label: string
  value: number | string
  sub: string
  suffix?: string
  subColor?: string
}): JSX.Element {
  return (
    <div className="lpa" title={`${label}: ${sub}`}>
      <h4>{label}</h4>
      <div className="v num">{value}{suffix ? <small>{suffix}</small> : null}</div>
      <div className="s" style={subColor ? { color: subColor } : undefined}>{sub}</div>
    </div>
  )
}

export default function LearnerProfile({ employeeCode }: { employeeCode: string | null }): JSX.Element {
  const pngTarget = useRef<HTMLDivElement>(null)
  const summary = useApi<OrgKPI>(summaryUrl())
  const url = employeeCode ? learnerProfileUrl(employeeCode) : null
  const { data, error, loading, retry } = useApi<LearnerProfileResponse>(url)
  const profile = data?.employee_code === employeeCode ? data : null
  const freshness = useSyncFreshness(profile?.last_synced_at ?? summary.data?.last_synced_at ?? null)

  const hasCourses = profile
    ? hasAnyEnrollments(
        profile.enrollments_completed,
        profile.enrollments_in_progress,
        profile.enrollments_not_started,
      )
    : false

  const renderBody = (profile: LearnerProfileResponse): JSX.Element => {
    const completed = profile.enrollments_completed
    const inProgress = profile.enrollments_in_progress
    const notStarted = profile.enrollments_not_started
    const current = [...completed, ...inProgress, ...notStarted]
    const assigned = current.length

    const modulesTotal = current.reduce((s, c) => s + c.module_count, 0)
    const modulesDone = current.reduce((s, c) => s + completedModulesCount(c), 0)
    const expertCertified = current.filter((c) => c.ladder_level === 'expert_certified').length
    const validCerts = current.filter((c) => ['Valid', 'Permanent'].includes(validityStateForEnrollment(c))).length

    // Segments for the split bar — CSS vars manage colors for theme consistency
    const segments: Array<[string, number]> = [
      ['comp', completed.length],
      ['prog', inProgress.length],
      ['asg', notStarted.length],
    ]

    const overallPct = assigned > 0 ? pctOf(modulesDone, modulesTotal) : 0

    return (
      <>
        {/* Identity card — the lpid class from design */}
        <div className="card lpid">
          <div className="lpidL">
            <div className="lpidH">
              <GKAvatar name={profile.name} />
              <div>
                <b>{profile.name}</b>
                <span>{displayOrDash(profile.designation)}</span>
              </div>
            </div>
            <dl className="lpfacts">
              <dt>Emp code</dt>
              <dd className="num">{profile.employee_code}</dd>
              <dt>Phone</dt>
              <dd className="num">{displayOrDash(profile.phone)}</dd>
              <dt>Email</dt>
              <dd><WrapAt value={profile.email} /></dd>
              <dt>Department</dt>
              <dd>{displayOrDash(profile.dept)}</dd>
              <dt>City</dt>
              <dd>{displayOrDash(profile.city_code)}</dd>
              <dt>Hub</dt>
              <dd>{displayOrDash(profile.hub_name)}</dd>
              <dt>Reporting manager</dt>
              <dd><WrapAt value={profile.reporting_manager} /></dd>
              <dt>Date of joining</dt>
              <dd className="num">{fmtDoj(profile.doj)}</dd>
            </dl>
          </div>

          {/* Aggregate tiles + split bar */}
          <div className="lpidR">
            <div className="lpagg">
              <Tile
                label="Completion"
                value={`${overallPct}%`}
                sub={`${modulesDone} of ${modulesTotal} modules done`}
              />
              <Tile
                label="Courses"
                value={assigned}
                sub="Assigned courses"
              />
              <Tile
                label="Completed"
                value={completed.length}
                sub={`${pctOf(completed.length, assigned)}% of ${assigned} assigned`}
              />
              <Tile
                label="Incomplete"
                value={inProgress.length}
                sub={`${pctOf(inProgress.length, assigned)}% of ${assigned} assigned`}
              />
              <Tile
                label="Not Started"
                value={notStarted.length}
                sub={`${pctOf(notStarted.length, assigned)}% of ${assigned} assigned`}
                subColor={notStarted.length ? 'var(--assigned)' : undefined}
              />
              <Tile
                label="Valid certificates"
                value={validCerts}
                sub={`${pctOf(validCerts, assigned)}% of ${assigned}, ${expertCertified} expert certified`}
              />
            </div>

            {/* Split bar + legend */}
            <div className="lpsplit">
              <div className="lpbar">
                {segments.map(([k, c]) =>
                  c > 0 ? <i key={k} className={`seg-${k}`} style={{ flex: c }} /> : null
                )}
              </div>
              <div className="lpsk">
                {completed.length > 0 && <span><i className="seg-comp" /><b>{completed.length}</b>done</span>}
                {inProgress.length > 0 && <span><i className="seg-prog" /><b>{inProgress.length}</b>incomplete</span>}
                {notStarted.length > 0 && <span><i className="seg-asg" /><b>{notStarted.length}</b>not started</span>}
                <span>of <b>{assigned}</b> current assignments</span>
              </div>
            </div>

            {/* Ladder legend */}
            <div className="lpkey">
              <span><i className="leg-expert" />Expert Certified</span>
              <span><i className="leg-comp" />Completed</span>
              <span><i className="leg-prog" />Incomplete</span>
              <span><i className="leg-asg" />Not Started</span>
              <span><i className="bar leg-low" />Needs attention 0 to 70%</span>
              <span><i className="bar leg-mid" />Okay 71 to 90%</span>
              <span><i className="bar leg-high" />Good above 90%</span>
            </div>
          </div>
        </div>

        {/* Course sections */}
        <Section
          title="Act on now, not started"
          note="Assigned, no module started yet"
          courses={notStarted}
          keyPrefix="ns"
        />
        <Section
          title="Incomplete"
          note="Started, modules or assessments still open"
          courses={inProgress}
          keyPrefix="ip"
        />
        <Section
          title="Completed"
          note="Latest wave finished, all modules and assessments done"
          courses={completed}
          keyPrefix="cp"
        />
        <Section
          title={`Assignment history (${profile.enrollment_history.length})`}
          note="Newest first, includes repeat assignments"
          courses={profile.enrollment_history}
          keyPrefix="ah"
        />
      </>
    )
  }

  return (
    <AcademyShell
      view="learner"
      lastSyncedAt={profile?.last_synced_at ?? summary.data?.last_synced_at}
    >
      {/*
        Each view owns its <section id> and its own .head block; the design puts
        the title there, not in the shell (design.body.html #learner). The
        learner search lives in this section's filter row too — the mock has no
        app-wide search bar.
      */}
      <section id="learner">
        <div className="head head--search">
          <div>
            <h1>Learner profile</h1>
            <SummaryBullets items={['One learner, recorded training history and certification validity.']} />
          </div>
          <div className="filters">
            <LearnerSearchControl selectedEmployeeCode={employeeCode} />
          </div>
        </div>
      <FreshnessLabel
        lastSyncedAt={freshness.lastSyncedAt}
        nextSyncEta={freshness.nextSyncEta}
        partial={freshness.partial}
      />

      {/*
        `.hint` is NOT a text style in this design — it is a 13px circular
        help-badge (design.css: display:inline-grid; width:13px; height:13px;
        border-radius:50%). Putting a sentence in it squeezed the copy into a
        13px column, one word per line, which is what prod showed. `.sub` is the
        design's muted card sub-line and is the right idiom for this.
      */}
      {!employeeCode && !loading && !error && (
        <div className="card">
          <div className="sub">Select a learner to view their profile.</div>
        </div>
      )}

      {error && (
        <div className="card err" role="alert">
          <div className="errcontent">
            <span className="erricn">⚠</span>
            <div className="errmsg">
              <b>Could not load profile.</b>
            </div>
            <button type="button" onClick={retry} title="Retry" aria-label="Retry learner profile" className="errretry">↻</button>
          </div>
        </div>
      )}

      {loading && <GKLoading label="Loading learner profile" />}

      {profile && !loading && !error && (
        <div className="grid lpgrid" ref={pngTarget}>
          <div className="card cardhead">
            <div className="cardhead-t">
              <h3>Full learner record</h3>
              <SummaryBullets items={[
                `${profile.name}, ${displayOrDash(profile.designation)}. Employee ${profile.employee_code}, joined ${fmtDoj(profile.doj)}.`,
                `Data as of ${formatLastSynced(profile.last_synced_at)}.`,
                'Copy and CSV include MPLE assignments only. PNG captures this view.',
              ]} />
            </div>
            <CopyExportButtons
              filename={`learner-profile-${profile.name.replace(/\W+/g, '-').toLowerCase()}-${profile.employee_code.replace(/\W+/g, '').toLowerCase()}`}
              headers={[...LEARNER_PROFILE_EXPORT_HEADERS]}
              rows={learnerProfileExportRows(profile)}
              asOf={profile.last_synced_at}
              label={`${profile.name} full learner record`}
              modes={['copy', 'csv', 'png']}
              pngTarget={pngTarget}
            />
          </div>

          {hasCourses && renderBody(profile)}

          {!hasCourses && (
            <div className="card">
              <div className="cardhint">No courses assigned yet.</div>
            </div>
          )}

          {profile.specialist_id != null ? (
            <div className="er-app" style={{ padding: 0 }}>
              <TrainingRecordBlock key={profile.specialist_id} specialistId={profile.specialist_id} heading="Training history" />
            </div>
          ) : (
            <div className="card">
              <div className="cardhint">No linked FieldSpecialist identity; in-person training history is unavailable.</div>
            </div>
          )}
        </div>
      )}
      </section>
    </AcademyShell>
  )
}
