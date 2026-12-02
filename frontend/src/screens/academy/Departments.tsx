// Departments.tsx -- TrainingAcademy S3 department → agent drill-down.
// Set-based API rows expose module totals, assignment-wave ladder outcomes,
// assessment-only scores and activity truth. Table expands inline to show
// course detail; detail remains owned by Learner Profile for full profile.

import { useEffect, useMemo, useRef, useState } from 'react'
import { Definitions, AcademyShell, GKAvatar, GKLoading, Meter, useLadderColorMap } from './academyKit'
import { completionColor } from '../../lib/completionColors'
import './academy-design.css'
import { useApi } from '../../api/client'
import FreshnessLabel from '../../components/FreshnessLabel'
import { useSyncFreshness } from '../../lib/useSyncFreshness'
import { CopyExportButtons } from '../../components/CopyExportButtons'
import { SummaryBullets } from '../../components/SummaryBullets'
import {
  deptAgentsUrl,
  fmtDoj,
  fmtPct,
  summaryUrl,
  displayOrDash,
  type LadderLevel,
  type AgentDrillDownRow,
  type DeptDrillDownResponse,
  type OrgKPI,
} from '../../lib/academy-api'
import { LADDER_ORDER } from '../../lib/ladder-levels'
import {
  avatarHue,
  avgCompletion,
  buildExportRows,
  countNotStarted,
  countUnassigned,
  EMPTY_AGENT_FILTERS,
  EXPORT_HEADERS,
  filterAgentRows,
  filterOptions,
  hasActiveFilter,
  sortAgentRows,
  type AgentFilters,
  type AgentSortKey,
  type SortDir,
} from './departmentsHelpers'
import { LADDER_LABEL, LADDER_LEVELS } from '../../lib/ladder-levels'
import { SearchSelect } from './SearchSelect'

const SORTABLE: AgentSortKey[] = [
  'completion_pct',
  'name',
  'employee_code',
  'doj',
  'location',
  'reporting_manager',
  'avg_assessment_score',
  'attempts_total',
  'courses_completed',
]

function scoreText(v: number | null | undefined): string {
  return v == null ? 'Not available' : String(v)
}

function goLearner(employeeCode: string): void {
  window.location.hash = `#TrainingAcademy/learner/${encodeURIComponent(employeeCode)}`
}

function goDepartment(deptCode: string): void {
  window.location.hash = `#TrainingAcademy/departments/${encodeURIComponent(deptCode)}`
}

function AgentAvatar({ row }: { row: AgentDrillDownRow }): JSX.Element {
  const [broken, setBroken] = useState(false)
  if (row.photo_url && !broken) {
    return (
      <img
        className="av"
        src={row.photo_url}
        alt=""
        loading="lazy"
        onError={() => setBroken(true)}
      />
    )
  }
  return <GKAvatar name={row.name} color={`hsl(${avatarHue(row.employee_code)} 54% 46%)`} />
}

function AgentWho({ row }: { row: AgentDrillDownRow }): JSX.Element {
  return (
    <div className="agent">
      <AgentAvatar row={row} />
      <div>
        <b>{row.name}</b>
        <span>{displayOrDash(row.designation)}</span>
      </div>
    </div>
  )
}

function CompletionCell({ value, coursesAssigned }: { value: number; coursesAssigned: number }): JSX.Element {
  if (coursesAssigned === 0) return <span style={{ fontSize: '10px', fontWeight: 600, color: 'var(--assigned)' }}>Not available</span>
  const pct = Math.max(0, Math.min(100, Number.isFinite(value) ? value : 0))
  const color = completionColor(pct)
  return (
    <div className="cmeter">
      <Meter pct={pct} />
      <i className="cdot" style={{ background: color }} aria-hidden="true" />
      <b style={{ color }}>{fmtPct(pct)}</b>
    </div>
  )
}

/**
 * Compact ladder mix for the table cell: a weighted bar plus per-rung counts,
 * which is what the mock puts in this column. The per-course list moved to the
 * expandable detail row -- twelve course names inside a 12-column table cell was
 * what pushed the table past the viewport.
 */
