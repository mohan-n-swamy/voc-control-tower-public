import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
vi.mock('../../../api/client', () => ({ useApi: vi.fn(() => ({ data: null, loading: false, error: null })), registerApiGetMemo: vi.fn() }))
import { DashboardContent, DeliveryTrend } from '../Dashboard'
import { dashboardExportDatasets } from '../dashboardHelpers'
import type { OrgKPI } from '../../../lib/academy-api'

const data: OrgKPI = {
  last_synced_at: '2026-09-05T00:00:00Z', headcount_assigned: 937, enrolled_users: 934,
  learners_adopted: 841, learners_completed: 76, learners_completed_all: 76,
  learners_doing: 765, learners_not_started: 93, pct_adopted: 90.04, pct_completed: 8.14,
  avg_completion_pct: 31, avg_score: null,
  department_coverage: { known: 937, unknown: 0, total: 937, pct_known: 100 },
  by_ladder: {}, by_training: [], by_module_type: [], ladder_by_training: [], by_dept: [],
  course_takeups: 1050, courses_covered: [{ course_count: 0, learners: 96 }, { course_count: 1, learners: 841 }],
  delivery_monthly: [{ period_start: '2026-08-01', unique_people_trained: 11, courses_delivered: 3 }, { period_start: '2026-09-01', unique_people_trained: 22, courses_delivered: 7 }],
  delivery_weekly: [{ period_start: '2026-08-31', unique_people_trained: 9, courses_delivered: 2 }],
}
const props = { city: 'Bangalore', department: 'Field', hub: '', onCity: vi.fn(), onDepartment: vi.fn(), onHub: vi.fn() }
describe('production dashboard truth', () => {
  it('separates enrolled KPI and four exhaustive registry categories', () => {
    const html = renderToStaticMarkup(<DashboardContent data={data} {...props} />)
    expect(html).toContain('<h3>Enrolled learners</h3><div class="v num">934</div>')
    expect(html).toContain('Assigned, nothing started: 93 learners, 10% of 937')
    expect(html).toContain('Registered, no assignment: 3 learners, 0% of 937')
    expect(html).toContain('841 of 934')
    expect(html).toContain('Scoped to Field, Bangalore')
    expect(html).not.toContain('visual only')
    expect(html).not.toContain('time_spent_seconds')
    expect(html).not.toContain('Never logged in')
    const exportData = dashboardExportDatasets(data)
    expect(exportData.adoption.rows.map(row => row[1])).toEqual([76, 765, 93, 3])
    expect(exportData.kpis.rows[0][1]).toBe(934)
    expect(exportData.kpis.rows.at(-1)?.[1]).toBe(1050)
  })
  it('renders supplied delivery and course coverage, including true zeroes', () => {
    const html = renderToStaticMarkup(<DashboardContent data={data} {...props} />)
    expect(html).toContain('1,050 takeups total')
    expect(html).toContain('None yet')
    expect(html).toContain('2026-09-01: 22')
    expect(html).toContain('2026-09-01: 7')
    expect(html).toContain('last 2 months')
    expect(html).toContain('Delivery grain')
    expect(html).toContain('Delivery period')
    expect(html).not.toContain('Not available')
    expect(html).toContain('Earlier waves are not included')
    const zero = renderToStaticMarkup(<DeliveryTrend title="Courses delivered" metric="courses_delivered" grain="weekly" rows={[
      { period_start: '2026-08-24', unique_people_trained: 0, courses_delivered: 0 },
      { period_start: '2026-08-31', unique_people_trained: 1, courses_delivered: 1 },
    ]} />)
    expect(zero).toContain('2026-08-24: 0')
    expect(zero).toContain('Percentage change undefined from zero')
    expect(zero).not.toContain('Infinity')
    expect(zero).not.toContain('NaN')
  })
  it('distinguishes unavailable payload from an empty cohort', () => {
    const html = renderToStaticMarkup(<DashboardContent data={{ ...data, course_takeups: undefined, courses_covered: undefined, delivery_monthly: undefined }} {...props} />)
    expect(html).toContain('Work delivered is not available')
    expect(html).toContain('takeups unavailable')
    expect(html).not.toContain('1,050')
    const empty = renderToStaticMarkup(<DeliveryTrend title="Courses delivered" metric="courses_delivered" grain="monthly" rows={[]} />)
    expect(empty).toContain('No dated completions in the current assignment records for this scope.')
    expect(empty).not.toContain('last 0 months')
    expect(empty).not.toContain('class="tcol"')
  })
})
