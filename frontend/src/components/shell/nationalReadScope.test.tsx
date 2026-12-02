import { readFileSync } from 'node:fs'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, it, vi } from 'vitest'
import { V2ShellCtx, resolveShellScope, type ShellContext } from '../../lib/v2shell'
import { visibleGroups } from '../../lib/v2nav'
import { ScopeSwitch } from './ScopeSwitch'

it('keeps National enabled when legacy shell context has no assigned scope', () => {
  const shell: ShellContext = { identity: null, scope: { options: [], resolution: 'none', default: null, city: null }, landing: { route: '#specialist', scope: null }, no_scope_message: 'No hubs assigned' }
  const html = renderToStaticMarkup(<V2ShellCtx.Provider value={{ shell, scope: null, asOf: null }}><ScopeSwitch /></V2ShellCtx.Provider>)
  expect(html).toContain('Scope: National')
  expect(html).toContain('aria-pressed="true"')
  expect(html).not.toContain('disabled=')
})

it.each(['org_viewer', 'trainer', 'hmo', 'logistic_manager', 'city_head', 'training_team'])('%s sees all ordinary analytics but no admin navigation', tier => {
  const slugs = visibleGroups(tier).flatMap(group => group.items.map(item => item.slug))
  for (const slug of ['#specialist', '#visit', '#log', '#scorecard', '#hotspots', '#effectiveness', '#waves', '#report', '#fleet', '#rows', '#definitions']) expect(slugs).toContain(slug)
  expect(slugs).not.toContain('#governance')
  expect(slugs).not.toContain('#users')
})

it('never replaces children with an unassigned-hub screen and defaults reads nationally', () => {
  const source = readFileSync(new URL('./V2Shell.tsx', import.meta.url), 'utf8')
  expect(source).not.toContain('no_scope_message')
  expect(source).not.toContain("resolution === 'none'")
  expect(source).toContain('resolveShellScope(shellContext)')
  expect(source).toContain('{children}')
})


afterEach(() => vi.unstubAllGlobals())
it.each(['hubs', 'city'])('a stale %s filter cannot block an unassigned user', scope => {
  vi.stubGlobal('location', { hash: `#specialist:42?scope=${scope}` })
  const shell: ShellContext = { identity: null, scope: { options: [], resolution: 'none', default: null, city: null }, landing: { route: '#specialist', scope: null }, no_scope_message: 'No hubs assigned' }
  expect(resolveShellScope(shell)).toBe('national')
  expect(resolveShellScope(null)).toBe('national')
})
it('retains an explicitly selected personal hub filter when assignments exist', () => {
  vi.stubGlobal('location', { hash: '#scorecard?scope=hubs' })
  const shell: ShellContext = { identity: { email: 'hmo@example.com', name: null, role_label: null, specialist_id: 42 }, scope: { options: [{ value: 'hubs', label: 'Your hubs', state: 3220, disabled_reason: null, hub_count: 2 }], resolution: 'national', default: 'national', city: 'BLR' }, landing: { route: '#specialist', scope: 'national' }, no_scope_message: null }
  expect(resolveShellScope(shell)).toBe('hubs')
})
