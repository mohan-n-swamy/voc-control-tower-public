/**
 * ComplianceReport.tsx — C5f Compliance report screen (#report)
 *
 * Weekly/monthly training completion card for leadership. Fixed 1040px width,
 * scaled into container by transform. Exports as PNG and CSV.
 *
 * Structure:
 * 1. Header — NorthstarOps logo + title + period range
 * 2. Benchmark banner — "95% completion. Below is unacceptable" (red/green)
 * 3. BLUF strip — module name, release+due dates, stats (Assigned/Completed/Pending/Overall)
 * 4. Top performers — 3 best markets (green)
 * 5. Needs intervention — 3 worst markets (red, accountability framing)
 * 6. Market × manager × module matrix — rows are markets, cols are modules + totals
 * 7. Footer — source, data accessed, counting rule, owner
 * 8. Definitions section — collapsed, carries formulas/notes/sources
 *
 * No individual learner names. Accountability lands on markets, managers, departments.
 * Individual detail lives behind manager's team screen (access-controlled).
 *
 * PNG export forces light theme + lands inside exported image when expanded.
 */
import { useRef, useMemo, useState, useEffect, Fragment } from 'react'
import { AcademyShell, GKLoading } from './academyKit'
import FreshnessLabel from '../../components/FreshnessLabel'
import { CopyExportButtons } from '../../components/CopyExportButtons'
import { useSyncFreshness } from '../../lib/useSyncFreshness'
import { useApi } from '../../api/client'
import {
  complianceReportUrl,
  displayOrDash,
  fmtPct,
  type ComplianceReportResponse,
  type ComplianceTeamRow,
} from '../../lib/academy-api'
import { fmtISTDate } from '../../lib/time'
import { SummaryBullets } from '../../components/SummaryBullets'
import './academy-design.css'
import './compliance-report.css'

/** "2026-07-19" or an ISO timestamp → "19 Jul 2026", in IST.
 *
 * Delegates to fmtISTDate: a bare toLocaleDateString formats in the viewer's
 * timezone, so a UTC-stored due date renders as the previous day for anyone
 * west of IST — a silently wrong deadline on a card that names managers.
 */
function formatDayMonth(value: string): string {
  return fmtISTDate(value)
}

/** D1 — the reporting window, built from the API's own period, never a literal. */
function formatDateRange(start: string, end: string, reportType: string): string {
  const prefix = reportType === 'monthly' ? 'Month to' : 'Week of'
  return reportType === 'monthly'
    ? `${prefix} ${formatDayMonth(end)}`
    : `${prefix} ${formatDayMonth(start)} to ${formatDayMonth(end)}`
}

function DefinitionsPanel(): JSX.Element {
  const [expanded, setExpanded] = useState(false)
  return (
    <details
      className="defsbody"
      open={expanded}
      onToggle={(e) => setExpanded((e.target as HTMLDetailsElement).open)}
      style={{ marginTop: 24, paddingTop: 16, borderTop: '1px solid var(--line)' }}
    >
      <summary style={{ cursor: 'pointer', fontWeight: 600, fontSize: 13 }}>Definitions</summary>
      <div style={{ marginTop: 12, fontSize: 12, lineHeight: 1.6, color: 'var(--body)' }}>
        <div style={{ marginBottom: 12 }}>
          <h4 style={{ fontWeight: 600, marginBottom: 4 }}>Formulas</h4>
          <ul style={{ marginLeft: 20, listStyle: 'disc' }}>
            <li><strong>Assigned:</strong> learners on roll for the reported module</li>
            <li><strong>Completed:</strong> learners who finished that module</li>
            <li><strong>Pending:</strong> assigned − completed</li>
            <li><strong>Overall completion:</strong> completed ÷ assigned × 100, across all markets</li>
            <li><strong>Per-cell completion:</strong> learners completing that module in that market ÷ that market's roll × 100</li>
            <li><strong>Benchmark:</strong> 95%. At or above reads green, below reads red.</li>
            <li><strong>Cell colour:</strong> ≥95 green · 70–94 amber · &lt;70 red</li>
          </ul>
        </div>
        <div style={{ marginBottom: 12 }}>
          <h4 style={{ fontWeight: 600, marginBottom: 4 }}>Notes</h4>
          <ul style={{ marginLeft: 20, listStyle: 'disc' }}>
            <li>This card must read standalone. Every number carries its label, denominator and as-of date.</li>
            <li>No individual learner is ever named here. Accountability lands on markets, managers and departments.</li>
            <li>The benchmark is 95%, and the framing is deliberate: below it is unacceptable, not merely below average.</li>
            <li>Percentages are of each market's own roll, so markets of different sizes compare fairly.</li>
            <li>The report covers the modules named in its header, not the full catalogue.</li>
          </ul>
        </div>
        <div>
          <h4 style={{ fontWeight: 600, marginBottom: 4 }}>Sources</h4>
          <ul style={{ marginLeft: 20, listStyle: 'disc' }}>
            <li>Mple module events aggregated by market and manager</li>
            <li>Manager relationship from the FieldSpecialist master record (HMO)</li>
            <li>Period boundaries from the report's own week or month selection</li>
          </ul>
        </div>
      </div>
    </details>
  )
}

