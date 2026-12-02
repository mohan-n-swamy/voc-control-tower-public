import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, expect, it, vi } from 'vitest'
const { useApiMock } = vi.hoisted(() => ({ useApiMock: vi.fn() }))
vi.mock('../../api/client', () => ({ useApi: useApiMock, registerApiGetMemo: vi.fn() }))
import { AcademyTrainingStrip } from './AcademyTrainingStrip'
const profile = { employee_code: 'OH42', specialist_id: 42, last_synced_at: '2026-09-08T01:00:00Z', enrollments_completed: [], enrollments_in_progress: [], enrollments_not_started: [] }
beforeEach(() => useApiMock.mockReturnValue({ data: profile, loading: false, error: null, retry: vi.fn() }))
const render = () => renderToStaticMarkup(<AcademyTrainingStrip specialistId={42} employeeCode="OH42" />)
it('keeps no courses, missing mapping, and unavailable service distinct', () => {
  expect(render()).toContain('No training assigned')
  useApiMock.mockReturnValue({ data: null, loading: false, error: 'API 404: /v1/TrainingAcademy/learner/OH42' })
  expect(render()).toContain('Records not linked')
  expect(render()).not.toContain('No training assigned')
  useApiMock.mockReturnValue({ data: null, loading: false, error: 'API 503: /v1/TrainingAcademy/learner/OH42' })
  expect(render()).toContain('Retry now')
  expect(render()).not.toContain('Records not linked')
})
it('does not show another learner or assume missing employee code means no training', () => {
  useApiMock.mockReturnValue({ data: { ...profile, specialist_id: 99 }, loading: false, error: null })
  expect(render()).toContain('Records not linked')
  expect(render()).not.toContain('No training assigned')
  const html = renderToStaticMarkup(<AcademyTrainingStrip specialistId={42} />)
  expect(useApiMock).toHaveBeenLastCalledWith(null)
  expect(html).toContain('no employee code')
})
it('counts completed content and assessments, excludes history, and prioritizes risk', () => {
  const course = { training_id: 'a', training_name: 'Completed course', module_count: 2, ladder_level: 'completed', validity_state: 'Valid', validity_expires_at: '2027-01-01', assigned_at: '2026-08-01', completed_at: '2026-09-01', due_date: null, scores: [{ completed: true, module_type: 'video' }, { completed: true, module_type: 'assessment' }] }
  useApiMock.mockReturnValue({ data: { ...profile, enrollments_completed: [course], enrollments_in_progress: [{ ...course, training_id: 'b', training_name: 'Expired course', validity_state: 'Expired' }], enrollment_history: [{ ...course, training_id: 'old' }] }, loading: false, error: null })
  const html = render()
  expect(html).toContain('100%')
  expect(html).toContain('4 of 4 modules across 2 assigned courses')
  expect(html.indexOf('Expired course')).toBeLessThan(html.indexOf('Completed course'))
  expect(html).toContain('MPLE · online')
  expect(html).toContain('In-person attempts remain in Training record below')
  expect(html).toContain('#TrainingAcademy/learner/OH42')
})

it('renders safely before identity and learner requests have returned', () => {
  useApiMock.mockReturnValue({ data: null, loading: false, error: null })
  const html = renderToStaticMarkup(<AcademyTrainingStrip specialistId={42} identityLoading />)
  expect(html).toContain('data-state="loading"')
  expect(html).toContain('Loading TrainingAcademy training')
  expect(html).not.toContain('Records not linked')
  expect(useApiMock).toHaveBeenLastCalledWith(null)
  const awaitingLearner = render()
  expect(awaitingLearner).toContain('Loading TrainingAcademy training')
  expect(awaitingLearner).not.toContain('No training assigned')
})

it('does not treat missing score rows as completed modules', () => {
  useApiMock.mockReturnValue({ data: { ...profile, enrollments_completed: [{ training_id: 'a', training_name: 'Sparse source', module_count: 2, ladder_level: 'completed', validity_state: 'Config pending', assigned_at: '2026-08-01', scores: [] }] }, loading: false, error: null })
  expect(render()).toContain('0 of 2 modules across 1 assigned courses')
  expect(render()).not.toContain('100%')
})

it('distinguishes an identity read failure from a loaded identity without an employee code', () => {
  useApiMock.mockReturnValue({ data: null, loading: false, error: null })
  const html = renderToStaticMarkup(<AcademyTrainingStrip specialistId={42} identityUnavailable onRetryIdentity={() => {}} />)
  expect(html).toContain('Service unavailable')
  expect(html).toContain('identity could not be loaded')
  expect(html).toContain('Retry now')
  expect(html).not.toContain('Records not linked')
  expect(html).not.toContain('has no employee code')
  expect(renderToStaticMarkup(<AcademyTrainingStrip specialistId={42} />)).toContain('has no employee code')
})