function CourseLadder({ row }: { row: AgentDrillDownRow }): JSX.Element {
  const ladderColors = useLadderColorMap()
  if (!row.course_ladder.length) return <span style={{ fontSize: '10px', fontWeight: 600, color: 'var(--assigned)' }}>No LMS assignments</span>
  const counts = new Map<LadderLevel, number>()
  row.course_ladder.forEach((course) => {
    counts.set(course.ladder_level, (counts.get(course.ladder_level) ?? 0) + 1)
  })
  const present = LADDER_ORDER.filter((level) => counts.has(level))
  const total = row.course_ladder.length
  return (
    <div className="ladder">
      <div className="lseg" aria-hidden="true">
        {present.map((level) => (
          <i
            key={level}
            style={{ flex: counts.get(level), background: ladderColors[level] }}
            title={`${LADDER_LABEL[level] ?? level}: ${counts.get(level)} of ${total}`}
          />
        ))}
      </div>
      <div className="lcnt">
        {present.map((level) => (
          <span key={level} title={LADDER_LABEL[level] ?? level}>
            <i style={{ background: ladderColors[level] }} aria-hidden="true" />
            {counts.get(level)}
          </span>
        ))}
      </div>
    </div>
  )
}

/**
 * The inline detail the mock opens under a clicked row: every course this agent
 * carries, with its outcome, plus a link out to the full profile. Rendered only
 * when the row is open, so a department of 148 agents does not build 148 hidden
 * course lists on first paint.
 */
function AgentCourseDetail({ row }: { row: AgentDrillDownRow }): JSX.Element {
  const ladderColors = useLadderColorMap()
  return (
    <div className="detail">
      <div className="dhead">
        Course detail for {row.name}{' '}
        <em>
          {row.certifications_held} expert certified of {row.courses_assigned}{' '}
          {row.courses_assigned === 1 ? 'course' : 'courses'}, {row.modules_done} of{' '}
          {row.modules_total} modules done
        </em>
      </div>
      {row.course_ladder.length ? (
        <div className="dgrid">
          {row.course_ladder.map((course) => (
            <div
              key={`${course.training_id}:${course.assigned_at}`}
              className="dcard"
              style={{ ['--c' as string]: ladderColors[course.ladder_level] }}
            >
              <b>{course.training_name}</b>
              <span style={{ color: ladderColors[course.ladder_level] }}>
                {LADDER_LABEL[course.ladder_level] ?? course.ladder_level}
              </span>
              <u>Assigned {fmtDoj(course.assigned_at)}</u>
            </div>
          ))}
          <button
            type="button"
            className="dcard dmore"
            onClick={(event) => {
              event.stopPropagation()
              goLearner(row.employee_code)
            }}
          >
            <b>View learner profile</b>
            <span>Full record, every wave</span>
          </button>
        </div>
      ) : (
        <div style={{ padding: '11px 16px 13px', color: 'var(--assigned)', fontWeight: 600 }}>This agent has no LMS assignments yet.</div>
      )}
    </div>
  )
}

function SortHeader({
  label,
  sortKey,
  activeKey,
  dir,
  onSort,
  numeric = false,
}: {
  label: string
  sortKey: AgentSortKey
  activeKey: AgentSortKey
  dir: SortDir
  onSort: (key: AgentSortKey) => void
  numeric?: boolean
}): JSX.Element {
  const active = activeKey === sortKey
  return (
    <th className={`s${numeric ? ' r' : ''}`} data-dir={active ? dir : undefined} aria-sort={active ? (dir === 'asc' ? 'ascending' : 'descending') : 'none'}>
      <button type="button" style={{ background: 'none', border: 'none', cursor: 'pointer', padding: 0, font: 'inherit', color: 'inherit', width: '100%', textAlign: 'inherit' }} onClick={() => onSort(sortKey)}>
        {label}<span className="sarr" aria-hidden="true">{active ? (dir === 'asc' ? '▲' : '▼') : '↕'}</span>
      </button>
    </th>
  )
}

