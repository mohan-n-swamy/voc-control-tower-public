/**
 * 2026-09-01 audit guards — wiring that silently kicked users to the tower
 * landing, and a topbar search that discarded its query.
 *
 * 1. Fleet built `#fleet-definitions` (not a registered slug) and
 *    `#rows?metric=…` (not the `#rows/{token}` form) — both parsed as unknown
 *    slugs, so parseHash fell back to the Golden Flow landing. Every def/drill
 *    click on #fleet ejected the user from FieldSpecialist 360.
 * 2. The shell topbar search navigated to #specialist and threw the typed query
 *    away.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const read = (p: string) => readFileSync(resolve(__dirname, p), 'utf8')

describe('217 wiring conformance', () => {
  it('fleet never hand-rolls def/drill hashes that parse as unknown slugs', () => {
    const fleet = read('./screens/fleet/FleetApp.tsx')
    expect(fleet).not.toContain("'#fleet-definitions'")
    expect(fleet).not.toContain('`#rows?')
    expect(fleet).toContain("from '../../lib/definitionsLink'")
  })

  it('topbar search hands its query to the search screen', () => {
    const shell = read('./components/shell/V2Shell.tsx')
    expect(shell).toContain('#specialist?q=')
    const search = read('./screens/E1Search.tsx')
    expect(search).toContain('readHashQuery')
  })

  it('guard can fail', () => {
    expect("const x = `#rows?${p.toString()}`").toContain('`#rows?')
  })
})
