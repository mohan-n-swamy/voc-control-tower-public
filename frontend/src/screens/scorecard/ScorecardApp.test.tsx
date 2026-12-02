import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, expect, it, vi } from 'vitest'
const { effects, shellState, summary, table } = vi.hoisted(() => ({
  effects: [] as Array<() => unknown>,
  shellState: { scope: 'national', shell: { scope: { city: 'BLR' } } },
  summary: vi.fn(), table: vi.fn(),
}))
vi.mock('react', async () => ({ ...await vi.importActual<typeof import('react')>('react'), useEffect: (effect: () => unknown) => effects.push(effect) }))
vi.mock('../../lib/tier', () => ({ useTier: () => ({ email: 'trainer@example.com' }) }))
vi.mock('../../lib/v2shell', async () => ({ ...await vi.importActual<typeof import('../../lib/v2shell')>('../../lib/v2shell'), useV2Shell: () => shellState }))
vi.mock('../../api/scorecard', async () => ({ ...await vi.importActual<typeof import('../../api/scorecard')>('../../api/scorecard'), scorecard: { scope: vi.fn(), summary, table, exportUrl: vi.fn() } }))
import ScorecardApp from './ScorecardApp'

beforeEach(() => {
  effects.length = 0
  vi.clearAllMocks()
  summary.mockResolvedValue({})
  table.mockResolvedValue({})
  shellState.scope = 'national'
})

it('requests national summary and table without waiting for personal metadata', async () => {
  const html = renderToStaticMarkup(<ScorecardApp />)
  effects[1]()
  await Promise.resolve()
  expect(summary).toHaveBeenCalledWith(expect.objectContaining({ scope: 'national', scope_value: null, grain: 'national' }), expect.any(AbortSignal))
  expect(table).toHaveBeenCalledWith(expect.objectContaining({ scope: 'national', grain: 'national' }), expect.any(AbortSignal))
  expect(html).not.toContain('No hubs are assigned')
  expect(html).not.toContain('Scope follows your role')
})

it('uses the selected shell city filter rather than a role-derived default', async () => {
  shellState.scope = 'city'
  renderToStaticMarkup(<ScorecardApp />)
  effects[1]()
  await Promise.resolve()
  expect(summary).toHaveBeenCalledWith(expect.objectContaining({ scope: 'city', scope_value: 'BLR', grain: 'city' }), expect.any(AbortSignal))
})

it('does not invent a hub id when personal metadata is unavailable', () => {
  shellState.scope = 'hubs'
  renderToStaticMarkup(<ScorecardApp />)
  effects[1]()
  expect(summary).not.toHaveBeenCalled()
  expect(table).not.toHaveBeenCalled()
})
