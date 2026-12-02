import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ReactNode } from 'react'

const { useApiMock } = vi.hoisted(() => ({ useApiMock: vi.fn() }))
vi.mock('../../../api/client', () => ({ useApi: useApiMock, registerApiGetMemo: vi.fn() }))
vi.mock('../../../lib/useSyncFreshness', () => ({ useSyncFreshness: () => ({}) }))
vi.mock('../../../components/CopyExportButtons', () => ({ CopyExportButtons: () => null }))
vi.mock('../LearnerSearchControl', () => ({ LearnerSearchControl: () => null }))
vi.mock('../academyKit', () => ({
  AcademyShell: ({ children }: { children: ReactNode }) => children,
  GKAvatar: () => null, GKLoading: () => null, useLadderColorMap: () => ({}),
}))
import LearnerProfile from '../LearnerProfile'

const profile = {
  employee_code: 'A', specialist_id: 42, name: 'Learner A', designation: 'FieldSpecialist',
  last_synced_at: '2026-09-05T10:00:00Z', completion_pct: 0,
  enrollments_completed: [], enrollments_in_progress: [], enrollments_not_started: [],
  enrollment_history: [],
}

beforeEach(() => {
  useApiMock.mockReset()
  useApiMock.mockReturnValue({ data: profile, loading: false, error: null, retry: vi.fn() })
})

describe('shared training history on TrainingAcademy learner profiles', () => {
  it('renders the existing training block without MPLE assignments and states export scope', () => {
    const html = renderToStaticMarkup(<LearnerProfile employeeCode="A" />)
    expect(html).toContain('No courses assigned yet.')
    expect(html).toContain('class="er-app"')
    expect(html).toContain('Training history')
    expect(html).toContain('Loading training record')
    expect(html).toContain('Copy and CSV include MPLE assignments only.')
  })

  it('states missing identity without requesting an invented FieldSpecialist record', () => {
    useApiMock.mockReturnValue({ data: { ...profile, specialist_id: null }, loading: false, error: null })
    const html = renderToStaticMarkup(<LearnerProfile employeeCode="A" />)
    expect(html).toContain('No linked FieldSpecialist identity; in-person training history is unavailable.')
    expect(html).not.toContain('Loading training record')
  })

  it('does not show the previous learner while the next identity loads', () => {
    const html = renderToStaticMarkup(<LearnerProfile employeeCode="B" />)
    expect(html).not.toContain('Learner A')
    expect(html).not.toContain('Loading training record')
  })
})
