import { fmtISTDate } from '../../lib/time'
import { useMemo, useRef, useState } from 'react'
import { AcademyShell, GKLoading, StackBar } from './academyKit'
import FreshnessLabel from '../../components/FreshnessLabel'
import { CopyExportButtons } from '../../components/CopyExportButtons'
import { SummaryBullets } from '../../components/SummaryBullets'
import type { CellValue } from '../../lib/export-utils'
import './academy-design.css'
import { useApi } from '../../api/client'
import { useSyncFreshness } from '../../lib/useSyncFreshness'
import {
  summaryUrl,
  fmtPct,
  fmtPctBare,
  type OrgKPI,
} from '../../lib/academy-api'
import {
  dashboardExportDatasets,
  type DashboardExportDataset,
  departmentDetailHref,
  trainingDetailHref,
  trainingLadderRows,
  type TrainingLadderRow,
} from './dashboardHelpers'
import { SearchSelect } from './SearchSelect'

function num(v: number | null | undefined): string {
  return (v ?? 0).toLocaleString('en-IN')
}

function pctOf(part: number, whole: number): number {
  return whole > 0 ? (part / whole) * 100 : 0
}

interface RingProps {
  r: number
  pct: number
  color: string
  title: string
}

/**
 * Ring — SVG arc for adoption funnel. Four concentric rings at r=62, 50, 38, 26.
 * Circumference = 2πr. Dasharray = pct * circumference + space for remainder.
 */
function Ring({ r, pct, color, title }: RingProps): JSX.Element {
  const circumference = 2 * Math.PI * r
  const dasharray = `${(pct / 100) * circumference} ${circumference}`
  return (
    <circle
      className="arc"
      cx="75"
      cy="75"
      r={r}
      fill="none"
      stroke={color}
      strokeWidth="9"
      strokeLinecap="round"
      strokeDasharray={dasharray}
      transform="rotate(-90 75 75)"
    >
      <title>{title}</title>
    </circle>
  )
}

interface AdoptionRowProps {
  label: string
  definition: string
  count: number
  total: number
  color: string
}

function AdoptionRow({
  label,
  definition,
  count,
  total,
  color,
}: AdoptionRowProps): JSX.Element {
  const pct = pctOf(count, total)
  return (
    <div className="adrow">
      <i className="sw" style={{ background: color }}></i>
      <div className="adtx">
        <b>{label}</b>
        <u>{definition}</u>
      </div>
      <div className="adnum">
        <b className="num">{num(count)}</b>
        <u className="num">{fmtPct(pct)}</u>
      </div>
      <div className="meter">
        <i style={{ width: `${pct}%`, background: color }}></i>
      </div>
    </div>
  )
}

interface BarRowProps {
  label: string
  sub?: string
  pct: number
  absolute: number
  href?: string
}

function BarRow({
  label,
  sub,
  pct,
  absolute,
  href,
}: BarRowProps): JSX.Element {
  const isGood = pct >= 75
  const content = (
    <>
      {/*
        The space before <em> is LOAD-BEARING. The design writes
        `…standards <em>412 assigned</em>` and .bars .lbl em carries no margin,
        so that literal space is the only separator. JSX drops whitespace between
        expressions, which is why prod showed `Diagnostic Test2 assigned` and
        `activities2,076 modules`.
      */}
      <div className="lbl">
        {href ? <a href={href}>{label}</a> : label}
        {sub && <> <em>{sub}</em></>}
      </div>
      <div className="pct">
        <b className="num">{fmtPct(pct)}</b>
        <em className="num">{num(absolute)}</em>
      </div>
      <div className={`meter ${isGood ? 'g' : ''}`}>
        <i style={{ width: `${pct}%` }}></i>
      </div>
    </>
  )
  return <div className="row">{content}</div>
}

/**
 * A KPI tile's percentage, in the design's own shape: the number, then the sign
 * as a separate <small> (design.body.html renders `73.4<small>%</small>` and
 * .kpi .v small styles it apart from the digits).
 *
 * The sign is suppressed when the value is absent, so a missing metric reads
 * "Not available" and never "Not available%".
 */
function PctValue({ value }: { value: number | null | undefined }): JSX.Element {
  const text = fmtPctBare(value)
  const hasValue = text !== 'Not available'
  return (
    <div className="v num">
      {text}
      {hasValue && <small>%</small>}
    </div>
  )
}