export default function Departments({ initialDeptCode = null }: { initialDeptCode?: string | null }): JSX.Element {
  const [deptCode, setDeptCode] = useState<string | null>(initialDeptCode)
  const [sortKey, setSortKey] = useState<AgentSortKey>('completion_pct')
  const [sortDir, setSortDir] = useState<SortDir>('desc')
  const [filters, setFilters] = useState<AgentFilters>(EMPTY_AGENT_FILTERS)
  // PNG export captures the whole table card, header bar included, so the image
  // carries the department name and row count rather than bare rows.
  const tableRef = useRef<HTMLDivElement>(null)
  // Which agent's inline course detail is open. The mock expands a sibling row
  // rather than navigating, so the table stays the place you compare people.
  const [openAgent, setOpenAgent] = useState<string | null>(null)

  const summary = useApi<OrgKPI>(summaryUrl())
  const freshness = useSyncFreshness(summary.data?.last_synced_at ?? null)
  const departments = useMemo(() => summary.data?.by_dept ?? [], [summary.data])

  useEffect(() => {
    if (initialDeptCode) setDeptCode(initialDeptCode)
  }, [initialDeptCode])

  useEffect(() => {
    if (departments.length === 0) return
    if (!deptCode || !departments.some((d) => d.dept_code === deptCode)) {
      setDeptCode(departments[0].dept_code)
    }
  }, [departments, deptCode])

  const agentsUrl = deptCode ? deptAgentsUrl(deptCode) : null
  const drill = useApi<DeptDrillDownResponse>(agentsUrl)
  const agents = useMemo(() => drill.data?.agents ?? [], [drill.data])
  // Options come from the unfiltered set so a select never strands the user on a
  // value that is no longer offered once another axis narrows the rows.
  const locationOptions = useMemo(() => filterOptions(agents, 'location'), [agents])
  const managerOptions = useMemo(() => filterOptions(agents, 'reporting_manager'), [agents])
  const roleOptions = useMemo(() => filterOptions(agents, 'designation'), [agents])
  const visibleAgents = useMemo(() => filterAgentRows(agents, filters), [agents, filters])
  const sortedAgents = useMemo(
    () => sortAgentRows(visibleAgents, sortKey, sortDir),
    [visibleAgents, sortKey, sortDir],
  )
  // Export mirrors what is on screen, filters included, so a shared CSV always
  // matches the table the exporter was looking at.
  const exportRows = useMemo(
    () => buildExportRows(sortedAgents, fmtDoj, scoreText, scoreText),
    [sortedAgents],
  )

  // Reset the open row whenever the visible set changes underneath it --
  // otherwise a filtered-out agent keeps an orphaned detail row open.
  useEffect(() => {
    if (openAgent && !sortedAgents.some((a) => a.employee_code === openAgent)) {
      setOpenAgent(null)
    }
  }, [sortedAgents, openAgent])

  const selectedDept = departments.find((d) => d.dept_code === deptCode)
  // KPIs describe the rows on screen. Reading them from the unfiltered set while
  // the table is filtered would put a headline number above a table that
  // contradicts it.
  const kpiAgents = visibleAgents
  const departmentCompletion = avgCompletion(kpiAgents)
  const assignedPeople = kpiAgents.filter((agent) => agent.courses_assigned > 0).length
  const certifiedPeople = kpiAgents.filter((agent) => agent.certifications_held > 0).length
  const coverageKnown = drill.data?.department_coverage_known
    ?? departments.reduce((total, dept) => total + dept.enrolled_users, 0)
  const coverageTotal = drill.data?.department_coverage_total ?? summary.data?.headcount_assigned ?? 0
  const coveragePct = coverageTotal ? 100 * coverageKnown / coverageTotal : 0
  const filtered = hasActiveFilter(filters)
  const scopeWord = filtered ? 'shown' : 'in department'
  const kpis = [
    {
      k: 'LEARNERS ON ROLL',
      v: kpiAgents.length,
      d: `${assignedPeople} with LMS assignments`,
      healthPct: null,
    },
    {
      k: 'AVG COMPLETION',
      v: kpiAgents.length ? fmtPct(departmentCompletion) : 'Not available',
      d: 'all active people; no assignment counts 0%',
      healthPct: kpiAgents.length ? departmentCompletion : null,
    },
    {
      k: 'NOT STARTED',
      v: countNotStarted(kpiAgents),
      d: 'assigned, zero learning activity',
      healthPct: null,
    },
    {
      k: 'NO ASSIGNMENT',
      v: countUnassigned(kpiAgents),
      d: 'active, no LMS assignment',
      healthPct: null,
    },
    {
      k: 'HOLD ≥1 CERTIFICATION',
      v: certifiedPeople,
      // Golden rule 9: never a count without its share.
      d: kpiAgents.length
        ? `${fmtPct(100 * certifiedPeople / kpiAgents.length)} of ${kpiAgents.length} ${scopeWord}`
        : 'Not available',
      healthPct: null,
    },
  ]

  function onSort(next: AgentSortKey): void {
    if (!SORTABLE.includes(next)) return
    if (next === sortKey) {
      setSortDir((current) => current === 'asc' ? 'desc' : 'asc')
      return
    }
    setSortKey(next)
    setSortDir(next === 'completion_pct' ? 'desc' : 'asc')
  }

  return (
    <AcademyShell view="dept" lastSyncedAt={summary.data?.last_synced_at}>
      {/*
        The design gives each view its own <section id> and puts the title in
        that section's .head block (design.body.html #dept), not in the shell.
        showView()/CSS both target the id, so a screen without one cannot be
        shown or hidden by the design's own machinery.
      */}
      <section id="dept">
        <div className="head">
          <div>
            <h1>Departments</h1>
            <div id="deptCount">
              <SummaryBullets items={[selectedDept
                ? `${selectedDept.dept_name}. ${sortedAgents.length} of ${agents.length} ${
                    agents.length === 1 ? 'agent' : 'agents'
                  } shown.`
                : 'Every agent in a department with completion, scores and modules.']} />
            </div>
          </div>
        </div>
      <FreshnessLabel
        lastSyncedAt={freshness.lastSyncedAt}
        nextSyncEta={freshness.nextSyncEta}
        partial={freshness.partial}
      />
      {summary.error && (
        <div style={{
          display: 'flex',
          gap: '12px',
          alignItems: 'center',
          padding: '13px 15px 14px',
          background: 'var(--card)',
          border: '1px solid var(--line)',
          borderRadius: '10px',
          borderLeft: '3px solid var(--o)',
          color: 'var(--dark)',
          fontSize: '14px',
        }} role="alert">
          <span style={{ fontSize: '18px' }}>⚠</span>
          <span><b>Could not load TrainingAcademy department summary.</b></span>
          <button type="button" style={{
            marginLeft: 'auto',
            background: 'none',
            border: 'none',
            cursor: 'pointer',
            fontSize: '18px',
            color: 'var(--grey)',
          }} onClick={summary.retry} title="Retry" aria-label="Retry department summary">↻</button>
        </div>
      )}

      {summary.loading && <GKLoading label="Loading department summary" />}

      {!summary.error && !summary.loading && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '34px' }}>
          {/*
            Department selector. This block used to repeat the <h1>Departments</h1>
            and its sub-line verbatim from the .head above, so prod rendered the
            page title TWICE with the freshness stamp between them. Only the
            filters belong here; the title stays in the single .head at the top.

            .head is kept as the wrapper because the design's filter row is
            styled as part of it (.head .filters), but with no title half it
            needs an empty flex spacer to keep the filters right-aligned.
          */}
          <div className="head">
            <div />
            <div className="filters">
              {departments.map((d) => (
                <button
                  type="button"
                  key={d.dept_code}
                  className={'chip' + (d.dept_code === deptCode ? ' on' : '')}
                  onClick={() => {
                    setDeptCode(d.dept_code)
                    goDepartment(d.dept_code)
                  }}
                  aria-pressed={d.dept_code === deptCode}
                >
                  {d.dept_name}
                </button>
              ))}
              <SearchSelect
                label="Location"
                allLabel="All locations"
                title="Filter by location"
                value={filters.location}
                onChange={(v) => setFilters((f) => ({ ...f, location: v }))}
                options={locationOptions}
              />
              <SearchSelect
                label="Manager"
                allLabel="All managers"
                title="Filter by manager"
                value={filters.manager}
                onChange={(v) => setFilters((f) => ({ ...f, manager: v }))}
                options={managerOptions}
              />
              <SearchSelect
                label="Role"
                allLabel="All roles"
                title="Filter by role"
                value={filters.role}
                onChange={(v) => setFilters((f) => ({ ...f, role: v }))}
                options={roleOptions}
              />
              <SearchSelect
                label="Outcome"
                allLabel="Any outcome"
                title="Filter by outcome"
                value={filters.outcome}
                onChange={(v) => setFilters((f) => ({ ...f, outcome: v as AgentFilters['outcome'] }))}
                options={LADDER_LEVELS.map((l) => ({ value: String(l.level), label: `Has ${l.label}` }))}
              />
              <button
                type="button"
                className="chip"
                onClick={() => setFilters(EMPTY_AGENT_FILTERS)}
                disabled={!filtered}
              >
                Reset
              </button>
              <div style={{ flex: 1 }} />
              <CopyExportButtons
                filename={`TrainingAcademy-${deptCode ?? 'department'}-agents`}
                headers={[...EXPORT_HEADERS]}
                rows={exportRows}
                asOf={summary.data?.last_synced_at}
                modes={['copy', 'csv', 'png']}
                pngTarget={tableRef}
                label={`${selectedDept?.dept_name ?? 'department'} agents`}
              />
            </div>
          </div>

          {/* Alert messages */}
          {filtered && sortedAgents.length === 0 && agents.length > 0 && (
            <div style={{
              display: 'flex',
              gap: '12px',
              alignItems: 'flex-start',
              padding: '13px 15px 14px',
              background: 'var(--card)',
              border: '1px solid var(--line)',
              borderRadius: '10px',
              borderLeft: '3px solid var(--o)',
            }} role="status">
              <span style={{ fontSize: '18px', marginTop: '2px' }}>⚠</span>
              <span>
                <b>No agent matches these filters.</b> {agents.length} {agents.length === 1 ? 'agent is' : 'agents are'} in {selectedDept?.dept_name ?? 'this department'}. Clear a filter to widen the view.
              </span>
            </div>
          )}

          {coverageTotal > 0 && coverageKnown < coverageTotal && (
            <div style={{
              display: 'flex',
              gap: '12px',
              alignItems: 'flex-start',
              padding: '13px 15px 14px',
              background: 'var(--card)',
              border: '1px solid var(--line)',
              borderRadius: '10px',
              borderLeft: '3px solid var(--o)',
            }} role="status">
              <span style={{ fontSize: '18px', marginTop: '2px' }}>⚠</span>
              <span>
                <b>Department coverage incomplete.</b> {coverageKnown} of {coverageTotal} active employees ({fmtPct(coveragePct)}) have a department mapping. Results below cover mapped employees only.
              </span>
            </div>
          )}

          {/* KPI row */}
          <div className="kpis">
            {kpis.map((k, i) => (
              <div
                key={i}
                className="kpi"
                style={k.healthPct == null ? undefined : { borderTopColor: completionColor(k.healthPct) }}
              >
                <div style={{ fontSize: '9.5px', letterSpacing: '.07em', textTransform: 'uppercase', color: 'var(--assigned)', fontWeight: 700 }}>{k.k}</div>
                <div style={{ fontSize: '26px', fontWeight: 700, color: 'var(--dark)', letterSpacing: '-.02em', marginTop: '7px' }}>{k.v}</div>
                <div style={{ fontSize: '10.5px', fontWeight: 600, marginTop: '4px' }}>{k.d}</div>
              </div>
            ))}
          </div>

          {/* Agents table */}
          {drill.error ? (
            <div style={{
              display: 'flex',
              gap: '12px',
              alignItems: 'center',
              padding: '13px 15px 14px',
              background: 'var(--card)',
              border: '1px solid var(--line)',
              borderRadius: '10px',
              borderLeft: '3px solid var(--o)',
            }} role="alert">
              <span style={{ fontSize: '18px' }}>⚠</span>
              <span><b>Could not load department agents.</b></span>
              <button type="button" style={{
                marginLeft: 'auto',
                background: 'none',
                border: 'none',
                cursor: 'pointer',
                fontSize: '18px',
                color: 'var(--grey)',
              }} onClick={drill.retry} title="Retry">↻</button>
            </div>
          ) : drill.loading ? (
            <GKLoading label="Loading department agents" />
          ) : (
            <div className="card tablewrap" ref={tableRef}>
              <table>
                <colgroup>
                  <col className="c-agent" />
                  <col className="c-code" />
                  <col className="c-loc" />
                  <col className="c-mgr" />
                  <col className="c-doj" />
                  <col className="c-comp" />
                  <col className="c-mod" />
                  <col className="c-crs" />
                  <col className="c-cert" />
                  <col className="c-avg" />
                  <col className="c-att" />
                  <col />
                </colgroup>
                <thead>
                  <tr>
                    <SortHeader label="Agent" sortKey="name" activeKey={sortKey} dir={sortDir} onSort={onSort} />
                    <SortHeader label="Emp code" sortKey="employee_code" activeKey={sortKey} dir={sortDir} onSort={onSort} />
                    <SortHeader label="Location" sortKey="location" activeKey={sortKey} dir={sortDir} onSort={onSort} />
                    <SortHeader label="Manager" sortKey="reporting_manager" activeKey={sortKey} dir={sortDir} onSort={onSort} />
                    <SortHeader label="DOJ" sortKey="doj" activeKey={sortKey} dir={sortDir} onSort={onSort} />
                    <SortHeader label="Completion" sortKey="completion_pct" activeKey={sortKey} dir={sortDir} onSort={onSort} numeric />
                    <th className="r">Modules</th>
                    <SortHeader label="Courses" sortKey="courses_completed" activeKey={sortKey} dir={sortDir} onSort={onSort} numeric />
                    <th className="r">Expert certified</th>
                    <SortHeader label="Avg score" sortKey="avg_assessment_score" activeKey={sortKey} dir={sortDir} onSort={onSort} numeric />
                    <SortHeader label="Attempts" sortKey="attempts_total" activeKey={sortKey} dir={sortDir} onSort={onSort} numeric />
                    <th>Course ladder</th>
                  </tr>
                </thead>
                <tbody>
                  {sortedAgents.length ? sortedAgents.flatMap((row) => {
                    const open = openAgent === row.employee_code
                    const toggle = () => setOpenAgent(open ? null : row.employee_code)
                    return [
                      <tr
                        key={row.employee_code}
                        className={'arow' + (open ? ' open' : '')}
                        tabIndex={0}
                        aria-expanded={open}
                        aria-controls={`dept-detail-${row.employee_code}`}
                        title={open ? 'Click to collapse' : 'Click to expand'}
                        onClick={toggle}
                        onKeyDown={(event) => {
                          if (event.key === 'Enter' || event.key === ' ') {
                            event.preventDefault()
                            toggle()
                          }
                        }}
                      >
                        <td><AgentWho row={row} /></td>
                        <td>{row.employee_code}</td>
                        <td>{displayOrDash(row.location)}</td>
                        <td>{displayOrDash(row.reporting_manager)}</td>
                        <td>{fmtDoj(row.doj)}</td>
                        <td className="r"><CompletionCell value={row.completion_pct} coursesAssigned={row.courses_assigned} /></td>
                        <td className="r num">{row.modules_done} / {row.modules_total}</td>
                        <td className="r num">{row.courses_completed} / {row.courses_assigned}</td>
                        <td className="r num">{row.certifications_held}</td>
                        <td className="r num">{scoreText(row.avg_assessment_score)}</td>
                        <td className="r num">{scoreText(row.attempts_total)}</td>
                        <td><CourseLadder row={row} /></td>
                      </tr>,
                      <tr
                        key={`${row.employee_code}-detail`}
                        id={`dept-detail-${row.employee_code}`}
                        className={'drow' + (open ? ' open' : '')}
                        hidden={!open}
                      >
                        <td colSpan={12}>
                          <AgentCourseDetail row={row} />
                        </td>
                      </tr>,
                    ]
                  }) : (
                    <tr><td colSpan={12} style={{ padding: '20px', textAlign: 'center', color: 'var(--assigned)', fontWeight: 600 }}>No agents found for this department</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          )}

          <Definitions
            formulas={[
              {
                term: "Completion",
                meaning: "Modules done ÷ modules assigned, for that agent. An agent with no assignment shows Not available rather than 0%.",
              },
              {
                term: "Avg completion",
                meaning: "Mean of every listed agent's completion. Agents with no assignment count as 0%, so the figure reflects the whole department, not just the enrolled part.",
              },
              {
                term: "Not started",
                meaning: "Assigned at least one course, with zero recorded learning activity.",
              },
              {
                term: "No assignment",
                meaning: "Active on roll with no LMS assignment at all. Distinct from Not started.",
              },
              {
                term: "Expert certified",
                meaning: "All content and assessments done, scoring 95% or above on every assessment. Anything below that bar is Completed.",
              },
              {
                term: "Ladder mix",
                meaning: "One segment per rung the agent holds across their courses, widest rung first. Click a row for the course-by-course detail.",
              },
            ]}
            notes={[
              "Every count on this screen carries its share, and every share its count.",
              "Filters apply to the table and to the KPI row above it, so the headline numbers always describe the rows you can see.",
              "Export carries the filtered set, so a shared CSV or PNG matches the screen it came from.",
              "Ladder order is Not Started, Incomplete, Completed, Expert Certified. The highest outcome per course wins.",
            ]}
            sources={[
              "Mple LMS course and module records, synced daily.",
              "HRMS roster for headcount, employee code, date of joining, manager and location.",
              "Assessment engine for average score and attempts.",
            ]}
          />
        </div>
      )}
      </section>
    </AcademyShell>
  )
}
