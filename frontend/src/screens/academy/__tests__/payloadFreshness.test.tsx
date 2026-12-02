import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { useApiMock, freshnessMock } = vi.hoisted(() => ({ useApiMock: vi.fn(), freshnessMock: vi.fn() }))
vi.mock('../../../api/client', () => ({ useApi: useApiMock, registerApiGetMemo: vi.fn() }))
vi.mock('../../../lib/useSyncFreshness', () => ({ useSyncFreshness: freshnessMock }))
vi.mock('../academyKit', () => ({ AcademyShell: () => null, GKLoading: () => null, GKAvatar: () => null, useLadderColorMap: () => ({}), Definitions: () => null, Meter: () => null }))
vi.mock('../../../components/CopyExportButtons', () => ({ CopyExportButtons: () => null }))
import LearnerProfile from '../LearnerProfile'
import Departments from '../Departments'
import ComplianceReport from '../ComplianceReport'

const old = '2026-09-04T05:00:00Z'
const fresh = '2026-09-05T05:00:00Z'
const state = (data: unknown) => ({ data, loading: true, error: null, retry: vi.fn() })
beforeEach(() => { useApiMock.mockReset(); freshnessMock.mockReset(); freshnessMock.mockReturnValue({ lastSyncedAt: fresh }) })

describe('rendered payload controls freshness label while refreshing', () => {
  it('learner keeps its own older timestamp even when summary is newer', () => {
    useApiMock.mockImplementation((url: string) => state(url?.includes('/learner/') ? {
      employee_code: 'A', last_synced_at: old, enrollments_completed: [], enrollments_in_progress: [], enrollments_not_started: [],
    } : { last_synced_at: fresh }))
    renderToStaticMarkup(<LearnerProfile employeeCode="A" />)
    expect(freshnessMock).toHaveBeenLastCalledWith(old)
  })
  it('departments uses loaded summary timestamp and advances only with replacement payload', () => {
    useApiMock.mockImplementation((url: string) => state(url?.includes('/summary') ? { last_synced_at: old, by_dept: [] } : null))
    renderToStaticMarkup(<Departments />)
    expect(freshnessMock).toHaveBeenLastCalledWith(old)
    useApiMock.mockImplementation((url: string) => state(url?.includes('/summary') ? { last_synced_at: fresh, by_dept: [] } : null))
    renderToStaticMarkup(<Departments />)
    expect(freshnessMock).toHaveBeenLastCalledWith(fresh)
  })
  it('compliance uses report as_of, not independently observed sync status', () => {
    useApiMock.mockReturnValue(state({ as_of: old }))
    renderToStaticMarkup(<ComplianceReport />)
    expect(freshnessMock).toHaveBeenLastCalledWith(old)
    useApiMock.mockReturnValue(state(null))
    renderToStaticMarkup(<ComplianceReport />)
    expect(freshnessMock).toHaveBeenLastCalledWith(null)
  })
})