interface BarKeyProps {
  unit: string
}

function BarKey({ unit }: BarKeyProps): JSX.Element {
  return (
    <div className="bkey">
      <span>
        <i
          className="bar"
          style={{
            background: 'linear-gradient(90deg,#17A578,#33C094)',
          }}
        ></i>
        75% and above
      </span>
      <span>
        <i
          className="bar"
          style={{
            background: 'linear-gradient(90deg,#F7941D,#FBB04E)',
          }}
        ></i>
        Below 75%
      </span>
      <span>{unit}</span>
    </div>
  )
}

interface TrainingLadderMixProps {
  rows: TrainingLadderRow[]
}

/** Category composition uses the existing locked ladder strip and counts. */
export function TrainingLadderMix({ rows }: TrainingLadderMixProps): JSX.Element {
  return <div className="bars">{rows.map(row => (
    <div className="row" key={row.trainingId}>
      <div className="lbl"><a href={trainingDetailHref(row.trainingId)}>{row.trainingName}</a>{' '}<em>{num(row.total)} assigned</em></div>
      <StackBar counts={row.counts} />
    </div>
  ))}</div>
}

export function DeliveryTrend({ title, rows, metric, grain }: {
  title: string
  rows: NonNullable<OrgKPI['delivery_monthly']>
  metric: 'unique_people_trained' | 'courses_delivered'
  grain: 'monthly' | 'weekly'
}): JSX.Element {
  if (rows.length === 0) {
    return <div className="card"><h2>{title}</h2><div className="sub">No dated completions in the current assignment records for this scope.</div></div>
  }
  const maximum = Math.max(1, ...rows.map(row => row[metric]))
  return <div className="card">
    <h2>{title}</h2>
    <div className="sub">{metric === 'unique_people_trained' ? 'Distinct learners completing at least one module' : 'Completed learner × course pairs'}, last {rows.length} {grain === 'monthly' ? 'months' : 'weeks'}</div>
    <div className="tkey"><span><i className="sw" style={{ background: metric === 'courses_delivered' ? '#2D7DD2' : '#F7941D' }} />{title}</span><span>Count with change from previous period below</span></div>
    <div className="trend">{rows.map((row, index) => {
      const value = row[metric]
      const previous = rows[index - 1]?.[metric]
      const delta = previous == null ? 'first' : previous === 0 ? value === 0 ? '0%' : '—' : `${value >= previous ? '+' : ''}${Math.round(100 * (value - previous) / previous)}%`
      const [day, month, year] = fmtISTDate(`${row.period_start}T00:00:00+05:30`).split(' ')
      return <div className="tcol" key={row.period_start} title={`${row.period_start}: ${num(value)}`}>
        <b><span className="num">{num(value)}</span><u className={`num ${previous == null || value >= previous ? 'up' : 'dn'}`} title={delta === '—' ? 'Percentage change undefined from zero' : undefined}>{delta}</u></b>
        <div className="tbars"><i className={metric === 'courses_delivered' ? 'd' : undefined} style={{ height: `${100 * value / maximum}%` }} /></div>
        <span>{grain === 'weekly' ? `${day} ${month}` : month}<small>{year?.slice(-2)}</small></span>
      </div>
    })}</div>
  </div>
}

interface DashboardContentProps {
  data: OrgKPI
  city: string
  department: string
  hub: string
  onCity: (v: string) => void
  onDepartment: (v: string) => void
  onHub: (v: string) => void
}