interface ExportRow {
  market: string
  manager: string | null
  [key: string]: string | number | null | undefined
}

/** A4 — one multi-select filter, mirroring the mock's `.ms` control.
 *
 * Button shows the field name and a summary of the selection ("All 6 cities",
 * "2 departments", or the single value); the panel carries Select all / Clear
 * and a checkbox per option. Closes on outside click and on Escape.
 *
 * Empty selection is rendered as "None selected" rather than silently meaning
 * "everything" — a filter that reads as all-selected while showing nothing is
 * how a manager ends up absent from a card without anyone noticing.
 */
function MultiSelect({
  label,
  noun,
  options,
  selected,
  onChange,
}: {
  label: string
  noun: string
  options: string[]
  selected: Set<string>
  onChange: (next: Set<string>) => void
}): JSX.Element {
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onDocClick = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false)
    }
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', onDocClick)
    document.addEventListener('keydown', onEsc)
    return () => {
      document.removeEventListener('mousedown', onDocClick)
      document.removeEventListener('keydown', onEsc)
    }
  }, [open])

  const summary =
    selected.size === options.length
      ? `All ${options.length} ${noun}`
      : selected.size === 0
        ? 'None selected'
        : selected.size === 1
          ? [...selected][0]
          : `${selected.size} ${noun}`

  const toggle = (opt: string) => {
    const next = new Set(selected)
    if (next.has(opt)) next.delete(opt)
    else next.add(opt)
    onChange(next)
  }

  return (
    <div ref={rootRef} style={{ position: 'relative' }}>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        aria-haspopup="true"
        style={{
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'flex-start',
          gap: 2,
          minWidth: 150,
          maxWidth: 220,
          padding: '5px 8px',
          background: 'var(--canvas)',
          border: `1px solid ${selected.size === options.length ? 'var(--line)' : '#F7941D'}`,
          borderRadius: 5,
          cursor: 'pointer',
          textAlign: 'left',
        }}
      >
        <em
          style={{
            fontStyle: 'normal',
            fontSize: 8,
            fontWeight: 700,
            letterSpacing: '.08em',
            textTransform: 'uppercase',
            color: 'var(--secondary)',
          }}
        >
          {label}
        </em>
        <span style={{ fontSize: 11, fontWeight: 700, lineHeight: 1.25, color: 'var(--dark)' }}>{summary}</span>
      </button>
      {open && (
        <div
          style={{
            position: 'absolute',
            zIndex: 40,
            top: 'calc(100% + 5px)',
            left: 0,
            width: 270,
            maxHeight: 300,
            overflowY: 'auto',
            background: 'var(--canvas)',
            border: '1px solid var(--line)',
            borderRadius: 6,
            boxShadow: '0 4px 16px rgba(0,0,0,.12)',
            padding: 6,
          }}
        >
          <div style={{ display: 'flex', gap: 6, marginBottom: 6 }}>
            {[
              { label: 'Select all', next: () => new Set(options) },
              { label: 'Clear', next: () => new Set<string>() },
            ].map((b) => (
              <button
                key={b.label}
                type="button"
                onClick={() => onChange(b.next())}
                style={{
                  font: '700 10px Montserrat, sans-serif',
                  padding: '4px 9px',
                  borderRadius: 5,
                  border: '1px solid var(--line)',
                  background: 'var(--card)',
                  color: 'var(--grey)',
                  cursor: 'pointer',
                }}
              >
                {b.label}
              </button>
            ))}
          </div>
          {options.map((opt) => (
            <label
              key={opt}
              style={{
                display: 'flex',
                alignItems: 'flex-start',
                gap: 8,
                padding: '5px 6px',
                borderRadius: 5,
                cursor: 'pointer',
                fontSize: 11,
              }}
            >
              <input
                type="checkbox"
                checked={selected.has(opt)}
                onChange={() => toggle(opt)}
                style={{ accentColor: '#F7941D', width: 13, height: 13, marginTop: 1, flex: 'none' }}
              />
              <span>{opt}</span>
            </label>
          ))}
        </div>
      )}
    </div>
  )
}

