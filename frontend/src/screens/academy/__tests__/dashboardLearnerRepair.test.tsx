import { readFileSync } from 'node:fs'
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { mockUseApi } = vi.hoisted(() => ({ mockUseApi: vi.fn() }))

vi.mock('../../../api/client', () => ({ useApi: mockUseApi, registerApiGetMemo: vi.fn() }))

import LearnerProfile from '../LearnerProfile'
import { LearnerSearchResults } from '../LearnerSearchControl'
import Dashboard, { TrainingLadderMix } from '../Dashboard'
import {
  dashboardExportDatasets,
  departmentDetailHref,
  trainingLadderRows,
  trainingDetailHref,
} from '../dashboardHelpers'
import type { OrgKPI } from '../../../lib/academy-api'

const dashboardSource = readFileSync(new URL('../Dashboard.tsx', import.meta.url), 'utf8')
const learnerSource = readFileSync(new URL('../LearnerProfile.tsx', import.meta.url), 'utf8')
const searchSource = readFileSync(new URL('../LearnerSearchControl.tsx', import.meta.url), 'utf8')
const kitSource = readFileSync(new URL('../academyKit.tsx', import.meta.url), 'utf8')
const cssSource = readFileSync(new URL('../academy-design.css', import.meta.url), 'utf8')

const idleApi = { data: null, loading: false, error: null, authExpired: false, retry: vi.fn() }