export function DashboardContent({
  data,
  city,
  department,
  hub,
  onCity,
  onDepartment,
  onHub,
}: DashboardContentProps): JSX.Element {
  const enrolled = data.enrolled_users
  const headcount = data.headcount_assigned
  const [grain, setGrain] = useState<'monthly' | 'weekly'>('monthly')
  const [period, setPeriod] = useState(12)
  const delivery = (grain === 'monthly' ? data.delivery_monthly : data.delivery_weekly)?.slice(-period)
  const adopted = data.learners_adopted
  const completed = data.learners_completed
  const doingNow = data.learners_doing
  const notStarted = data.learners_not_started
  const completedAll = data.learners_completed_all
  const unassigned = Math.max(0, headcount - enrolled)

  const ladderRows = useMemo(
    () => trainingLadderRows(data.ladder_by_training),
    [data.ladder_by_training]
  )

  // PNG export rasterises this whole section, so the ref lives on the root.
  const sectionRef = useRef<HTMLElement>(null)
  const exports = useMemo(() => dashboardExportDatasets(data), [data])
  // One CSV carrying every dataset the screen renders (KPIs, adoption,
  // departments, trainings, module types, ladder mix), each as its own
  // titled block with a header row. Previously only the five KPI rows went
  // out (Mohan 2026-08-28: "only summary comes").
  const exportRows = useMemo<CellValue[][]>(() => {
    const blocks: [string, DashboardExportDataset][] = [
      ['KPIs', exports.kpis],
      ['Adoption', exports.adoption],
      ['Departments', exports.departments],
      ['Trainings', exports.trainings],
      ['Module types', exports.moduleTypes],
      ['Ladder by training', exports.ladderByTraining],
      ['Courses covered', exports.coursesCovered],
      ['Work delivered', { headers: ['Period start (IST)', 'Unique people trained', 'Courses delivered'], rows: (delivery ?? []).map(row => [row.period_start, row.unique_people_trained, row.courses_delivered]) }],
    ]
    const out: CellValue[][] = []
    for (const [title, ds] of blocks) {
      if (out.length > 0) out.push([])
      out.push([title])
      out.push(ds.headers)
      out.push(...ds.rows)
    }
    return out
  }, [exports, delivery])

  return (
    <section id="dash" ref={sectionRef}>
      {/* Header */}
      <div className="head">
        <div>
          <h1>Training analytics</h1>
          <div id="dhScope">
            <SummaryBullets items={[
              'Adoption and completion across active MPLE learners.',
              ...(department || hub || city
                ? [`Scoped to ${[department, hub || city].filter(Boolean).join(', ')}.`]
                : []),
            ]} />
          </div>
        </div>
        <div className="filters">
          <SearchSelect
            id="dhCity"
            label="City"
            allLabel="All cities"
            value={city}
            onChange={onCity}
            options={data.filter_options?.locations ?? []}
            title="City"
          />
          {city && (data.filter_options?.hubs ?? []).length > 0 && (
            <SearchSelect
              id="dhHub"
              label="Hub"
              allLabel="All hubs"
              value={hub}
              onChange={onHub}
              options={data.filter_options?.hubs ?? []}
              title="Hub"
            />
          )}
          <SearchSelect
            id="dhDept"
            label="Department"
            allLabel="All departments"
            value={department}
            onChange={onDepartment}
            options={data.filter_options?.departments ?? []}
            title="Department"
          />
          <SearchSelect id="dhGrain" label="Delivery grain" allLabel={null} value={grain} onChange={value => {
            const next = value as 'monthly' | 'weekly'
            setGrain(next)
            setPeriod(next === 'monthly' ? 12 : 5)
          }} options={[{ value: 'monthly', label: 'Monthly' }, { value: 'weekly', label: 'Weekly' }]} />
          <SearchSelect id="dhPer" label="Delivery period" allLabel={null} value={String(period)} onChange={value => setPeriod(Number(value))}
            options={(grain === 'monthly' ? [12, 6, 3] : [5, 4, 2]).map(value => ({ value: String(value), label: `Last ${value} ${grain === 'monthly' ? 'months' : 'weeks'}` }))}
          />
          <div className="exp">
            <CopyExportButtons
              filename="academy_training_analytics"
              headers={[]}
              rows={exportRows}
              asOf={data.last_synced_at ?? null}
              modes={['csv', 'png']}
              pngTarget={sectionRef}
              label="Training analytics"
            />
          </div>
        </div>
      </div>

      {/* KPIs */}
      <div className="kpis">
        <div className="card kpi">
          <h3>Enrolled learners</h3>
          <div className="v num">{num(enrolled)}</div>
          <div className="s">Active on at least one learning path</div>
        </div>
        {/*
          The design renders a KPI percentage as `73.4<small>%</small>` — the
          sign lives in MARKUP because .kpi .v small is sized and coloured
          separately. fmtPct also appends one, so pairing them printed `85%%` in
          prod. fmtPctBare is the number alone; PctValue keeps the two in step so
          a null never renders "Not available%".
        */}
        <div className="card kpi">
          <h3>Adopted</h3>
          <PctValue value={data.pct_adopted} />
          <div className="s" style={{ color: 'var(--g)' }}>
            {num(adopted)} learners started at least one module
          </div>
        </div>
        <div className="card kpi">
          <h3>Completed</h3>
          <PctValue value={data.pct_completed} />
          <div className="s">
            {num(completed)} learners finished all assigned modules
          </div>
        </div>
        <div className="card kpi">
          <h3>Not started</h3>
          <div className="v num">{num(notStarted)}</div>
          <div className="s" style={{ color: 'var(--o)' }}>
            {fmtPct(pctOf(notStarted, enrolled))} of enrolled learners
          </div>
        </div>
        <div className="card kpi">
          <h3>Avg completion</h3>
          <PctValue value={data.avg_completion_pct} />
          <div className="s">Mean learner completion across assigned courses</div>
        </div>
        <div className="card kpi">
          <h3>Course takeups</h3>
          <div className="v num">{data.course_takeups == null ? 'Not available' : num(data.course_takeups)}</div>
          <div className="s">Distinct learner × course pairs with activity</div>
        </div>
      </div>

      {/* Status band */}
      <div className="band">
        <h2>Status</h2>
        <p>Where adoption and completion stand right now</p>
      </div>

      {/* Main grid */}
      <div className="grid">
        {/* Four locked adoption rows must remain visible in exports. */}
        <div className="card" style={{ maxHeight: 'none' }}>
          <h2>Adoption funnel</h2>
          <div className="sub">Where all {num(headcount)} active registered learners stand today</div>
          <div className="donutwrap">
            <div className="rings">
              <svg
                viewBox="0 0 150 150"
                width="150"
                height="150"
                role="img"
                aria-label="Adoption funnel rings"
              >
                {/* Outer ring background */}
                <circle cx="75" cy="75" r="62" fill="none" stroke="var(--rtrk2)" strokeWidth="9"></circle>
                {/* Ring 1: Completed all */}
                <Ring
                  r={62}
                  pct={pctOf(completedAll, headcount)}
                  color="#17A578"
                  title={`Completed all assigned: ${num(completedAll)} learners, ${fmtPct(
                    pctOf(completedAll, headcount)
                  )} of ${num(headcount)}`}
                />
                {/* Ring 2 background */}
                <circle cx="75" cy="75" r="50" fill="none" stroke="var(--rtrk2)" strokeWidth="9"></circle>
                {/* Ring 2: Doing courses */}
                <Ring
                  r={50}
                  pct={pctOf(doingNow, headcount)}
                  color="#F7941D"
                  title={`Doing courses: ${num(doingNow)} learners, ${fmtPct(
                    pctOf(doingNow, headcount)
                  )} of ${num(headcount)}`}
                />
                {/* Ring 3 background */}
                <circle cx="75" cy="75" r="38" fill="none" stroke="var(--rtrk2)" strokeWidth="9"></circle>
                {/* Ring 3: Assigned, nothing started */}
                <Ring
                  r={38}
                  pct={pctOf(notStarted, headcount)}
                  color="#C0549F"
                  title={`Assigned, nothing started: ${num(notStarted)} learners, ${fmtPct(
                    pctOf(notStarted, headcount)
                  )} of ${num(headcount)}`}
                />
                {/* Ring 4 background */}
                <circle cx="75" cy="75" r="26" fill="none" stroke="var(--rtrk2)" strokeWidth="9"></circle>
                {/* Ring 4: Registered, no assignment */}
                <Ring
                  r={26}
                  pct={pctOf(unassigned, headcount)}
                  color="#98A0A6"
                  title={`Registered, no assignment: ${num(unassigned)} learners, ${fmtPct(
                    pctOf(unassigned, headcount)
                  )} of ${num(headcount)}`}
                />
              </svg>
              <div className="ringc">
                <b className="num">{fmtPct(data.pct_adopted)}</b>
                <span>Adopted</span>
              </div>
            </div>
          </div>
          <div className="adnote">
            Adopted means recorded learning activity.{' '}
            <b className="num">{num(adopted)} of {num(enrolled)}</b> enrolled learners. Green and orange arcs show those learners as a share of all {num(headcount)} active registered learners.
          </div>
          <div className="adlist" style={{ flex: 'none', overflow: 'visible' }}>
            <AdoptionRow
              label="Completed all assigned"
              definition="Every assigned module done"
              count={completedAll}
              total={headcount}
              color="#17A578"
            />
            <AdoptionRow
              label="Doing courses"
              definition="Started, at least one module left"
              count={doingNow}
              total={headcount}
              color="#F7941D"
            />
            <AdoptionRow
              label="Assigned, nothing started"
              definition="Assigned, no recorded learning activity"
              count={notStarted}
              total={headcount}
              color="#C0549F"
            />
            <AdoptionRow
              label="Registered, no assignment"
              definition="Active registry learner with no assignment"
              count={unassigned}
              total={headcount}
              color="#98A0A6"
            />
          </div>
          <div className="adfoot">
            <span>Not adopted yet</span>
            <b className="num">
              {num(notStarted + unassigned)} learners,{' '}
              {fmtPct(pctOf(notStarted + unassigned, headcount))}
            </b>
          </div>
        </div>

        {/* Completion by training */}
        <div className="card">
          <h2>Completion by training</h2>
          <div className="sub">Learners completed vs assigned</div>
          <BarKey unit="Percent complete with learner count below" />
          <div className="bars">
            {data.by_training.map((t, i) => (
              <BarRow
                key={i}
                label={t.training_name}
                sub={`${num(t.headcount_assigned)} assigned`}
                pct={t.pct_completed}
                absolute={Math.round((t.pct_completed / 100) * t.headcount_assigned)}
                href={trainingDetailHref(t.training_id)}
              />
            ))}
          </div>
        </div>

        {/* Completion by module type */}
        <div className="card">
          <h2>Completion by module type</h2>
          <div className="sub">Across all trainings</div>
          <BarKey unit="Percent complete with completed module assignments below" />
          <div className="bars">
            {data.by_module_type.map((m, i) => (
              <BarRow
                key={i}
                label={m.module_type}
                sub={`${num(m.assignment_count)} modules`}
                pct={m.pct_completed}
                absolute={m.completed_count}
              />
            ))}
          </div>
        </div>

        <div className="card">
          <h2>Learners by courses covered</h2>
          <div className="sub">Distinct courses with activity per learner; {data.course_takeups == null ? 'takeups unavailable' : `${num(data.course_takeups)} takeups total`}</div>
          <div className="bkey"><span>Learner count with share of active registered learners below</span></div>
          <div className="bars">{data.courses_covered == null ? <div className="sub">Not available</div> : [...data.courses_covered].sort((a, b) => b.course_count - a.course_count).map(row => <div className="row" key={row.course_count}>
            <div className="lbl">{row.course_count === 0 ? 'None yet' : `${num(row.course_count)} ${row.course_count === 1 ? 'course' : 'courses'}`}</div>
            <div className="pct"><b className="num">{num(row.learners)}</b><em className="num">{fmtPct(pctOf(row.learners, headcount))}</em></div>
            <div className="meter"><i style={{ width: `${pctOf(row.learners, headcount)}%` }} /></div>
          </div>)}</div>
        </div>

        {/* Completion by department (span2) */}
        <div className="card span2">
          <h2>Completion by department</h2>
          <div className="sub">Learners completed vs enrolled</div>
          {data.department_coverage && data.department_coverage.unknown > 0 && (
            <div style={{ padding: '7px 15px 0', fontSize: '9.5px', color: 'var(--mag)' }}>
              ⚠️ Coverage: {num(data.department_coverage.unknown)} learners with unknown
              department
            </div>
          )}
          <div className="bars">
            {data.by_dept.map((d, i) => (
              <BarRow
                key={i}
                label={d.dept_name}
                href={departmentDetailHref(d.dept_code)}
                sub={`${num(d.enrolled_users)} learners`}
                pct={d.pct_completed}
                absolute={Math.round((d.pct_completed / 100) * d.enrolled_users)}
              />
            ))}
          </div>
        </div>
      </div>

      <div className="band"><h2>Work delivered</h2><p>Completed training in the current assignment records</p></div>
      <div className="grid grid2">
        {delivery == null ? <div className="card">Work delivered is not available</div> : <>
          <DeliveryTrend title="Unique people trained" rows={delivery} metric="unique_people_trained" grain={grain} />
          <DeliveryTrend title="Courses delivered" rows={delivery} metric="courses_delivered" grain={grain} />
        </>}
      </div>

      {/* Ladder mix band */}
      <div className="band">
        <h2>Ladder mix</h2>
        <p>Certification outcomes by training</p>
      </div>

      {/* Ladder list */}
      <div className="card">
        <TrainingLadderMix rows={ladderRows} />
      </div>

      {/* Definitions */}
      <details className="defs" open>
        <summary>Definitions, notes and sources</summary>
        <div className="defsbody">
          <div className="defcol">
            <h4>Formulas</h4>
            <dl>
              <dt>Enrolled learners</dt>
              <dd>Learners carrying at least one active assignment.</dd>
              <dt>Adopted %</dt>
              <dd>
                Learners who have started at least one module, as a share of enrolled.
              </dd>
              <dt>Completed %</dt>
              <dd>
                Learners who finished every module in all their assigned trainings.
              </dd>
              <dt>Avg completion %</dt>
              <dd>
                Mean of individual completion percent across all assigned modules.
              </dd>
            </dl>
          </div>
          <div className="defcol">
            <h4>Notes</h4>
            <ul style={{ marginLeft: '1em', fontSize: '10.5px' }}>
              <li>Learning activity means a completion, recorded completion date, attempt or score; login activity is unavailable.</li>
              <li>City, hub and department filters scope every metric. Funnel shares use all active registered learners; adopted and completed KPI shares use enrolled learners.</li>
              <li>Course takeups count distinct learner × course pairs with learning activity. Courses covered groups all active registered learners by that count.</li>
              <li>Delivery uses completion dates in Asia/Kolkata, current assignment waves and current curriculum only. Earlier waves are not included; this is not a complete historical training ledger. Current month and week are partial.</li>
              <li>Unique people trained counts learners completing at least one module in a period. Courses delivered counts fully completed learner × course pairs at their last module completion date. Undated completions cannot be placed in a period.</li>
            </ul>
          </div>
          <div className="defcol">
            <h4>Sources</h4>
            <ul style={{ marginLeft: '1em', fontSize: '10.5px' }}>
              <li>GET /v1/TrainingAcademy/summary (OrgKPI)</li>
              <li>MPLE module completions, attempts and scores</li>
              <li>Active MPLE user registry (excluding vendor accounts and learner exclusions)</li>
            </ul>
          </div>
        </div>
      </details>
    </section>
  )
}