/** A3 — one ranked standing table, keyed on (city, manager).
 *
 * Red renders pending-of-assigned and the never-opened share, because those are
 * the numbers a manager has to act on. Green renders cleared-of-assigned. Rows
 * arrive pre-ranked from the server; this never re-sorts them, so the ordering
 * rules stay in one place.
 */
function StandingList({
  rows,
  mode,
  maxAssigned,
}: {
  rows: ComplianceTeamRow[]
  mode: 'bad' | 'good'
  maxAssigned: number
}): JSX.Element {
  if (rows.length === 0) {
    return (
      <p className="rpempty">
        {mode === 'bad'
          ? 'No manager team is below the bar in this scope. Nothing to chase.'
          : 'No manager team has reached the bar in this scope yet.'}
      </p>
    )
  }
  // A manager can run teams in more than one city; the tag keeps two rows for
  // the same name from reading as a duplicate.
  const nameCounts = rows.reduce<Record<string, number>>((m, t) => {
    m[t.manager_name] = (m[t.manager_name] ?? 0) + 1
    return m
  }, {})

  return (
    <ol>
      {rows.map((t, i) => {
        // Bar length encodes team SIZE, sqrt-scaled so a 191-learner team reads
        // bigger than an n=2 without swamping it; the fill encodes completion.
        const railPct = Math.max(8, Math.round(Math.sqrt(t.assigned / Math.max(1, maxAssigned)) * 100))
        // Never-opened is drawn as the hatched remainder, clamped so the two
        // segments can never sum past the track.
        const nvPct = mode === 'bad' ? Math.min(100 - t.completion_pct, t.not_started_pct) : 0
        return (
          <li key={`${t.manager_email}-${t.city}-${t.department}`}>
            <span className="rk num">{i + 1}</span>
            <div className="nm">
              <b>
                {t.manager_name}
                {nameCounts[t.manager_name] > 1 && <span className="tag">{nameCounts[t.manager_name]} teams</span>}
              </b>
              <u>
                {t.city} <i>&middot;</i> {t.department}
              </u>
            </div>
            <div className="pn">
              <b className="num">
                {(mode === 'bad' ? t.pending : t.completed).toLocaleString('en-IN')}
              </b>
              <u className="num">
                {mode === 'bad' ? 'pending' : 'cleared'} of {t.assigned.toLocaleString('en-IN')}
              </u>
            </div>
            <div className="mrail">
              <div className="mcell">
                <div className="mtrk" style={{ width: `${railPct}%` }}>
                  <i className="f" style={{ width: `${t.completion_pct}%` }} />
                  {nvPct > 0 && <i className="nv" style={{ width: `${nvPct}%` }} />}
                </div>
              </div>
              <span className="sz num">
                {t.assigned.toLocaleString('en-IN')} learner{t.assigned === 1 ? '' : 's'}
              </span>
            </div>
            <div className="sub num">
              {mode === 'bad'
                ? `${fmtPct(t.completion_pct, 1)} done, ${t.completed.toLocaleString('en-IN')} of ${t.assigned.toLocaleString('en-IN')}. ${fmtPct(t.not_started_pct, 1)} never opened. ${fmtPct(t.overdue_pct, 1)} past due.`
                : `${fmtPct(t.completion_pct, 1)} cleared, ${t.completed.toLocaleString('en-IN')} of ${t.assigned.toLocaleString('en-IN')}.`}
            </div>
          </li>
        )
      })}
    </ol>
  )
}

/** A percentage cell: number over a thin meter, banded against the benchmark. */
/** Scale the fixed-1040 card down to fit its container — the mock's `rpFit()`.
 *
 * The card's width is deliberately fixed so the exported PNG has a stable
 * layout. Without this, any viewport under 1040px CLIPS it: `.rpscroll` is
 * `overflow-x: hidden`, so at a 390px pane the right 650px of the card —
 * Completed, Pending, Overall and the entire green standings table — is simply
 * invisible, with no scrollbar to reveal it. Measured, not assumed.
 *
 * Scales down only (never up, which would blur a 1040px design) and sets the
 * wrapper height to the scaled height so the transform leaves no gap.
 */