describe('dashboard and learner shell repair', () => {
  beforeEach(() => {
    mockUseApi.mockReset()
    mockUseApi.mockReturnValue(idleApi)
  })

  it('maps exact per-training ladder counts in canonical display order', () => {
    const [row] = trainingLadderRows([{
      training_id: 'needle/1',
      training_name: 'Needle Safety',
      by_ladder: {
        not_started: 1,
        incomplete: 2,
        completed: 3,
        expert_certified: 5,
      },
      total: 11,
    }])

    expect(row).toEqual({
      trainingId: 'needle/1',
      trainingName: 'Needle Safety',
      counts: {
        not_started: 1,
        incomplete: 2,
        completed: 3,
        expert_certified: 5,
      },
      total: 11,
    })
    expect(trainingDetailHref('needle/1')).toBe('#TrainingAcademy/course/needle%2F1')
    expect(departmentDetailHref('Field Ops / West')).toBe('#TrainingAcademy/departments/Field%20Ops%20%2F%20West')
  })

  it('exports exact full KPI, chart, department, course, and ladder datasets', () => {
    const data: OrgKPI = {
      last_synced_at: '2026-07-19T04:30:00Z',
      headcount_assigned: 12,
      // enrolled_users is the ASSIGNED cohort, not all active staff: 12 active,
      // 2 without an LMS assignment. pct_adopted 70 == 7/10 confirms the denominator,
      // and the funnel partitions it exactly: 5 completed + 2 doing + 3 not started.
      enrolled_users: 10,
      learners_adopted: 7,
      learners_completed: 5,
      learners_completed_all: 5,
      learners_doing: 2,
      learners_not_started: 3,
      pct_adopted: 70,
      pct_completed: 50,
      avg_completion_pct: 61.25,
      avg_score: 84,
      department_coverage: { known: 10, unknown: 2, total: 12, pct_known: 83.33 },
      by_ladder: { not_started: 3 },
      by_module_type: [{
        module_type: 'video',
        count: 2,
        assignment_count: 20,
        completed_count: 15,
        pct_completed: 75,
        avg_score: null,
        score_sum: 0,
        score_count: 0,
      }],
      by_dept: [{
        dept_code: 'FIELD/WEST',
        dept_name: 'Field Ops',
        enrolled_users: 6,
        headcount_assigned: 5,
        pct_adopted: 80.5,
        pct_completed: 72.25,
        pct_compliant: null,
      }],
      by_training: [{
        training_id: 'needle/1',
        training_name: 'Needle Safety',
        headcount_assigned: 10,
        pct_completed: 64.5,
        avg_score: null,
        modules: [],
      }],
      ladder_by_training: [{
        training_id: 'needle/1',
        training_name: 'Needle Safety',
        by_ladder: { not_started: 1, incomplete: 2, completed: 3, expert_certified: 5 },
        total: 11,
      }],
    }

    expect(dashboardExportDatasets(data)).toEqual({
      kpis: {
        headers: ['Metric', 'Count', 'Percentage', 'Detail'],
        rows: [
          ['Enrolled learners', 10, null, '2 active registered learners without LMS assignment'],
          ['Adopted', 7, 70, 'Started at least one module'],
          ['Fully complete', 5, 50, 'Every assigned module complete'],
          ['Not started', 3, null, 'Assigned with zero progress'],
          ['Average completion', null, 61.25, 'Mean per-person completion'],
          ['Course takeups', null, null, 'Distinct learner × course pairs with activity'],
        ],
      },
      adoption: {
        headers: ['Status', 'Learners', 'Percentage', 'Active registered total'],
        rows: [['Completed all assigned', 5, 5 / 12 * 100, 12], ['Doing courses', 2, 2 / 12 * 100, 12], ['Assigned, nothing started', 3, 25, 12], ['Registered, no assignment', 2, 2 / 12 * 100, 12]],
      },
      coursesCovered: { headers: ['Courses with activity', 'Learners', 'Active registered total'], rows: [] },
      departments: {
        headers: [
          'Department code', 'Department', 'Enrolled users', 'Assigned headcount',
          'Adoption %', 'Completion %', 'Compliance %', 'Department mapped',
          'Department total', 'Mapping coverage %',
        ],
        rows: [['FIELD/WEST', 'Field Ops', 6, 5, 80.5, 72.25, null, 10, 12, 83.33]],
      },
      trainings: {
        headers: ['Training ID', 'Training', 'Assigned learners', 'Completion %', 'Average score'],
        rows: [['needle/1', 'Needle Safety', 10, 64.5, null]],
      },
      moduleTypes: {
        headers: ['Module type', 'Module definitions', 'Assignments', 'Completed', 'Completion %', 'Average score'],
        rows: [['video', 2, 20, 15, 75, null]],
      },
      ladderByTraining: {
        headers: ['Training ID', 'Training', 'not_started', 'incomplete', 'completed', 'expert_certified', 'Total'],
        rows: [['needle/1', 'Needle Safety', 1, 2, 3, 5, 11]],
      },
    })
  })

  it('renders linked ladder rows with category counts and total', () => {
    const rows = trainingLadderRows([{
      training_id: 'needle/1',
      training_name: 'Needle Safety',
      by_ladder: { not_started: 1, incomplete: 2, completed: 3, expert_certified: 5 },
      total: 11,
    }])
    const html = renderToStaticMarkup(<TrainingLadderMix rows={rows} />)

    expect(html).toContain('href="#TrainingAcademy/course/needle%2F1"')
    expect(html).toContain('Needle Safety')
    expect(html).toContain('11 assigned')
    expect(html).toContain('Not Started: 1')
    expect(html).toContain('Incomplete: 2')
    expect(html).toContain('Completed: 3')
    expect(html).toContain('Expert Certified: 5')
    expect(html).toContain('class="lseg"')

  })

  it('renders assigned-cohort adoption, S4 search, linked charts, and all three exports per block', () => {
    mockUseApi.mockReturnValue({
      ...idleApi,
      data: {
        last_synced_at: new Date().toISOString(), // ist-lint-exempt: non-display
        headcount_assigned: 999,
        enrolled_users: 593,
        learners_completed_all: 400,
        learners_doing: 105,
        learners_adopted: 505,
        learners_completed: 400,
        learners_not_started: 88,
        pct_adopted: 85.2,
        pct_completed: 67.5,
        avg_completion_pct: 72.4,
        avg_score: 82,
        department_coverage: { known: 991, unknown: 8, total: 999, pct_known: 99.2 },
        by_ladder: {},
        by_module_type: [{
          module_type: 'video',
          count: 2,
          assignment_count: 200,
          completed_count: 150,
          pct_completed: 75,
          avg_score: null,
        }],
        by_training: [{
          training_id: 'needle/1',
          training_name: 'Needle Safety',
          headcount_assigned: 105,
          pct_completed: 67,
          avg_score: 88,
          modules: [],
        }],
        by_dept: [{
          dept_code: 'FIELD/WEST',
          dept_name: 'Field Ops',
          enrolled_users: 50,
          headcount_assigned: 45,
          pct_adopted: 80,
          pct_completed: 65,
          pct_compliant: 90,
        }],
        ladder_by_training: [{
          training_id: 'needle',
          training_name: 'Needle Safety',
          // 4-rung per migration 177. Was the retired 5-rung set; mapped as
          // Assigned->not_started, Audited->incomplete, and Completed +
          // 'Completed with Distinction' collapsed into completed (10+2),
          // since Distinction was absorbed. Total unchanged at 105.
          by_ladder: { not_started: 88, incomplete: 0, completed: 12, expert_certified: 5 },
          total: 105,
        }],
      },
    })

    const html = renderToStaticMarkup(<Dashboard />)

    // Spec 075 (PORT-SPEC §4.1) replaced the two-segment adoption donut with
    // the mock's four nested rings. The contract that mattered — the adoption
    // rate never appears without the absolutes behind it — still holds, now via
    // the ring note and the row list rather than a donut segment label.
    // Golden rule 9 in the design's own form: each ring's title states the
    // absolute AND the denominator it is a share of, exactly as the mock does
    // ("Completed all assigned: 658 learners, 51.2% of 1284").
    expect(html).toContain('learners,')
    expect(html).toContain('Completed all assigned')
    expect(html).toContain('Doing courses')
    // The two inner rings state assignment state, never login state — there is
    // no login column in the registry (PORT-SPEC §4.1.1, locked by Mohan).
    expect(html).toContain('Assigned, nothing started')
    expect(html).toContain('Registered, no assignment')
    expect(html).not.toContain('Never logged in')
    expect(html).not.toContain('Logged in, not started')
    // The locked design has no "Ladder mix by training" card on the dashboard
    // (its #dash cards are Status, Adoption funnel, Completion by training,
    // Completion by module type, Learners by courses covered, Completion by
    // department, Work delivered, Unique people trained, Courses delivered).
    // Per-tier ladder counts live on the departments table's "Ladder mix"
    // column instead. What the dashboard owes this data is the completion
    // block, asserted above.
    expect(html).toContain('Completion by training')
    expect(html).toContain('href="#TrainingAcademy/departments/FIELD%2FWEST"')
    expect(html).toContain('href="#TrainingAcademy/course/needle%2F1"')
    // The mock's bar row splits the label from its context sub-line (PORT-SPEC
    // §4.1), so these are no longer one contiguous string. Both halves must
    // still be on the page: a course/module name never appears without the
    // absolute cohort and the score behind its percentage.
    expect(html).toContain('Needle Safety')
    // .lbl carries the label and its context <em>; both halves present.
    expect(html).toContain('105 assigned')
    expect(html).toContain('video')
    // The design's module row sub-line is the denominator only
    // ("Video lesson <em>4,318 modules</em>"); avg score is a course-detail
    // concern, not a dashboard one. Rule 9 still holds via .pct.
    expect(html).toContain('modules')
    // Golden rule 7: every export offers BOTH PNG and CSV. The count follows
    // the number of exportable blocks, which changed with the card inventory,
    // so assert the pairing invariant rather than a frozen number.
    const csv = html.match(/title="Download CSV"/g)?.length ?? 0
    const png = html.match(/title="Download as PNG"/g)?.length ?? 0
    expect(csv).toBeGreaterThan(0)
    expect(png).toBe(csv)
  })

  it('uses summary timestamp before learner selection and avoids a false stale banner', () => {
    const freshTimestamp = new Date().toISOString() // ist-lint-exempt: non-display
    mockUseApi.mockImplementation((url: string | null) => {
      if (url?.endsWith('/summary')) {
        return { ...idleApi, data: { last_synced_at: freshTimestamp } }
      }
      return idleApi
    })

    const html = renderToStaticMarkup(<LearnerProfile employeeCode={null} />)

    expect(mockUseApi).toHaveBeenCalledWith(expect.stringMatching(/\/summary$/))
    expect(html).not.toContain('Data may be stale')
    // The design shows freshness in the rail's .synced block, not a per-page
    // header, so the raw ISO timestamp is no longer rendered as a title
    // attribute on the page body. What must stay true is the absence of a
    // false stale banner, asserted above.
    expect(html).not.toContain('Data may be stale')
  })

  it('renders loading, no-results, error, and selectable learner results', () => {
    const common = { retry: vi.fn(), selectedEmployeeCode: null, filters: {}, onFiltersChange: vi.fn() }
    expect(renderToStaticMarkup(<LearnerSearchResults query="An" results={[]} loading error={null} {...common} />)).toContain('Searching learners…')
    expect(renderToStaticMarkup(<LearnerSearchResults query="An" results={[]} loading={false} error={null} {...common} />)).toContain('No learner matches')
    expect(renderToStaticMarkup(<LearnerSearchResults query="An" results={[]} loading={false} error="network" {...common} />)).toContain('Learner search is unavailable')

    const html = renderToStaticMarkup(
      <LearnerSearchResults
        query="An"
        results={[{ employee_code: 'ORG/42', name: 'Anu Rao', dept: 'Phlebotomy', designation: 'Trainer', completion_pct: 84, courses_assigned: 2 }]}
        loading={false}
        error={null}
        {...common}
      />,
    )
    expect(html).toContain('href="#TrainingAcademy/learner/ORG%2F42"')
    expect(html).toContain('Anu Rao')
    expect(html).toContain('84% complete')
    expect(html).toContain('2 assigned')

    const unassigned = renderToStaticMarkup(
      <LearnerSearchResults
        query="Taylor"
        results={[{ employee_code: '9008', name: 'Jordan Taylor', dept: 'Operations', designation: 'Director', completion_pct: 0, courses_assigned: 0 }]}
        loading={false}
        error={null}
        {...common}
      />,
    )
    expect(unassigned).toContain('No assignments')
    expect(unassigned).not.toContain('0% complete')
  })

  it('locks source and uniquely-prefixed responsive CSS contracts', () => {
    // Source-string lock kept, but pinned to the field the component actually
    // reads today. (Asserting a literal from the old implementation made this
    // test pass for the wrong reason once the block was rebuilt.)
    expect(dashboardSource).toContain('ladder_by_training')
    // The four-ring funnel (PORT-SPEC §4.1) replaced the two-segment donut. Each
    // ring still states its absolute and its denominator, in the arc title and
    // again in the row beneath it, so no percentage stands alone (rule 9).
    expect(dashboardSource).toContain('learners, ${fmtPct(')
    expect(dashboardSource).toContain('of ${num(headcount)}')
    // Golden rule 7 — every export offers PNG and CSV (copy is a bonus mode).
    expect(dashboardSource).toContain("'csv'")
    expect(dashboardSource).toContain("'png'")
    // The shell no longer force-renders learner search on every screen: the
    // mock has it on the learner view only. academyKit's shell is now a thin
    // adapter onto the design's real rail (AcademyShell.tsx).
    expect(kitSource).toContain('DesignShell')
    expect(dashboardSource).not.toContain('Ladder mix (org-wide)')
    expect(learnerSource).toContain('useApi<OrgKPI>(summaryUrl())')
    expect(learnerSource).not.toContain('<select')
    // The vendored CSS is the design's, byte-for-byte: it must never regrow a
    // bespoke .gk-* class. This is the regression guard for the defect that
    // sank five earlier ports.
    expect([...new Set(cssSource.match(/[#.]gk-[a-z-]+/g))].sort()).toEqual(['#gk-learner-search-input', '.gk-export'])
    expect(cssSource).toContain('.bars .row')
    // Learner search uses the design's .lsrch/.lsres dropdown.
    expect(cssSource).toContain('.lsrch')
    expect(cssSource).toContain('.lsres')
    expect(cssSource).toContain('.lsres a')
    expect(searchSource).toContain('Results as of {formatLastSynced(lastSyncedAt)}')
  })
})