export function Dashboard(): JSX.Element {
  // Dashboard scope filters. City + department re-query /summary server-side
  // (the KPIs are org-aggregated, so they cannot be narrowed client-side). The
  // option lists come from data.filter_options (unfiltered), so a chosen scope
  // never strands the user with an empty dropdown.
  const [city, setCity] = useState('')
  const [department, setDepartment] = useState('')
  const [hub, setHub] = useState('')
  const { data, loading, error, retry } = useApi<OrgKPI>(
    summaryUrl({
      city: city || undefined,
      department: department || undefined,
      hub: hub || undefined,
    }),
  )
  const freshness = useSyncFreshness(data?.last_synced_at)

  if (loading && !data) {
    return (
      <AcademyShell view="dash">
        <GKLoading />
      </AcademyShell>
    )
  }

  if (error) {
    return (
      <AcademyShell view="dash">
        <section id="dash">
          <div style={{ padding: '40px 20px', textAlign: 'center' }}>
            <h2 style={{ marginBottom: '10px' }}>Unable to load dashboard</h2>
            <p style={{ marginBottom: '20px', fontSize: '11px', color: 'var(--grey)' }}>
              {error}
            </p>
            <button
              onClick={retry}
              style={{
                padding: '8px 16px',
                background: 'var(--o)',
                color: '#fff',
                border: 'none',
                borderRadius: '6px',
                cursor: 'pointer',
                fontWeight: '600',
                fontSize: '11px',
              }}
            >
              Retry
            </button>
          </div>
        </section>
      </AcademyShell>
    )
  }

  if (!data) {
    return (
      <AcademyShell view="dash">
        <section id="dash">
          <div style={{ padding: '40px 20px', textAlign: 'center', color: 'var(--grey)' }}>
            No data available
          </div>
        </section>
      </AcademyShell>
    )
  }

  return (
    <AcademyShell view="dash">
      <DashboardContent
        data={data}
        city={city}
        department={department}
        hub={hub}
        onCity={(v) => {
          // Changing city invalidates the hub (a hub belongs to one city); reset
          // it so the user is never stranded on a hub that isn't in the new city.
          setCity(v)
          setHub('')
        }}
        onDepartment={setDepartment}
        onHub={setHub}
      />
      <div style={{ marginTop: '20px', textAlign: 'right', fontSize: '9px', color: 'var(--assigned)' }}>
        <FreshnessLabel {...freshness} />
      </div>
    </AcademyShell>
  )
}

export default Dashboard