function useFitToWidth(
  scrollRef: React.RefObject<HTMLDivElement>,
  fitRef: React.RefObject<HTMLDivElement>,
  cardRef: React.RefObject<HTMLDivElement>,
  ready: boolean,
): void {
  useEffect(() => {
    const scroll = scrollRef.current
    const fit = fitRef.current
    const card = cardRef.current
    if (!ready || !scroll || !fit || !card) return

    const apply = () => {
      const pane = scroll.clientWidth
      if (!pane) return
      const scale = Math.min(1, pane / 1040)
      fit.style.transform = scale < 1 ? `scale(${scale})` : 'none'
      scroll.style.height = `${Math.ceil(card.offsetHeight * scale)}px`
    }

    apply()
    // Observe the card too: filters change its height, and the wrapper height
    // must follow or the page keeps a stale gap below the card.
    const ro = new ResizeObserver(apply)
    ro.observe(scroll)
    ro.observe(card)
    window.addEventListener('resize', apply)
    return () => {
      ro.disconnect()
      window.removeEventListener('resize', apply)
    }
  }, [scrollRef, fitRef, cardRef, ready])
}

function PctCell({ pct }: { pct: number }): JSX.Element {
  const band = pct >= 95 ? '95' : pct >= 70 ? '70' : '0'
  return (
    <div className="rpc">
      <b className={`num g${band}`}>{fmtPct(pct, 1)}</b>
      <div className="meter">
        <i className={`b${band}`} style={{ width: `${Math.min(100, Math.max(0, pct))}%` }} />
      </div>
    </div>
  )
}

