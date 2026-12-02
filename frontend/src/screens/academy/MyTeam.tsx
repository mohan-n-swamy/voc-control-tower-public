/**
 * MyTeam.tsx — the design's #team section (design.body.html + design.js
 * renderTeam), wired to GET /v1/TrainingAcademy/my-team.
 *
 * Reached from the rail's .mine block, not from a nav button — the mock has no
 * "My team" nav item, so neither does this app.
 *
 * WIRING — every figure comes from MyTeamResponse:
 *   manager_name          → the hero name
 *   direct_reports_count  → learners on roll
 *   team_completion_pct   → the overall figure judged against the 95% benchmark
 *   team_compliance_pct   → compliance KPI (null → "Not available", never 0)
 *   reports[]             → the roster table, lowest completion first
 *
 * NOT BUILT, because /my-team does not serve it: the mock's per-module
 * completion block (its RPMOD/ms arrays are mock-only fixtures). The API
 * returns per-LEARNER course counts, not per-module org rollups, so rendering
 * that card would mean inventing numbers. The roster below carries the same
 * information at learner grain, which is what the endpoint actually knows.
 */
import { useMemo, useRef, useState } from 'react'

import { useApi } from '../../api/client'
import { CopyExportButtons } from '../../components/CopyExportButtons'
import { SummaryBullets } from '../../components/SummaryBullets'
import FreshnessLabel from '../../components/FreshnessLabel'
import { useSyncFreshness } from '../../lib/useSyncFreshness'
import {
  fmtPct,
  myTeamUrl,
  allTeamsUrl,
  type AllTeamsListResponse,
  type DirectReportSummary,
  type MyTeamResponse,
} from '../../lib/academy-api'
import { AssignmentAttributionNotice, Definitions, GKLoading, AcademyShell } from './academyKit'
import { learnerProfileHref } from './learnerProfileHelpers'
import { SearchSelect } from './SearchSelect'
import './academy-design.css'

/** The design judges every team figure against this line (design.js renderTeam). */
const BENCHMARK_PCT = 95

function num(value: number | null | undefined): string {
  return (value ?? 0).toLocaleString('en-IN')
}

/** Band colours from the mock's rpBand(): >=95 green, >=70 orange, else red. */
function bandColor(pct: number): string {
  if (pct >= BENCHMARK_PCT) return 'var(--g)'
  if (pct >= 70) return 'var(--o)'
  return '#D32F2F'
}

function initialsOf(name: string): string {
  return name
    .split(' ')
    .map((word) => word[0])
    .filter(Boolean)
    .slice(0, 2)
    .join('')
    .toUpperCase()
}

function Kpi({
  title,
  value,
  sub,
  color,
}: {
  title: string
  value: string
  sub: string
  color?: string
}): JSX.Element {
  return (
    <div className="lpa">
      <h4>{title}</h4>
      <div className="v num">{value}</div>
      <div className="s" style={color ? { color } : undefined}>
        {sub}
      </div>
    </div>
  )
}

function RosterRow({
  report,
  expanded,
  onToggle,
}: {
  report: DirectReportSummary
  expanded: boolean
  onToggle: () => void
}): JSX.Element {
  const outstanding = Math.max(0, report.courses_assigned - report.courses_completed)
  const pct = report.completion_pct
  return (
    <>
      <tr
        className="tmrow"
        tabIndex={0}
        aria-expanded={expanded}
        title={
          expanded
            ? 'Click to collapse'
            : 'Click to see what this learner has not completed'
        }
        onClick={onToggle}
        onKeyDown={(event) => {
          // The mock's rows respond to Enter AND Space; a div-that-acts-like-a
          // -button which ignores the keyboard is not reachable without a mouse.
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault()
            onToggle()
          }
        }}
      >
        <td>
          <div className="cname">
            <i style={{ background: bandColor(pct) }} />
            <div>
              <b>
                <a
                  href={learnerProfileHref(report.employee_code)}
                  onClick={(event) => event.stopPropagation()}
                >
                  {report.name}
                </a>
              </b>
              <u className="num">
                {report.employee_code}
                {report.designation ? `, ${report.designation}` : ''}
              </u>
            </div>
          </div>
        </td>
        <td className="c cnum num">{num(report.courses_assigned)}</td>
        <td className="c cnum num">{num(report.courses_completed)}</td>
        <td className={outstanding > 0 ? 'c cnum num tmbad' : 'c cnum num'}>
          {num(outstanding)}
        </td>
        <td className="c">
          <div className="cpct">
            <b className="num">{fmtPct(pct)}</b>
            <div className="meter">
              <i style={{ width: `${Math.max(0, Math.min(100, pct))}%`, background: bandColor(pct) }} />
            </div>
          </div>
        </td>
      </tr>
      {expanded && (
        <tr className="tmdet">
          <td colSpan={5}>
            <div className="tmwrap">
              {outstanding > 0 ? (
                <>
                  <div className="tmhead">
                    Not completed yet:{' '}
                    <b>
                      {num(outstanding)} of {num(report.courses_assigned)} courses
                    </b>{' '}
                    ({fmtPct((outstanding / Math.max(1, report.courses_assigned)) * 100)}).
                    {report.courses_overdue > 0 && (
                      <>
                        {' '}
                        {num(report.courses_overdue)} overdue
                        {report.max_days_overdue != null
                          ? `, longest by ${num(report.max_days_overdue)} days`
                          : ''}
                        .
                      </>
                    )}
                  </div>
                  <dl className="lpfacts">
                    <dt>Average assessment score</dt>
                    <dd className="num">
                      {report.avg_assessment_score == null
                        ? 'Not available'
                        : fmtPct(report.avg_assessment_score)}
                    </dd>
                    <dt>Last nudge sent</dt>
                    <dd>{report.last_nudge_sent_at ?? 'Never'}</dd>
                  </dl>
                </>
              ) : (
                <div className="tmhead tmok">
                  All {num(report.courses_assigned)} assigned courses are complete
                  (100%). Nothing outstanding.
                </div>
              )}
            </div>
          </td>
        </tr>
      )}
    </>
  )
}

