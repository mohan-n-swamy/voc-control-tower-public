import { afterEach, expect, it, vi } from 'vitest'
import { writeScopeHash } from './v2shell'

afterEach(() => vi.unstubAllGlobals())

it('switches scope both ways without losing period, search or repeated filters', () => {
  const location = { hash: '#fleet?period=2026-08&q=fixture%20name&filter=a&filter=b&scope=national' }
  vi.stubGlobal('location', location)
  for (const scope of ['city', 'hubs', 'national'] as const) {
    writeScopeHash(scope)
    const [screen, query] = location.hash.split('?')
    const params = new URLSearchParams(query)
    expect(screen).toBe('#fleet')
    expect(params.get('period')).toBe('2026-08')
    expect(params.get('q')).toBe('fixture name')
    expect(params.getAll('filter')).toEqual(['a', 'b'])
    expect(params.getAll('scope')).toEqual([scope])
  }
})

it.each([['', '#visit?scope=city'], ['#effectiveness#induction', '#effectiveness#induction?scope=city']])('handles route %s without a query', (hash, expected) => {
  const location = { hash }
  vi.stubGlobal('location', location)
  writeScopeHash('city')
  expect(location.hash).toBe(expected)
})
