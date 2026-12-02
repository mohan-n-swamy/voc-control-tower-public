/**
 * Course.tsx — TrainingAcademy S2 course detail view.
 * Enrolment, module funnel, and outcomes for a single course across all learners.
 *
 * API: getTraining(trainingId, signal?, filters) → TrainingDetailResponse
 * Renders: section#course with full course-detail card stack
 * Filters: by city, by department (optional selects)
 * Sorting: learner table by completion % ascending (latest wave only per learner)
 * Export: both PNG and CSV
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import { Definitions, AcademyShell, GKLoading, useLadderColorMap } from './academyKit'
import './academy-design.css'
import { useApi } from '../../api/client'
import { useSyncFreshness } from '../../lib/useSyncFreshness'
import { CopyExportButtons } from '../../components/CopyExportButtons'
import { SummaryBullets } from '../../components/SummaryBullets'
import {
  trainingDetailUrl,
  trainingLearnersUrl,
  trainingsUrl,
  type LadderLevel,
  type TrainingDetailResponse,
  type TrainingLearnersResponse,
  type TrainingListResponse,
  type TrainingFilters,
} from '../../lib/academy-api'
// LADDER_LABEL / LADDER_COLOR live in ladder-levels, which is the module that
// derives them from LADDER_LEVELS. academy-api re-imports them for its own use
// but does not re-export them.
import {
  LADDER_ORDER,
  LADDER_LABEL,
  LADDER_COLOR,
  LADDER_DESCRIPTION,
} from '../../lib/ladder-levels'
import { fmtDoj, fmtPct, displayOrDash } from '../../lib/academy-api'
import { SearchSelect } from './SearchSelect'

interface CourseRow {
  learner_name: string
  learner_code: string
  dept: string
  hub: string
  ladder_level: LadderLevel
  assigned_at: string
  completed_at: string | null
  completion_pct: number
  avg_score: number | null
  attempts: number | null
}

// Locked design meter bands: orange, blue, green.
function health(pct: number): string {
  if (pct > 90) return 'h2'
  if (pct > 70) return 'h1'
  return 'h0'
}

// Format large numbers with en-IN locale (thousands separator)
function fmt(n: number): string {
  return n.toLocaleString('en-IN')
}

export default function Course({
  initialTrainingId = null,
}: {
  /** From #TrainingAcademy/course/{trainingId}. Deep links must open THAT course. */
  initialTrainingId?: string | null
} = {}): JSX.Element {
  const [trainingId, setTrainingId] = useState<string | null>(initialTrainingId)
  const [cityFilter, setCityFilter] = useState('')
  const [deptFilter, setDeptFilter] = useState('')
  const ladderColors = useLadderColorMap()

  // Load all trainings to build the course picker
  const trainings = useApi<TrainingListResponse>(trainingsUrl())
  const trainingList = useMemo(() => trainings.data?.trainings ?? [], [trainings.data])

  // A hash change to another course must actually switch the view, so the URL
  // param wins whenever it is present and differs from local state.
  useEffect(() => {
    if (initialTrainingId) {
      setTrainingId(initialTrainingId)
    }
  }, [initialTrainingId])

  // Fall back to the first course only when the URL names none.
  useEffect(() => {
    if (!trainingId && !initialTrainingId && trainingList.length > 0) {
      setTrainingId(trainingList[0].training_id)
    }
  }, [trainingId, initialTrainingId, trainingList])

  // Load detail for selected training
  const filters: TrainingFilters = {}
  if (cityFilter) filters.location = cityFilter
  if (deptFilter) filters.department = deptFilter

  const detailUrl = trainingId ? trainingDetailUrl(trainingId, filters) : null
  const detail = useApi<TrainingDetailResponse>(detailUrl)

  // Per-learner roster (GET /trainings/{id}/learners) — same filters as detail.
  const learnersUrl = trainingId ? trainingLearnersUrl(trainingId, filters) : null
  const learners = useApi<TrainingLearnersResponse>(learnersUrl)
  useSyncFreshness(detail.data?.last_synced_at)


  // City and department options come from the training-list's own
  // filter_options (locations = real cities, departments = real depts), NOT
  // department_breakdown — that only holds department names, so the old code
  // populated the CITY dropdown with department values (and made cityOptions ===
  // deptOptions). These are the unfiltered, canonical option lists the backend
  // already computes for exactly this purpose.
  const cityOptions = useMemo(
    () => trainings.data?.filter_options?.locations ?? [],
    [trainings.data],
  )

  const deptOptions = useMemo(
    () => trainings.data?.filter_options?.departments ?? [],
    [trainings.data],
  )

  // Build course rows from the learners roster (latest wave per learner, the
  // backend already filters by city/dept via the query params above).
  const courseRows = useMemo<CourseRow[]>(() => {
    const rows = learners.data?.rows ?? []
    return rows
      .map((r) => ({
        learner_name: r.learner_name,
        learner_code: r.employee_code,
        dept: r.department,
        hub: displayOrDash(r.hub_name),
        ladder_level: r.ladder_level,
        assigned_at: r.assigned_at,
        completed_at: r.completed_at,
        completion_pct: r.completion_pct,
        avg_score: r.avg_score,
        attempts: r.attempts,
      }))
      .sort((a, b) => a.completion_pct - b.completion_pct)
  }, [learners.data])

  // KPIs from detail response
  const kpis = useMemo(() => {
    if (!detail.data) return []
    return [
      {
        label: 'Assigned',
        value: fmt(detail.data.headcount_assigned),
        sub: 'Learners assigned to this course',
      },
      {
        label: 'Completed',
        value: fmt(detail.data.headcount_completed),
        sub: fmtPct(100 * detail.data.headcount_completed / (detail.data.headcount_assigned || 1)) + ' of ' + fmt(detail.data.headcount_assigned) + ' assigned',
        color: '#0F7A58',
      },
      {
        label: 'Incomplete',
        value: fmt(detail.data.headcount_assigned - detail.data.headcount_completed),
        sub: fmtPct(100 * (detail.data.headcount_assigned - detail.data.headcount_completed) / (detail.data.headcount_assigned || 1)) + ' of ' + fmt(detail.data.headcount_assigned) + ' assigned',
      },
      {
        label: 'Not Started',
        value: fmt(detail.data.headcount_assigned - detail.data.headcount_adopted),
        sub: fmtPct(100 * (detail.data.headcount_assigned - detail.data.headcount_adopted) / (detail.data.headcount_assigned || 1)) + ' of ' + fmt(detail.data.headcount_assigned) + ' assigned',
        color: detail.data.headcount_assigned - detail.data.headcount_adopted > 0 ? '#C9720C' : undefined,
      },
      {
        label: 'Valid certificates',
        value: fmt(detail.data.headcount_certified),
        sub: fmtPct(100 * detail.data.headcount_certified / (detail.data.headcount_assigned || 1)) + ' of ' + fmt(detail.data.headcount_assigned) + ' assigned',
      },
    ]
  }, [detail.data])

  // Ladder mix: count learners by outcome across all courses
  const ladderMix = useMemo(() => {
    if (!detail.data || !detail.data.ladder_counts) return []
    const mix = LADDER_ORDER
      .filter((level) => detail.data.ladder_counts && (detail.data.ladder_counts[level] ?? 0) > 0)
      .map((level) => ({
        level,
        count: detail.data.ladder_counts[level] ?? 0,
      }))
    return mix
  }, [detail.data])

  const totalAssigned = detail.data?.headcount_assigned ?? 0

  // Module funnel: per module, count of learners who finished it
  const moduleFunnel = useMemo(() => {
    if (!detail.data || !detail.data.module_funnel) return []
    return detail.data.module_funnel
  }, [detail.data])

  // Score bands: learners grouped by score range
  const scoreBands = useMemo(() => {
    if (!detail.data) return []
    // Wired to GET /trainings/{id}.score_bands (built in training_service.py:
    // band_ge_90 / band_70_89 / band_50_69 / band_lt_50 + scored_count).
    const sb = (detail.data.score_bands ?? {}) as Record<string, number | null>
    const scored = Number(sb.scored_count ?? 0)
    return [
      { label: '90 to 100', color: '#17A578', count: Number(sb.band_ge_90 ?? 0) },
      { label: '70 to 89', color: '#2D7DD2', count: Number(sb.band_70_89 ?? 0) },
      { label: '50 to 69', color: '#F7941D', count: Number(sb.band_50_69 ?? 0) },
      { label: 'Below 50', color: '#C0549F', count: Number(sb.band_lt_50 ?? 0) },
    ].map((b) => ({ ...b, scored, pct: scored > 0 ? Math.round((100 * b.count) / scored) : 0 }))
  }, [detail.data])

  // Certification split by ladder tier
  const certSplit = useMemo(() => {
    if (!detail.data || !detail.data.ladder_counts) return []
    return LADDER_ORDER.map((level) => ({
      level,
      count: detail.data.ladder_counts[level] ?? 0,
      label: LADDER_LABEL[level] ?? level,
      // Description from the canonical ladder config, keyed by rung_id — never a
      // hardcoded label literal (mig-177 retired the 5-tier labels; a `=== 'Certified'`
      // check silently matched none and showed "No activity yet" for every rung).
      explainer: LADDER_DESCRIPTION[level] ?? '',
    }))
  }, [detail.data])

  const sectionRef = useRef<HTMLElement>(null)

  // CSV dataset. Built here (not inside CopyExportButtons) because the shape is
  // CSV = the learner roster the table renders (every assigned learner and
  // their completion state, same filters, same sort), preceded by a short
  // summary block and followed by the module funnel and department breakdown.
  // Mohan 2026-08-28: "in course export I need everyone assigned and their
  // completion status as rows, same as what is in display".
  const csvRows = useMemo<string[][]>(() => {
    if (!detail.data) return []
    const trainingName = detail.data.training_name
    const rows: string[][] = [
      ['Course', trainingName],
      ['Modules in course', String(detail.data.module_count)],
      ['City filter', cityFilter || 'All cities'],
      ['Department filter', deptFilter || 'All departments'],
      ['Learners assigned', String(totalAssigned)],
      [],
    ]

    rows.push(['Learners on this course'])
    rows.push([
      'Learner', 'Employee code', 'Department', 'Hub', 'Ladder',
      'Assigned on', 'Completed on', 'Completion %', 'Avg score', 'Attempts',
    ])
    for (const r of courseRows) {
      rows.push([
        r.learner_name,
        r.learner_code,
        r.dept,
        r.hub,
        LADDER_LABEL[r.ladder_level] ?? r.ladder_level,
        r.assigned_at ?? '',
        r.completed_at ?? '',
        String(r.completion_pct),
        r.avg_score == null ? '' : String(r.avg_score),
        r.attempts == null ? '' : String(r.attempts),
      ])
    }

    rows.push([])
    rows.push(['Module funnel'])
    rows.push(['Position', 'Module', 'People finished', 'Drop from previous'])
    for (const m of detail.data.module_funnel ?? []) {
      rows.push([
        String(m.module_position),
        m.module_name,
        String(m.people_finished),
        m.drop_from_previous == null ? 'Not available' : String(m.drop_from_previous),
      ])
    }

    const depts = detail.data.department_breakdown ?? []
    if (depts.length > 0) {
      rows.push([])
      rows.push(['Department breakdown'])
      rows.push(['Department', 'Assigned', 'Adopted', 'Completed'])
      for (const d of depts) {
        rows.push([
          d.department ?? 'Not available',
          String(d.headcount_assigned ?? 0),
          String(d.headcount_adopted ?? 0),
          String(d.headcount_completed ?? 0),
        ])
      }
    }

    return rows
  }, [detail.data, cityFilter, deptFilter, totalAssigned, courseRows])

  const isLoading = trainings.loading || detail.loading || learners.loading

  return (
    // Every other TrainingAcademy screen wraps its <section> in AcademyShell; this one
    // did not, so Course detail rendered with NO RAIL AT ALL — no nav, no theme
    // toggle, no ladder legend (observed in prod 2026-07-29). The shell also
    // supplies the .app grid the design CSS lays out against.
    <AcademyShell view="course" lastSyncedAt={detail.data?.last_synced_at ?? null}>
      <section id="course" ref={sectionRef}>
        <div className="head">
          <div>
            <h1>{detail.data?.training_name || 'Course detail'}</h1>
            <SummaryBullets items={[detail.data
                ? `${totalAssigned} learners assigned, ${detail.data.module_count} modules in this course.`
                : 'Enrolment, module funnel and outcomes for one course.']} />
          </div>
          <div className="filters">
            <SearchSelect
              id="cdPick"
              label="Course"
              allLabel={null}
              value={trainingId || ''}
              onChange={setTrainingId}
              options={trainingList.map((t) => ({ value: t.training_id, label: t.training_name }))}
              title="Course"
            />

            <SearchSelect
              id="cdCity"
              label="City"
              allLabel="All cities"
              value={cityFilter}
              onChange={setCityFilter}
              options={cityOptions}
              title="City"
            />

            <SearchSelect
              id="cdDept"
              label="Department"
              allLabel="All departments"
              value={deptFilter}
              onChange={setDeptFilter}
              options={deptOptions}
              title="Department"
            />

            {/*
              Golden rule 7: PNG and CSV, both real. The mock's menu buttons are
              inert because it is a static mock; shipping a dead "Download PNG"
              is worse than shipping none, so CopyExportButtons does the work
              while keeping the design's .exp/.expmenu shell.
            */}
            <div className="exp">
              <CopyExportButtons
                filename={`course-detail-${(detail.data?.training_name ?? 'course')
                  .replace(/[^A-Za-z0-9]+/g, '-')
                  .replace(/^-|-$/g, '')
                  .slice(0, 50)}`}
                rows={csvRows}
                asOf={detail.data?.last_synced_at ?? null}
                modes={['csv', 'png']}
                pngTarget={sectionRef}
                label="Course detail"
              />
            </div>
          </div>
        </div>

        <div id="cdBody" className="lp2">
          {isLoading && <GKLoading label="Loading course detail" />}

          {!isLoading && detail.data && (
            <>
              {/* KPI row + ladder mix bar */}
              <div className="card" style={{ padding: '14px 15px 15px', display: 'flex', flexDirection: 'column', gap: '12px' }}>
                <div className="lpagg">
                  {kpis.map((kpi, i) => (
                    <div key={i} className="lpa">
                      <h4>{kpi.label}</h4>
                      <div className="v num">{kpi.value}</div>
                      <div className="s" style={kpi.color ? { color: kpi.color } : undefined}>
                        {kpi.sub}
                      </div>
                    </div>
                  ))}
                </div>

                {/* Ladder mix bar */}
                {ladderMix.length > 0 && (
                  <div>
                    <div className="mixbar">
                      {ladderMix.map((item) => (
                        <i
                          key={item.level}
                          style={{
                            flex: item.count,
                            background: ladderColors[item.level] || LADDER_COLOR[item.level],
                          }}
                          title={`${LADDER_LABEL[item.level]}: ${item.count}`}
                        />
                      ))}
                    </div>
                    <div className="cdkey">
                      {ladderMix.map((item) => (
                        <span key={item.level}>
                          <i
                            style={{
                              background: ladderColors[item.level] || LADDER_COLOR[item.level],
                            }}
                          />
                          <b>{item.count}</b>
                          {/* fmtPct already carries the sign — the extra literal
                              `%` here printed `(100%%)` in prod. */}
                          {LADDER_LABEL[item.level]} ({fmtPct(100 * item.count / totalAssigned)})
                        </span>
                      ))}
                    </div>
                  </div>
                )}
              </div>

              {/* 3-column grid: Module funnel, Cohort scores, Certification split */}
              <div className="cdgrid">
                {/* Module funnel */}
                <div className="card">
                  <h2>Module funnel</h2>
                  <div className="sub">Learners who finished each module, in order</div>
                  <div className="bkey">
                    <span>
                      <i className="bar" style={{ background: 'linear-gradient(90deg,#F7941D,#FBB04E)' }} />
                      Share of the {totalAssigned} assigned learners
                    </span>
                  </div>
                  <div className="funnel">
                    {moduleFunnel.map((mod, i) => {
                      const pct = totalAssigned ? Math.round(100 * mod.people_finished / totalAssigned) : 0
                      return (
                        <div key={mod.module_position} className="fr">
                          <div className="fl">
                            Module {mod.module_position}
                            <em>
                              {i === 0
                                ? 'Entry point'
                                : `Drop from module ${i}: ${(moduleFunnel[i - 1]?.people_finished ?? 0) - mod.people_finished} learners`}
                            </em>
                          </div>
                          <div className="fv">
                            <b className="num">{mod.people_finished}</b>
                            <u className="num">{pct}% of {totalAssigned}</u>
                          </div>
                          <div className="meter">
                            <i className={health(pct)} style={{ width: `${pct}%` }} />
                          </div>
                        </div>
                      )
                    })}
                  </div>
                </div>

                {/* Cohort scores */}
                <div className="card">
                  <h2>Cohort scores</h2>
                  <div className="sub">Average score band across learners with a recorded score</div>
                  <div className="bkey">
                    <span>
                      {Number(detail.data.score_bands?.scored_count ?? 0)} learners have a recorded
                      score
                    </span>
                  </div>
                  <div className="funnel">
                    {scoreBands.map((band) => (
                      <div key={band.label} className="fr">
                        <div className="fl">
                          {band.label}
                          <em>Score band</em>
                        </div>
                        <div className="fv">
                          <b className="num">{band.count}</b>
                          <u className="num">
                            {band.pct}% of {band.scored}
                          </u>
                        </div>
                        <div className="meter">
                          <i style={{ width: `${band.pct}%`, background: band.color }} />
                        </div>
                      </div>
                    ))}
                    <div className="fr">
                      <div className="fl">
                        Average score
                        <em>Across scored learners</em>
                      </div>
                      <div className="fv">
                        <b className="num">
                          {detail.data.score_bands?.avg_score != null
                            ? Number(detail.data.score_bands.avg_score).toFixed(1)
                            : 'Not available'}
                        </b>
                        <u className="num">
                          {detail.data.score_bands?.avg_attempts != null
                            ? `${Number(detail.data.score_bands.avg_attempts).toFixed(1)} attempts each`
                            : '0 attempts each'}
                        </u>
                      </div>
                    </div>
                  </div>
                </div>

                {/* Certification split */}
                <div className="card">
                  <h2>Certification split</h2>
                  <div className="sub">Latest wave outcome for every assigned learner</div>
                  <div className="bkey">
                    <span>Percent of the {totalAssigned} assigned learners</span>
                  </div>
                  <div className="funnel">
                    {certSplit.map((item) => {
                      const pct = totalAssigned ? Math.round(100 * item.count / totalAssigned) : 0
                      return (
                        <div key={item.level} className="fr">
                          <div className="fl">
                            {item.label}
                            <em>{item.explainer}</em>
                          </div>
                          <div className="fv">
                            <b className="num">{item.count}</b>
                            <u className="num">{pct}% of {totalAssigned}</u>
                          </div>
                          <div className="meter">
                            <i style={{ width: `${pct}%`, background: ladderColors[item.level] || LADDER_COLOR[item.level] }} />
                          </div>
                        </div>
                      )
                    })}
                  </div>
                </div>
              </div>

              {/* Learners table */}
              <div className="card sec">
                <div className="sech">
                  <h2>Learners on this course ({courseRows.length})</h2>
                  <em>Latest assignment wave, lowest completion first</em>
                </div>
                <div className="cdwrap">
                  <table className="ctab">
                    <thead>
                      <tr>
                        <th style={{ width: '21%' }}>Learner</th>
                        <th style={{ width: '12%' }}>Department</th>
                        <th style={{ width: '11%' }}>Hub</th>
                        <th style={{ width: '11%' }}>Ladder</th>
                        <th className="c" style={{ width: '9%' }}>
                          Assigned on
                        </th>
                        <th className="c" style={{ width: '9%' }}>
                          Completed on
                        </th>
                        <th className="c" style={{ width: '11%' }}>
                          Completion
                        </th>
                        <th className="c" style={{ width: '8%' }}>
                          Avg score
                        </th>
                        <th className="c" style={{ width: '8%' }}>
                          Attempts
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {courseRows.length > 0 ? (
                        courseRows.map((row, i) => (
                          <tr key={i}>
                            <td>
                              <div className="cname">
                                <i
                                  style={{
                                    background: ladderColors[row.ladder_level] || LADDER_COLOR[row.ladder_level],
                                  }}
                                />
                                <div>
                                  <b>{row.learner_name}</b>
                                  <u className="num">{row.learner_code}, (role)</u>
                                </div>
                              </div>
                            </td>
                            <td style={{ fontSize: '10.5px', fontWeight: '600' }}>{row.dept}</td>
                            <td style={{ fontSize: '10.5px', fontWeight: '600' }}>{row.hub}</td>
                            <td>
                              <span
                                className="lad"
                                style={{
                                  color: ladderColors[row.ladder_level] || LADDER_COLOR[row.ladder_level],
                                }}
                              >
                                {LADDER_LABEL[row.ladder_level] ?? row.ladder_level}
                              </span>
                            </td>
                            <td className="c num" style={{ fontSize: '10.5px', fontWeight: '600' }}>
                              {fmtDoj(row.assigned_at)}
                            </td>
                            <td className={`c cnum ${row.completed_at ? 'num' : 'na'}`}>
                              {row.completed_at ? fmtDoj(row.completed_at) : 'Not completed'}
                            </td>
                            <td className="c">
                              <div className="cpct">
                                <b className="num">{row.completion_pct}%</b>
                                <div className="meter">
                                  <i className={health(row.completion_pct)} style={{ width: `${row.completion_pct}%` }} />
                                </div>
                              </div>
                            </td>
                            <td className={`c cnum ${row.avg_score !== null ? 'num' : 'na'}`} title={row.avg_score === null ? 'Not available' : ''}>
                              {row.avg_score !== null ? row.avg_score : 'NA'}
                            </td>
                            <td className={`c cnum ${row.attempts !== null ? 'num' : 'na'}`} title={row.attempts === null ? 'Not available' : ''}>
                              {row.attempts !== null ? row.attempts : 'NA'}
                            </td>
                          </tr>
                        ))
                      ) : (
                        <tr>
                          <td colSpan={9} style={{ textAlign: 'center', padding: '26px 15px', fontSize: '11.5px', fontWeight: '600' }}>
                            No learner in the selected city and department is assigned to this course.
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>

              <Definitions
                formulas={[
                  {
                    term: 'Module funnel',
                    meaning:
                      'Learners done with each module, in sequence. Assessments count once attempted with a recorded score — the same basis as the Completed card, so the last row always matches it.',
                  },
                  {
                    term: 'Completed',
                    meaning:
                      'Learners who finished this course in their latest assignment wave. The card shows count and share of assigned (e.g. 24 of 36 = 67%).',
                  },
                  {
                    term: 'Completion %',
                    meaning: 'Modules done ÷ modules assigned for that learner.',
                  },
                  {
                    term: 'Cohort scores',
                    meaning: 'Distribution of assessment scores across learners, bucketed by band.',
                  },
                  {
                    term: 'Certification split',
                    meaning: 'Count of learners at each ladder rung for this course.',
                  },
                  {
                    term: 'Expert Certified',
                    meaning: 'Scored 95 or above on every assessment in this course.',
                  },
                ]}
                notes={[
                  'Every count carries its share, and every share its count.',
                  'Latest wave only per (learner, course) pair; prior attempts in Assignment history.',
                  'Empty state: no learners assigned to this course in the selected city/department.',
                ]}
                sources={[
                  'LMS course and module records, synced daily.',
                  'Assessment engine for scores and attempts.',
                  'HRMS roster for department and hub.',
                ]}
              />
            </>
          )}
        </div>
      </section>
    </AcademyShell>
  )
}