export function ComplianceReport(): JSX.Element {
  const cardRef = useRef<HTMLDivElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const fitRef = useRef<HTMLDivElement>(null)
  const [reportType, setReportType] = useState<'weekly' | 'monthly'>('weekly')

  // A4 — course selection changes the SQL scope, so it goes to the server.
  // null = "no filter" (every course). An explicit Set — INCLUDING the empty
  // set from Clear — is the user's selection. Folding Clear into the all-
  // sentinel made Clear a no-op and single-select a 6-uncheck chore (bug,
  // 2026-07-31): cleared and everything must be distinct states.
  const [courseSel, setCourseSel] = useState<Set<string> | null>(null)
  // City and department narrow the rendered teams, not the query, so they stay
  // client side. Same null-vs-Set contract as courseSel.
  const [citySel, setCitySel] = useState<Set<string> | null>(null)
  const [deptSel, setDeptSel] = useState<Set<string> | null>(null)

  const url = useMemo(
    () =>
      complianceReportUrl({
        report_type: reportType,
        courses: courseSel !== null && courseSel.size > 0 ? [...courseSel] : undefined,
      }),
    [reportType, courseSel],
  )

  const { data, loading, error } = useApi<ComplianceReportResponse>(url)

  // Called before the early returns below — hooks cannot run conditionally.
  // Reattach after loading finishes: the card and its refs do not exist earlier.
  useFitToWidth(scrollRef, fitRef, cardRef, !loading && !error && data != null)
  const { lastSyncedAt, nextSyncEta, partial } = useSyncFreshness(data?.as_of ?? null)

  if (loading) return <GKLoading />
  if (error || !data) {
    return (
      <AcademyShell view="report">
        <section id="report">
          <div className="card" style={{ padding: 24 }}>
            <p style={{ color: 'var(--status-error)' }}>Failed to load compliance report.</p>
          </div>
        </section>
      </AcademyShell>
    )
  }

  // A4 — city and department narrow which teams are shown, so they are applied
  // here rather than server side. Everything derived from them is recomputed:
  // filtering rows while leaving the headline totals and the standings at their
  // unfiltered values would put a scoped table under an unscoped number.
  const cityOptions = [...new Set(data.teams.map((t) => t.city))].sort()
  const deptOptions = [...new Set(data.teams.map((t) => t.department))].sort()

  const cityActive = citySel === null ? new Set(cityOptions) : citySel
  const deptActive = deptSel === null ? new Set(deptOptions) : deptSel
  const filtersOn =
    (citySel !== null && citySel.size < cityOptions.length) ||
    (deptSel !== null && deptSel.size < deptOptions.length) ||
    (courseSel !== null && courseSel.size > 0)

  const teams = data.teams.filter((t) => cityActive.has(t.city) && deptActive.has(t.department))

  // Re-gate at the benchmark on the filtered set, keeping the server's rules:
  // red by pending desc, green by team size desc, and a manager below the bar
  // in ANY visible city suppressed from green.
  const scopedAssigned = teams.reduce((s, t) => s + t.assigned, 0)
  const scopedCompleted = teams.reduce((s, t) => s + t.completed, 0)
  const scopedPending = scopedAssigned - scopedCompleted
  const scopedOverall = scopedAssigned ? (scopedCompleted / scopedAssigned) * 100 : 0

  const below = teams.filter((t) => t.completion_pct < data.benchmark)
  const failingManagers = new Set(below.map((t) => t.manager_email))
  const needsIntervention = filtersOn
    ? [...below].sort((a, b) => b.pending - a.pending || b.assigned - a.assigned).slice(0, 10)
    : data.needs_intervention
  const meetingTheBar = filtersOn
    ? teams
        .filter((t) => t.completion_pct >= data.benchmark && !failingManagers.has(t.manager_email))
        .sort((a, b) => b.assigned - a.assigned || b.completion_pct - a.completion_pct)
        .slice(0, 10)
    : data.meeting_the_bar

  const assigned = filtersOn ? scopedAssigned : data.assigned
  const completed = filtersOn ? scopedCompleted : data.completed
  const pending = filtersOn ? scopedPending : data.pending
  const overall = filtersOn ? scopedOverall : data.overall_completion_pct

  const benchmarkMet = overall >= data.benchmark

  const resetFilters = () => {
    setCourseSel(null)
    setCitySel(null)
    setDeptSel(null)
  }

  // Meter rails scale against the largest team in scope, so bar length stays
  // comparable across both standings.
  const maxAssigned = Math.max(1, ...teams.map((t) => t.assigned))

  // Evidence matrix groups by department, worst team first, capped per group.
  // A large department must not push the card to ten pages; teams beyond the
  // cap collapse into one rollup row that still carries their totals, so
  // nothing is silently dropped.
  const MATRIX_CAP = 8
  const deptGroups = [...new Set(teams.map((t) => t.department))].sort().map((department) => {
    const all = teams
      .filter((t) => t.department === department)
      .sort((a, b) => a.completion_pct - b.completion_pct)
    const assignedSum = all.reduce((s, t) => s + t.assigned, 0)
    const completedSum = all.reduce((s, t) => s + t.completed, 0)
    const shown =
      all.length <= MATRIX_CAP
        ? all
        : all.filter((t) => t.completion_pct < data.benchmark).slice(0, MATRIX_CAP)
    const rest = all.filter((t) => !shown.includes(t))
    const restAssigned = rest.reduce((s, t) => s + t.assigned, 0)
    const restCompleted = rest.reduce((s, t) => s + t.completed, 0)
    return {
      department,
      all,
      shown,
      rest,
      assigned: assignedSum,
      completed: completedSum,
      pct: assignedSum ? (completedSum / assignedSum) * 100 : 0,
      restAssigned,
      restCompleted,
      restPct: restAssigned ? (restCompleted / restAssigned) * 100 : 0,
      restBelow: rest.filter((t) => t.completion_pct < data.benchmark).length,
    }
  })

  // A1 — export mirrors the on-card grain: dept → city → manager, one row per
  // team, with all three rates so the CSV carries the same accountability the
  // card does. Built from the FILTERED teams, so an exported CSV always matches
  // the card the exporter was looking at.
  const exportHeaders = [
    'Department',
    'City',
    'Manager',
    'Assigned',
    'Completed',
    'Pending',
    'Completion %',
    'Never started %',
    'Overdue %',
  ]
  const exportRows: ExportRow[] = teams.map((row) => ({
    market: row.city,
    manager: row.manager_name,
    Department: row.department,
    City: row.city,
    Manager: row.manager_name,
    Assigned: row.assigned,
    Completed: row.completed,
    Pending: row.pending,
    'Completion %': fmtPct(row.completion_pct, 1),
    'Never started %': fmtPct(row.not_started_pct, 1),
    'Overdue %': fmtPct(row.overdue_pct, 1),
  }))

  // D1 — dates come from the API. A string literal renders a wrong date on a
  // leadership artifact every cycle after the month it was written.
  const releasedLabel = data.released_at ? formatDayMonth(data.released_at) : '—'
  const dueLabel = data.due_on ? formatDayMonth(data.due_on) : '—'
  const scopeLabel =
    data.courses_in_scope.length === 0
      ? 'No course in scope'
      : data.courses_in_scope.length === 1
        ? data.courses_in_scope[0]
        : `${data.courses_in_scope.length} courses`

  return (
    <AcademyShell view="report">
      <section id="report">
        {/* Header */}
        <div className="head" style={{ marginBottom: 24 }}>
          <div>
            <h1>Compliance report</h1>
            <SummaryBullets items={[
              'Weekly training completion card for managers.',
              'Export as PNG and send.',
            ]} />
          </div>
          <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
            {/* Period selector */}
            <div style={{ display: 'inline-flex', gap: 4 }} role="group" aria-label="Reporting period">
              <button
                className={`btn sm ${reportType === 'weekly' ? 'prim' : ''}`}
                onClick={() => setReportType('weekly')}
              >
                Weekly
              </button>
              <button
                className={`btn sm ${reportType === 'monthly' ? 'prim' : ''}`}
                onClick={() => setReportType('monthly')}
              >
                Monthly
              </button>
            </div>
            {/* Export buttons */}
            <CopyExportButtons
              filename={`training-compliance-report-${reportType}`}
              headers={exportHeaders}
              rows={exportRows.map((r) => exportHeaders.map((h) => r[h] ?? ''))}
              modes={['png', 'csv']}
              pngTarget={cardRef}
              asOf={data.as_of}
              label="compliance report"
            />
          </div>
        </div>

        {/* A4 — course, city and department selection drive the report.
            Course refetches (it changes the SQL scope); city and department
            narrow the rendered teams. */}
        <div
          style={{
            display: 'flex',
            gap: 8,
            alignItems: 'flex-end',
            flexWrap: 'wrap',
            marginBottom: 12,
          }}
        >
          <MultiSelect
            label="Course"
            noun="courses"
            options={data.courses_in_scope}
            selected={courseSel === null ? new Set(data.courses_in_scope) : courseSel}
            onChange={(next) =>
              setCourseSel(next.size === data.courses_in_scope.length ? null : next)
            }
          />
          <MultiSelect
            label="City"
            noun="cities"
            options={cityOptions}
            selected={cityActive}
            onChange={(next) => setCitySel(next.size === cityOptions.length ? null : next)}
          />
          <MultiSelect
            label="Department"
            noun="departments"
            options={deptOptions}
            selected={deptActive}
            onChange={(next) => setDeptSel(next.size === deptOptions.length ? null : next)}
          />
          {filtersOn && (
            <button
              type="button"
              onClick={resetFilters}
              style={{
                padding: '6px 10px',
                fontSize: 11,
                cursor: 'pointer',
                border: '1px solid var(--line)',
                borderRadius: 5,
                background: 'none',
              }}
            >
              Reset filters
            </button>
          )}
        </div>

        {/* Freshness label */}
        <FreshnessLabel lastSyncedAt={lastSyncedAt} nextSyncEta={nextSyncEta} partial={partial} />

        {/* Report card — 1040px fixed, ported from
            design/TrainingAcademy LMS Dashboard FINAL.html#report. Fixed width is
            deliberate: the exported PNG must have a stable layout regardless of
            the exporter's viewport. */}
        <div ref={scrollRef} className="rpscroll" style={{ margin: '24px auto', maxWidth: 1040 }}>
          <div ref={fitRef} className="rpfit">
            <div ref={cardRef} className="rpcard">
              {/* Header */}
              <div className="rphead">
                <div className="rpbrand">
                  <img
                    className="lgc"
                    src={`${import.meta.env.BASE_URL}assets/TrainingAcademy-brand/logo-horizontal-color.png`}
                    alt="Northstar Operations"
                  />
                  <span>TrainingAcademy, Learning and Development</span>
                </div>
                <div className="rptitle">
                  <b>
                    {reportType === 'weekly' ? 'Weekly' : 'Monthly'} training compliance report card
                  </b>
                  <span className="num">
                    {formatDateRange(data.period_start, data.period_end, data.report_type)}
                  </span>
                </div>
              </div>

              {/* Scope line — replaces the filter bar inside the exported image,
                  so a shared PNG still states what it was filtered to. */}
              <div className="rpscopeline">
                Scope: {scopeLabel} &middot;{' '}
                {citySel === null ? `all ${cityOptions.length} cities` : [...citySel].join(', ') || 'no cities selected'} &middot;{' '}
                {deptSel === null
                  ? `all ${deptOptions.length} departments`
                  : [...deptSel].join(', ') || 'no departments selected'}{' '}
                &middot; {formatDateRange(data.period_start, data.period_end, data.report_type)}
              </div>

              {/* Benchmark banner */}
              <div className={`rpbench${benchmarkMet ? ' ok' : ''}`}>
                <b>Benchmark: 95% completion.</b>
                <span>
                  {benchmarkMet
                    ? 'At or above the bar. Hold the line.'
                    : 'Anything below is unacceptable.'}
                </span>
              </div>

              {/* BLUF strip */}
              <div className="rpbluf">
                <div className="rpblufL">
                  <SummaryBullets items={[
                    scopeLabel,
                    `Released ${releasedLabel}, due ${dueLabel}.`,
                    `Every figure on this card covers ${data.courses_in_scope.length === 1 ? 'this course' : 'all courses in scope'}, as of ${data.as_of ? formatDayMonth(data.as_of) : '—'}.`,
                  ]} />
                </div>
                <div className="rpstats">
                  <div className="rpstat">
                    <h4>Assigned</h4>
                    <b className="num">{assigned.toLocaleString('en-IN')}</b>
                    <u className="num">
                      {teams.length} manager {teams.length === 1 ? 'team' : 'teams'} in scope
                    </u>
                  </div>
                  <div className="rpstat">
                    <h4>Completed</h4>
                    <b className="num">{completed.toLocaleString('en-IN')}</b>
                    <u className="num">
                      {fmtPct((completed / Math.max(1, assigned)) * 100, 1)} of{' '}
                      {assigned.toLocaleString('en-IN')}
                    </u>
                  </div>
                  <div className="rpstat">
                    <h4>Pending</h4>
                    <b className="num">{pending.toLocaleString('en-IN')}</b>
                    <u className="num">
                      {fmtPct((pending / Math.max(1, assigned)) * 100, 1)} of{' '}
                      {assigned.toLocaleString('en-IN')}
                    </u>
                  </div>
                  <div className="rpstat big">
                    <h4>Overall completion</h4>
                    <b className={`num ${benchmarkMet ? 'ok' : 'bad'}`}>{fmtPct(overall, 1)}</b>
                    <u className="num">
                      {benchmarkMet
                        ? 'At or above the 95% bar'
                        : `${fmtPct(data.benchmark - overall, 1)} points below the bar, ${pending.toLocaleString('en-IN')} learners short`}
                    </u>
                  </div>
                </div>
              </div>

              {/* A3 — the two standings, side by side */}
              <div className="rpstandh">
                <h2>Manager standings</h2>
                <SummaryBullets items={[
                  'Below the bar ranks by learners pending, so the biggest backlog leads.',
                  'At or above the bar ranks by team size, so the largest team held to 95% leads.',
                  'The 95% gate keeps a manager off both tables.',
                ]} />
              </div>
              <div className="rpstand">
                <section className="rpst bad">
                  <header>
                    <h3>Needs intervention</h3>
                    <b className="num">
                      {needsIntervention.length}{' '}
                      {needsIntervention.length === 1 ? 'team' : 'teams'}
                    </b>
                  </header>
                  <p className="rpstsub">Below the 95% bar, most pending first.</p>
                  <StandingList rows={needsIntervention} mode="bad" maxAssigned={maxAssigned} />
                  <div className="rpstfoot">
                    {needsIntervention.length > 0
                      ? `${needsIntervention
                          .reduce((s, t) => s + t.pending, 0)
                          .toLocaleString('en-IN')} learners pending across these teams. Manager follow up required${
                          data.due_on ? ` before ${dueLabel}` : ''
                        }.`
                      : 'Nothing pending in this scope.'}
                  </div>
                </section>
                <section className="rpst good">
                  <header>
                    <h3>Meeting the bar</h3>
                    <b className="num">
                      {meetingTheBar.length} {meetingTheBar.length === 1 ? 'team' : 'teams'}
                    </b>
                  </header>
                  <p className="rpstsub">At or above the 95% bar, largest team first.</p>
                  <StandingList rows={meetingTheBar} mode="good" maxAssigned={maxAssigned} />
                  <div className="rpstfoot">
                    {meetingTheBar.length > 0
                      ? 'Recognise these managers in the ops review.'
                      : 'No team has reached the bar in this scope yet.'}
                  </div>
                </section>
              </div>

              {/* A5 — the exclusion is stated, never silently dropped */}
              {data.excluded_learner_count > 0 && (
                <div className="rpexcl">
                  <b>{data.excluded_learner_count} learners excluded</b>
                  <span>
                    No reporting manager mapped. They sit outside every percentage and both tables
                    above, because no manager is accountable for a learner they do not own.
                  </span>
                </div>
              )}

              {/* S2 — an unmeasurable overdue % is declared, not shown as zero */}
              {data.courses_missing_window.length > 0 && (
                <div className="rpexcl">
                  <b>
                    Overdue not measurable for {data.courses_missing_window.length}{' '}
                    {data.courses_missing_window.length === 1 ? 'course' : 'courses'}
                  </b>
                  <span>
                    No completion window is configured, so the overdue figure reads 0% and must not
                    be read as &ldquo;nothing is late&rdquo;: {data.courses_missing_window.join(', ')}.
                  </span>
                </div>
              )}

              {/* A1/A2 — evidence matrix, grouped by department */}
              <div className="rpev">
                <div className="rpsech">
                  <h3>Completion by department, city and manager</h3>
                  <span>
                    Percent of assigned learners who completed, with the share who never opened the
                    course and the share now past due. Worst team first inside each department.
                  </span>
                </div>
                <table className="rptab">
                  <thead>
                    <tr>
                      <th className="lft" style={{ width: '16%' }}>City</th>
                      <th className="lft" style={{ width: '22%' }}>Manager</th>
                      <th style={{ width: '14%' }}>Completion</th>
                      <th style={{ width: '12%' }}>Never started</th>
                      <th style={{ width: '12%' }}>Past due</th>
                      <th style={{ width: '8%' }}>Assigned</th>
                      <th style={{ width: '8%' }}>Completed</th>
                      <th style={{ width: '8%' }}>Pending</th>
                    </tr>
                  </thead>
                  <tbody>
                    {teams.length === 0 ? (
                      <tr>
                        <td className="lft rpempty" colSpan={8}>
                          No manager team matches these filters. Widen the city or department
                          selection.
                        </td>
                      </tr>
                    ) : (
                      deptGroups.map((group) => (
                        <Fragment key={group.department}>
                          <tr className="grp">
                            <td className="lft" colSpan={8}>
                              <b>{group.department}</b>
                              <u>
                                {group.all.length} manager{' '}
                                {group.all.length === 1 ? 'team' : 'teams'} &middot;{' '}
                                {group.completed.toLocaleString('en-IN')} of{' '}
                                {group.assigned.toLocaleString('en-IN')} completed,{' '}
                                {fmtPct(group.pct, 1)}
                                {group.rest.length > 0
                                  ? ` · showing the ${group.shown.length} furthest from the bar`
                                  : ''}
                              </u>
                            </td>
                          </tr>
                          {group.shown.map((t) => (
                            <tr key={`${t.manager_email}-${t.city}`}>
                              <td className="lft">{t.city}</td>
                              <td className="lft">{t.manager_name}</td>
                              <td>
                                <PctCell pct={t.completion_pct} />
                              </td>
                              <td className="num">{fmtPct(t.not_started_pct, 1)}</td>
                              <td className="num">{fmtPct(t.overdue_pct, 1)}</td>
                              <td className="num">{t.assigned.toLocaleString('en-IN')}</td>
                              <td className="num">{t.completed.toLocaleString('en-IN')}</td>
                              <td className="num">{t.pending.toLocaleString('en-IN')}</td>
                            </tr>
                          ))}
                          {group.rest.length > 0 && (
                            <tr className="roll">
                              <td className="lft" colSpan={2}>
                                <b>
                                  {group.rest.length} more{' '}
                                  {group.rest.length === 1 ? 'team' : 'teams'} in {group.department}
                                </b>
                                <u>
                                  {group.restBelow > 0
                                    ? `${group.restBelow} still below the bar, `
                                    : 'all at or above the bar, '}
                                  {group.restCompleted.toLocaleString('en-IN')} of{' '}
                                  {group.restAssigned.toLocaleString('en-IN')} completed
                                </u>
                              </td>
                              <td className="num rollc">{fmtPct(group.restPct, 1)}</td>
                              <td className="num">—</td>
                              <td className="num">—</td>
                              <td className="num">{group.restAssigned.toLocaleString('en-IN')}</td>
                              <td className="num">{group.restCompleted.toLocaleString('en-IN')}</td>
                              <td className="num">
                                {(group.restAssigned - group.restCompleted).toLocaleString('en-IN')}
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      ))
                    )}
                  </tbody>
                  {teams.length > 0 && (
                    <tfoot>
                      <tr className="grp">
                        <td className="lft">
                          <b>All in scope</b>
                        </td>
                        <td className="lft">
                          <b>
                            {teams.length} manager {teams.length === 1 ? 'team' : 'teams'}
                          </b>
                        </td>
                        <td>
                          <PctCell pct={overall} />
                        </td>
                        <td className="num">—</td>
                        <td className="num">—</td>
                        <td className="num">
                          <b>{assigned.toLocaleString('en-IN')}</b>
                        </td>
                        <td className="num">
                          <b>{completed.toLocaleString('en-IN')}</b>
                        </td>
                        <td className="num">
                          <b>{pending.toLocaleString('en-IN')}</b>
                        </td>
                      </tr>
                    </tfoot>
                  )}
                </table>
              </div>

              {/* Footer */}
              <div className="rpfoot">
                <div>
                  <b>Source</b> Mple LMS completion snapshot, aggregated by department, city and
                  reporting manager.
                </div>
                <div>
                  <b>Data accessed</b> {displayOrDash(data.as_of)}
                </div>
                <div>
                  <b>Counting rule</b> Each learner is counted once per course and matched by
                  employee ID. A course counts as complete only when every module in it is done.
                  Learners with no reporting manager are excluded and counted above.
                </div>
                <div>
                  <b>Owner</b> Learning and Development, Northstar Operations.
                </div>
              </div>
            </div>
          </div>
        </div>
        {/* Definitions section (outside card, collapses with exports) */}
        <div style={{ maxWidth: 1040, margin: '24px auto' }}>
          <DefinitionsPanel />
        </div>
      </section>
    </AcademyShell>
  )
}

export default ComplianceReport
