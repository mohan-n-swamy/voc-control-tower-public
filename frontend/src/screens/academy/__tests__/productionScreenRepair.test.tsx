import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ReactNode } from 'react'

const { useApiMock, exports } = vi.hoisted(() => ({ useApiMock: vi.fn(), exports: [] as Array<{ rows: unknown[][] }> }))
vi.mock('../../../api/client', () => ({ useApi: useApiMock, registerApiGetMemo: vi.fn() }))
vi.mock('../../../lib/useSyncFreshness', () => ({ useSyncFreshness: () => ({}) }))
vi.mock('../../../components/CopyExportButtons', () => ({ CopyExportButtons: (props: { rows: unknown[][] }) => { exports.push(props); return null } }))
vi.mock('../academyKit', () => ({
  AcademyShell: ({ children }: { children: ReactNode }) => <>{children}</>,
  Definitions: () => null, GKLoading: () => null, GKAvatar: () => null,
  AcademyLegendProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
  useLadderColorMap: () => ({}),
}))
vi.mock('../LearnerSearchControl', () => ({ LearnerSearchControl: () => null }))
import Course from '../Course'
import LearnerProfile from '../LearnerProfile'
import { parseAcademy } from '../academyRoute'
import { ChipSet } from '../CourseConfig'

const idle = { data: null, loading: false, error: null, retry: vi.fn() }
const course = {
  training_id: 'A', training_name: 'Safety', headcount_assigned: 300,
  headcount_completed: 20, headcount_adopted: 40, headcount_certified: 10,
  module_count: 1, ladder_counts: {}, score_bands: {},
  module_funnel: [{ module_position: 1, module_name: 'Safety module', people_finished: 300 }],
  department_breakdown: [{ department: 'Logistics', headcount_assigned: 300, headcount_adopted: 40, headcount_completed: 20 }],
}

beforeEach(() => { exports.length = 0; useApiMock.mockReset(); useApiMock.mockReturnValue(idle) })

describe('production screen reporting regressions', () => {
  it('reports assigned people without passing course count off as population', () => {
    useApiMock.mockImplementation((url: string) => ({ ...idle, data: url?.includes('/learners') ? { rows: [] } : url?.includes('/trainings/A') ? course : { trainings: [{ training_id: 'A', training_name: 'Safety' }] } }))
    const html = renderToStaticMarkup(<Course initialTrainingId="A" />)
    expect(html).toContain('300 learners assigned, 1 modules in this course.')
    expect(html).not.toContain('of all learners')
    expect(html).not.toContain('300 of 1 learners')
    expect(exports.some((dataset) => dataset.rows.some((row) => row[0] === 'Logistics' && row[1] === '300'))).toBe(true)
    expect(html).toContain('class="h2"')
    expect(html).not.toMatch(/class="hh[0-3]"/)
  })

  it('counts Permanent certificates and gives factual assigned-course text', () => {
    const completed = { training_id: 'A', training_name: 'Safety', ladder_level: 'completed', validity_state: 'Permanent', scores: [], module_count: 0, completion_pct: 100 }
    const profile = { employee_code: 'OH1', name: 'Test Learner', enrollments_completed: [completed], enrollments_in_progress: [], enrollments_not_started: [], enrollment_history: [], last_synced_at: null }
    useApiMock.mockImplementation((url: string) => ({ ...idle, data: url?.includes('/learner/OH1') ? profile : null }))
    const html = renderToStaticMarkup(<LearnerProfile employeeCode="OH1" />)
    expect(html).toContain('Assigned courses')
    expect(html).not.toContain('of 10 in the catalogue')
    expect(html).toMatch(/Valid certificates<[^>]*>[^]*?100% of 1, 0 expert certified/)
  })

  it.each(['/course/%', '/learner/%E0%A4%A', '/departments/%ZZ'])('recovers malformed route %s to dashboard', (route) => {
    expect(parseAcademy(route)).toEqual({ screen: 'dashboard', param: null })
  })
  it('surfaces unknown saved roles without dropping them', () => {
    const html = renderToStaticMarkup(<ChipSet options={['specialist']} selected={['true']} onToggle={() => {}} emptyNote="No roles" label="Mandatory roles" />)
    expect(html).toContain('Configuration correction needed')
    expect(html).toContain('Mandatory for true')
    expect(html).toContain('aria-pressed="true"')
  })
  it('preserves encoded valid identifiers', () => {
    expect(parseAcademy('/course/Safety%2F1')).toEqual({ screen: 'course', param: 'Safety/1' })
  })
})