export default function MyTeam(): JSX.Element {
  const [selectedManager, setSelectedManager] = useState<string | undefined>(undefined)
  const teams = useApi<AllTeamsListResponse>(allTeamsUrl())
  const team = useApi<MyTeamResponse>(myTeamUrl(selectedManager))
  const freshness = useSyncFreshness(team.data?.last_synced_at)
  const [openCode, setOpenCode] = useState<string | null>(null)
  const sectionRef = useRef<HTMLElement>(null)

  // Lowest completion first: the point of this screen is who needs help, so the
  // people who need it must not be below the fold (design.js sorts the same way).
  const roster = useMemo(() => {
    const reports = team.data?.reports ?? []
    return [...reports].sort((a, b) => a.completion_pct - b.completion_pct)
  }, [team.data])

  const csvRows = useMemo<string[][]>(() => {
    if (!team.data) return []
    const d = team.data
    const rows: string[][] = [
      ['Manager', d.manager_name],
      ['Direct reports', String(d.direct_reports_count)],
      ['Team completion', fmtPct(d.team_completion_pct)],
      ['Benchmark', `${BENCHMARK_PCT}%`],
      [
        'Team compliance',
        d.team_compliance_pct == null ? 'Not available' : fmtPct(d.team_compliance_pct),
      ],
      [],
      ['Learner', 'Emp code', 'Designation', 'Assigned', 'Completed', 'Outstanding', 'Completion'],
    ]
    for (const r of roster) {
      rows.push([
        r.name,
        r.employee_code,
        r.designation ?? '',
        String(r.courses_assigned),
        String(r.courses_completed),
        String(Math.max(0, r.courses_assigned - r.courses_completed)),
        fmtPct(r.completion_pct),
      ])
    }
    return rows
  }, [team.data, roster])

  if (team.loading && !team.data) {
    return (
      <AcademyShell view="team">
        <section id="team">
          <GKLoading label="Loading your team" />
        </section>
      </AcademyShell>
    )
  }

  if (team.error || !team.data) {
    return (
      <AcademyShell view="team">
        <section id="team">
          <div className="head">
            <div>
              <h1>My team</h1>
              <SummaryBullets items={[`Team completion against the ${BENCHMARK_PCT}% benchmark.`]} />
            </div>
          </div>
          <div className="card">
            <div className="xempty" role="alert">
              <b>Could not load your team.</b> {team.error ?? 'No data returned.'}{' '}
              <button type="button" className="btn sm" onClick={team.retry}>
                Retry
              </button>
            </div>
          </div>
        </section>
      </AcademyShell>
    )
  }

  const data = team.data
  const meets = data.team_completion_pct >= BENCHMARK_PCT
  const completedReports = roster.filter((r) => r.completion_pct >= 100).length
  const pendingReports = roster.length - completedReports

  return (
    <AcademyShell view="team" lastSyncedAt={data.last_synced_at}>
      <section id="team" ref={sectionRef}>
        <div className="head">
          <div>
            <h1 id="tmName">{data.manager_name}</h1>
            <div id="tmSub">
              <SummaryBullets items={[
                `${num(data.direct_reports_count)} learners on roll.`,
                `Team completion against the ${BENCHMARK_PCT}% benchmark.`,
              ]} />
            </div>
          </div>
          <div className="filters">
            {teams.data && teams.data.teams && teams.data.teams.length > 1 && (
              <SearchSelect
                id="tmPick"
                label="Team"
                allLabel={null}
                value={selectedManager || ''}
                onChange={(v) => setSelectedManager(v || undefined)}
                options={teams.data.teams.map((t) => ({
                  value: t.manager_email,
                  label: `${t.manager_name}, ${t.city}`,
                }))}
              />
            )}
            <div className="exp">
              <CopyExportButtons
                filename={`team-${data.manager_name.replace(/[^A-Za-z0-9]+/g, '-')}`}
                rows={csvRows}
                asOf={data.last_synced_at}
                modes={['csv', 'png']}
                pngTarget={sectionRef}
                label="My team"
              />
            </div>
          </div>
        </div>

        <FreshnessLabel
          lastSyncedAt={freshness.lastSyncedAt}
          nextSyncEta={freshness.nextSyncEta}
          partial={freshness.partial}
        />

        <div id="tmBody" className="lp2">
          <div className="card tmhero">
            <div className="tmL">
              <div className="tmH">
                <div className="av">{initialsOf(data.manager_name)}</div>
                <div>
                  <b>{data.manager_name}</b>
                  <span>Manager</span>
                </div>
              </div>
              <dl className="lpfacts">
                <dt>Learners on roll</dt>
                <dd className="num">{num(data.direct_reports_count)}</dd>
                <dt>Meeting the bar</dt>
                <dd className="num">
                  {num(roster.filter((r) => r.completion_pct >= BENCHMARK_PCT).length)} of{' '}
                  {num(roster.length)}
                </dd>
                <dt>Team compliance</dt>
                <dd className="num">
                  {data.team_compliance_pct == null
                    ? 'Not available'
                    : fmtPct(data.team_compliance_pct)}
                </dd>
              </dl>
            </div>
            <div className="tmR">
              <div className={meets ? 'tmband ok' : 'tmband no'}>
                <SummaryBullets items={[
                  <><strong>{fmtPct(data.team_completion_pct)}</strong> overall completion.</>,
                  meets
                    ? `At or above the ${BENCHMARK_PCT}% benchmark. Hold the line.`
                    : `${fmtPct(BENCHMARK_PCT - data.team_completion_pct)} points below the ${BENCHMARK_PCT}% benchmark.`,
                ]} />
              </div>
              <div className="lpagg">
                <Kpi
                  title="Fully complete"
                  value={num(completedReports)}
                  sub={`${fmtPct((completedReports / Math.max(1, roster.length)) * 100)} of ${num(roster.length)} learners`}
                  color="#0F7A58"
                />
                <Kpi
                  title="Still pending"
                  value={num(pendingReports)}
                  sub={`${fmtPct((pendingReports / Math.max(1, roster.length)) * 100)} of ${num(roster.length)} learners`}
                  color={pendingReports > 0 ? '#C9720C' : undefined}
                />
                <Kpi
                  title="Overdue courses"
                  value={num(roster.reduce((sum, r) => sum + r.courses_overdue, 0))}
                  sub="Across the whole team"
                  color={
                    roster.some((r) => r.courses_overdue > 0) ? '#B32424' : undefined
                  }
                />
              </div>
            </div>
          </div>

          <AssignmentAttributionNotice coverage={data.assignment_attribution} />

          <div className="card sec">
            <div className="sech">
              <h2>Learners on roll ({num(roster.length)})</h2>
              <em>
                Lowest completion first. Click a row to see what is outstanding,
                click the name for the full profile.
              </em>
            </div>
            <div className="bkey">
              <span>
                <i className="bar" style={{ background: 'var(--g)' }} />
                At or above {BENCHMARK_PCT}%
              </span>
              <span>
                <i className="bar" style={{ background: 'var(--o)' }} />
                70% to {BENCHMARK_PCT - 1}%
              </span>
              <span>
                <i className="bar" style={{ background: '#D32F2F' }} />
                Below 70%
              </span>
            </div>
            {roster.length > 0 ? (
              <table className="ctab">
                <thead>
                  <tr>
                    <th>Learner</th>
                    <th className="c">Courses assigned</th>
                    <th className="c">Completed</th>
                    <th className="c">Outstanding</th>
                    <th className="c">Completion</th>
                  </tr>
                </thead>
                <tbody>
                  {roster.map((report) => (
                    <RosterRow
                      key={report.employee_code}
                      report={report}
                      expanded={openCode === report.employee_code}
                      onToggle={() =>
                        setOpenCode(
                          openCode === report.employee_code ? null : report.employee_code,
                        )
                      }
                    />
                  ))}
                </tbody>
              </table>
            ) : (
              <div className="xempty">
                No direct reports are on roll in this snapshot.
              </div>
            )}
          </div>

          <Definitions
            formulas={[
              { term: 'Team completion', meaning: `Mean completion across every learner on roll, judged against the ${BENCHMARK_PCT}% benchmark.` },
              { term: 'Outstanding', meaning: 'Courses assigned minus courses completed for that learner.' },
              { term: 'Fully complete', meaning: '100% of the learner’s assigned courses are completed.' },
            ]}
            notes={[
              'Rows are sorted lowest completion first, so the learners who need help are never below the fold.',
              'Export carries the roster as shown, so a shared CSV or PNG matches the screen it came from.',
              'Per-module org rollups are not shown: GET /my-team returns per-learner counts, not per-module totals.',
            ]}
            sources={[
              'Mple LMS course and module records, synced daily.',
              'HRMS roster for reporting manager, employee code and designation.',
            ]}
          />
        </div>
      </section>
    </AcademyShell>
  )
}
