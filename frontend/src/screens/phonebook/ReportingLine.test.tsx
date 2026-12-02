// C15 tests. This repo's vitest runs in the NODE environment (no jsdom, no
// @testing-library, see vite.config.ts which declares no `test.environment`),
// so behaviour is tested through the pure seams the component exports
// (buildColumns / rlReduce / loadReportingLine / revealIndex / copyHandle) and
// the markup through react-dom/server.
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import type { ManagerResponse, OrgNode, OrgResponse } from '../../api/phonebook'
import {
  RL_INITIAL,
  ReportingLineView,
  anchorIndexOf,
  buildColumns,
  copyHandle,
  emailOf,
  loadReportingLine,
  peersWithSelf,
  revealIndex,
  rlReduce,
} from './ReportingLine'
import type { Column, ReportSlot, RLState } from './ReportingLine'
import { COLUMN_CAP, ORG_DOWN_MAX, emptyCopy } from './reportingLineHelpers'
import { ORG_UP_MAX } from './phonebookHelpers'

// Built from a char code so this guard does not itself trip the em-dash lint.
const EM_DASH = String.fromCharCode(8212)

// --------------------------------------------------------------------------- //
// Fixtures. Shapes only, no invented directory: every field comes from the
// OrgNode contract in api/phonebook.ts.
// --------------------------------------------------------------------------- //

function person(id: number, name: string, reports = 0, handle: string | null = null): OrgNode {
  return {
    person_id: id,
    full_name: name,
    handle,
    designation: 'Associate',
    report_count: reports,
  }
}

// Handles carry the TRAILING '@' the server actually sends
// (routes_org.py:133 `company_email.split("@",1)[0] + "@"`). The pre-fix
// fixtures used a bare 'priya', a shape the API never produces, which is why
// the suite stayed green while every pill rendered 'priya.sharma@@'.
const SELF = person(1, 'Priya Sharma', 2, 'priya.sharma@')
const MGR = person(9, 'Rahul Menon', 3, 'rahul.menon@')
const PEER = person(2, 'Vandana Rao', 0, 'vandana.rao@')
const R1 = person(11, 'Arun Kumar', 2, 'arun.kumar@')
const R2 = person(12, 'Meera Nair', 0, 'meera.nair@')

interface ViewOverrides {
  self?: OrgNode
  chain?: OrgNode[]
  columns?: Column[]
  state?: Partial<RLState>
}

function columnsFor(over: {
  self?: OrgNode
  peers?: OrgNode[]
  chain?: OrgNode[]
  chainAtTop?: boolean
  upDepth?: number
  open?: number[]
  reportsById?: Record<number, ReportSlot>
}): Column[] {
  const self = over.self ?? SELF
  return buildColumns({
    self,
    peers: over.peers ?? [self, PEER],
    chain: over.chain ?? [MGR],
    chainAtTop: over.chainAtTop ?? true,
    upDepth: over.upDepth ?? 1,
    open: over.open ?? [],
    reportsById: over.reportsById ?? { [self.person_id]: { rows: [R1, R2] } },
  })
}

function markup(over: ViewOverrides = {}): string {
  const self = over.self ?? SELF
  return renderToStaticMarkup(
    <ReportingLineView
      self={self}
      chain={over.chain ?? [MGR]}
      columns={over.columns ?? columnsFor({ self })}
      state={{ ...RL_INITIAL, expandedCols: new Set<string>(), ...over.state }}
      onSetUpDepth={() => {}}
      onOpenReport={() => {}}
      onCollapse={() => {}}
      onShowAll={() => {}}
      onExpandCrumbs={() => {}}
      onCopy={() => {}}
      onRetryColumn={() => {}}
    />,
  )
}

function count(haystack: string, needle: string): number {
  return haystack.split(needle).length - 1
}

// Effects never run under renderToStaticMarkup and this repo has no jsdom, so
// the container's wiring is asserted as a source-level contract, the same way
// PersonProfile.test.tsx does it.
const SOURCE = readFileSync(fileURLToPath(new URL('./ReportingLine.tsx', import.meta.url)), 'utf8')

// --------------------------------------------------------------------------- //

describe('ReportingLine columns', () => {
  it('renders three labelled columns with counts at the shallow default', () => {
    const html = markup()
    expect(html).toContain('LEVEL UP')
    expect(html).toContain('SAME LEVEL')
    expect(html).toContain('LEVEL DOWN')
    // one manager, self + one peer, two reports
    expect(count(html, '<span class="ct">1 person</span>')).toBe(1)
    expect(count(html, '<span class="ct">2 people</span>')).toBe(2)
    expect(html).toContain('Everyone reporting to Rahul Menon')
  })

  it('renders the pack empty copy for each empty level', () => {
    // LEVEL UP empty: no manager on record.
    const orphan = markup({
      chain: [],
      columns: columnsFor({ chain: [], peers: [SELF], reportsById: { 1: { rows: [] } } }),
    })
    expect(orphan).toContain(emptyCopy('up', 'Priya'))
    expect(orphan).toContain('Top of the reporting line, no manager above.')
    // LEVEL DOWN empty: nobody reports to the viewed person.
    expect(orphan).toContain(emptyCopy('down', 'Priya'))
    expect(orphan).toContain('No one reports to Priya today.')
    // SAME LEVEL empty copy is the third string the renderer uses.
    expect(emptyCopy('same', 'Priya')).toBe('No peers at this level.')
  })

  it('outlines the viewed person in SAME LEVEL', () => {
    const html = markup()
    expect(html).toContain('class="pill self"')
    expect(html).toContain('VIEWING')
  })

  it('renders the self pill when /org peers EXCLUDES self', () => {
    const rows = peersWithSelf([PEER], SELF)
    expect(rows.map((r) => r.person_id)).toEqual([1, 2])
    const html = markup({ columns: columnsFor({ peers: [PEER] }) })
    expect(count(html, 'Priya Sharma')).toBeGreaterThan(0)
    expect(html).toContain('class="pill self"')
  })

  it('renders the self pill when /org peers INCLUDES self, without duplicating it', () => {
    const rows = peersWithSelf([PEER, SELF], SELF)
    expect(rows.map((r) => r.person_id)).toEqual([2, 1])
    const cols = columnsFor({ peers: [PEER, SELF] })
    const same = cols.find((c) => c.kind === 'same')
    expect(same?.nodes.filter((n) => n.person_id === SELF.person_id)).toHaveLength(1)
    expect(same?.src).toBe(1)
  })

  it('renders the count as a non-interactive span in a LEVEL UP column', () => {
    // Reports carry no reports of their own, so the ONLY count in the diagram
    // that could have been a control is the manager's.
    const cols = columnsFor({
      reportsById: { 1: { rows: [person(11, 'Arun Kumar', 0, 'arun')] } },
    })
    const html = markup({ columns: cols })
    expect(html).toContain('<span class="p-open static">3 under</span>')
    expect(html).not.toContain('aria-expanded')
  })

  it('caps a column at COLUMN_CAP and offers "Show all"', () => {
    const many = Array.from({ length: 12 }, (_, i) => person(100 + i, `Report ${i}`, 0, `r${i}`))
    const cols = columnsFor({ peers: [SELF], reportsById: { 1: { rows: many } } })
    const down = cols.find((c) => c.kind === 'down')
    expect(down?.nodes).toHaveLength(12)
    const html = markup({ columns: cols })
    expect(html).toContain('Show all 12 people in this column')
    // manager pill + self pill + COLUMN_CAP report pills, nothing past the cap
    expect(count(html, 'role="group"')).toBe(2 + COLUMN_CAP)
    expect(html).not.toContain('Report 10')

    const expanded = markup({
      columns: cols,
      state: { expandedCols: new Set([down?.key ?? '']) },
    })
    expect(count(expanded, 'role="group"')).toBe(2 + 12)
    expect(expanded).not.toContain('Show all 12 people in this column')
  })

  it('keeps the viewed person visible when the SAME LEVEL column is capped', () => {
    // Guard 6 must not eat guard 5. The server orders peers alphabetically
    // (routes_org.py `ORDER BY full_name, e.person_id`), so a manager with more
    // than COLUMN_CAP reports used to drop any peer whose name sorts late,
    // INCLUDING the viewed person, and the wires then anchored on the tenth
    // peer, asserting that person's reports belonged to someone else.
    const zoya = person(1, 'Zoya Khan', 2, 'zoya.khan@')
    const alphabetical = Array.from({ length: 13 }, (_, i) =>
      person(100 + i, `Aarav ${String.fromCharCode(65 + i)}`, 0, `aarav${i}@`),
    )
    const cols = columnsFor({
      self: zoya,
      peers: [...alphabetical, zoya],
      reportsById: { 1: { rows: [R1] } },
    })
    const same = cols.find((c) => c.kind === 'same')
    expect(same?.nodes).toHaveLength(14)
    expect(same?.src).toBe(13)

    const html = markup({ self: zoya, columns: cols })
    expect(html).toContain('class="pill self"')
    expect(html).toContain('VIEWING')
    expect(html).toContain('Zoya Khan')
    // The rendered column is still COLUMN_CAP tall, and the source index it
    // publishes points at the RENDERED position of the viewed person.
    expect(html).toContain(`data-kind="same" data-src="${COLUMN_CAP - 1}"`)
    expect(html).toContain('Show all 14 people in this column')
    // The peer displaced to make room is the last one the cap would have kept.
    expect(html).not.toContain('Aarav J')

    // Expanding restores every peer and the unclamped source index.
    const expanded = markup({
      self: zoya,
      columns: cols,
      state: { expandedCols: new Set([same?.key ?? '']) },
    })
    expect(expanded).toContain('Aarav J')
    expect(expanded).toContain('data-kind="same" data-src="13"')
  })

  it('keeps the opened pill visible when a LEVEL DOWN column is capped', () => {
    // Same defect on the drill-down side: `src` there is the opened pill.
    const many = Array.from({ length: 14 }, (_, i) => person(200 + i, `Report ${i}`, 1, `r${i}@`))
    const opened = many[13]
    const cols = columnsFor({
      peers: [SELF],
      open: [opened.person_id],
      reportsById: { 1: { rows: many }, [opened.person_id]: { rows: [R2] } },
    })
    const html = markup({ columns: cols })
    expect(html).toContain('Report 13')
    expect(html).toContain(`data-kind="down" data-src="${COLUMN_CAP - 1}"`)
    expect(html).toContain('aria-expanded="true"')
  })

  it('renders an inline retry when /org fails', () => {
    const cols = columnsFor({ reportsById: { 1: { error: 'API 502' } } })
    const html = markup({ columns: cols })
    expect(html).toContain('Could not load this level. API 502')
    expect(html).toContain('>Retry</button>')
  })

  it('renders connectors at final offset under reduced motion', () => {
    // Nothing about the dash reveal is inline: the keyframes live inside
    // @media (prefers-reduced-motion: no-preference) in phonebook.css, so with
    // reduced motion the single path simply renders at its final offset.
    const html = markup()
    expect(html).toContain('<svg class="wires" aria-hidden="true">')
    expect(count(html, '<path')).toBe(1)
    expect(html).not.toContain('stroke-dasharray')
    expect(html).not.toContain('stroke-dashoffset')
  })
})

describe('cycle and depth guards', () => {
  it('stops the breadcrumb climb on a self-managing manager', async () => {
    // routes_org.py returns everyone whose manager_darwinbox_id matches, which
    // includes a person who manages themselves. This is the shape that once
    // white-screened the whole control tower.
    const selfManaging = person(9, 'Rahul Menon', 3, 'rahul')
    const getManager = vi.fn(
      async (): Promise<ManagerResponse> => ({ manager: selfManaging }),
    )
    let chain: OrgNode[] = []
    let atTop = true
    await loadReportingLine(1, {
      getOrg: async (): Promise<OrgResponse> => ({
        manager: selfManaging,
        peers: [SELF],
        self: SELF,
        reports: [],
      }),
      getManager,
      isCurrent: () => true,
      onOrg: () => {},
      onChain: (c, t) => {
        chain = c
        atTop = t
      },
      onError: () => {},
    })
    expect(chain.map((c) => c.person_id)).toEqual([9])
    expect(getManager).toHaveBeenCalledTimes(1)
    expect(atTop).toBe(false)
  })

  it('stops the drill-down walk on a self-managing report', () => {
    const loop = person(11, 'Arun Kumar', 1, 'arun')
    const cols = buildColumns({
      self: SELF,
      peers: [SELF],
      chain: [MGR],
      chainAtTop: true,
      upDepth: 1,
      // Every level tries to open the same person again.
      open: [11, 11, 11, 11],
      reportsById: { 1: { rows: [loop] }, 11: { rows: [loop] } },
    })
    const downs = cols.filter((c) => c.kind === 'down')
    expect(downs).toHaveLength(2)
    // A cycle is not a depth cap: the walk simply stops, with no cap tile.
    expect(cols.some((c) => c.cap === 'down-limit')).toBe(false)
    // The repeated person renders a NON-interactive count, so the walk cannot
    // be restarted into itself from the UI either.
    const deepest = downs[1]
    expect(deepest.pathIds).toContain(11)
    const html = markup({ columns: cols })
    expect(html).toContain('class="p-open static"')
  })

  it('renders a cap tile at ORG_UP_MAX and at ORG_DOWN_MAX', () => {
    // ---- upward: a chain longer than the ten-level view ----
    const chain = Array.from({ length: 12 }, (_, i) => person(200 + i, `Boss ${i}`, 1, `b${i}`))
    const up = buildColumns({
      self: SELF,
      peers: [SELF],
      chain,
      chainAtTop: true,
      upDepth: ORG_UP_MAX,
      open: [],
      reportsById: { 1: { rows: [] } },
    })
    expect(up.filter((c) => c.kind === 'up')).toHaveLength(ORG_UP_MAX)
    const upCap = up.find((c) => c.cap === 'up-limit')
    expect(upCap).toBeDefined()
    expect(markup({ chain, columns: up })).toContain('Ten levels up')

    // ---- downward: a chain of eleven single-report levels ----
    const reportsById: Record<number, ReportSlot> = { 1: { rows: [person(301, 'Deep 1', 1)] } }
    for (let i = 1; i <= 11; i += 1) {
      reportsById[300 + i] = { rows: [person(301 + i, `Deep ${i + 1}`, 1)] }
    }
    const open = Array.from({ length: 10 }, (_, i) => 301 + i)
    const down = buildColumns({
      self: SELF,
      peers: [SELF],
      chain: [MGR],
      chainAtTop: true,
      upDepth: 1,
      open,
      reportsById,
    })
    expect(down.filter((c) => c.kind === 'down')).toHaveLength(ORG_DOWN_MAX)
    expect(down.find((c) => c.cap === 'down-limit')).toBeDefined()
    const html = markup({ columns: down })
    expect(html).toContain('Ten levels down')
    expect(html).toContain('to keep going from there.')
  })

  it('renders the top-of-line tile when the climb reached a real top', () => {
    const cols = columnsFor({ chain: [MGR], chainAtTop: true, upDepth: 1 })
    expect(cols.find((c) => c.cap === 'up-top')).toBeDefined()
    expect(markup({ columns: cols })).toContain('Rahul Menon has no manager above.')
  })
})

describe('generation guard', () => {
  it('ignores a stale /org resolution after personId changes', async () => {
    let current = true
    const onOrg = vi.fn()
    const onChain = vi.fn()
    const onError = vi.fn()
    await loadReportingLine(1, {
      getOrg: async () => {
        // The navigation lands while this request is still in flight.
        current = false
        return { manager: MGR, peers: [SELF], self: SELF, reports: [] }
      },
      getManager: async () => ({ manager: null }),
      isCurrent: () => current,
      onOrg,
      onChain,
      onError,
    })
    expect(onOrg).not.toHaveBeenCalled()
    expect(onChain).not.toHaveBeenCalled()
    expect(onError).not.toHaveBeenCalled()
  })

  it('ignores a stale resolution mid climb, not only at the end', async () => {
    let hops = 0
    let current = true
    const onChain = vi.fn()
    const chain = [person(21, 'A One', 1), person(22, 'B Two', 1), person(23, 'C Three', 1)]
    await loadReportingLine(1, {
      getOrg: async () => ({ manager: chain[0], peers: [SELF], self: SELF, reports: [] }),
      getManager: async () => {
        hops += 1
        // Navigation happens on the SECOND hop of the climb.
        if (hops === 2) current = false
        return { manager: chain[hops] ?? null }
      },
      isCurrent: () => current,
      onOrg: () => {},
      onChain,
      onError: () => {},
    })
    expect(hops).toBe(2)
    expect(onChain).not.toHaveBeenCalled()
  })

  it('advances the generation on unmount, not only on personId change', () => {
    // Without a cleanup, isCurrent() keeps returning true for a dead instance
    // and the abandoned climb runs every remaining hop (up to CHAIN_CLIMB_MAX
    // sequential /manager calls) for a panel nobody is looking at. Effects do
    // not run under renderToStaticMarkup, so this is a source-level contract.
    const effect = SOURCE.indexOf('void loadReportingLine(personId, {')
    const cleanup = SOURCE.indexOf('return () => {\n      genRef.current += 1\n    }')
    const deps = SOURCE.indexOf('}, [personId, reloadToken])')
    expect(effect).toBeGreaterThan(-1)
    expect(cleanup).toBeGreaterThan(effect)
    expect(cleanup).toBeLessThan(deps)
  })

  it('surfaces a failed /org through onError', async () => {
    const onError = vi.fn()
    await loadReportingLine(1, {
      getOrg: async () => {
        throw new Error('API 500: /v1/people/1/org')
      },
      getManager: async () => ({ manager: null }),
      isCurrent: () => true,
      onOrg: () => {},
      onChain: () => {},
      onError,
    })
    expect(onError).toHaveBeenCalledWith('API 500: /v1/people/1/org')
  })
})

describe('LEVEL UP paints from /org, not only from the climb', () => {
  it('seeds the chain with org.manager in onOrg', () => {
    // The direct manager rides the /org response. Without this seed the panel
    // claimed "no manager above" for the whole sequential /manager climb, and
    // permanently if a hop hung rather than rejecting.
    expect(SOURCE).toContain('setChain(d.manager ? [d.manager] : [])')
    const onOrg = SOURCE.indexOf('onOrg: (d) => {')
    const seed = SOURCE.indexOf('setChain(d.manager ? [d.manager] : [])')
    const onChain = SOURCE.indexOf('onChain: (c, atTop) => {')
    expect(onOrg).toBeGreaterThan(-1)
    expect(seed).toBeGreaterThan(onOrg)
    expect(seed).toBeLessThan(onChain)
  })

  it('never claims "no manager above" once the seeded manager is known', () => {
    // chainAtTop stays false until the climb finishes, so no premature
    // top-of-line tile appears either.
    const seeded = markup({
      chain: [MGR],
      columns: columnsFor({ chain: [MGR], chainAtTop: false, peers: [SELF] }),
    })
    expect(seeded).not.toContain('Top of the reporting line, no manager above.')
    expect(seeded).not.toContain('Top of the line')
    expect(seeded).toContain('Rahul Menon')
    expect(seeded).toContain('Everyone reporting to Rahul Menon')

    // A genuine orphan (org.manager null) still gets the honest empty column.
    const orphan = markup({
      chain: [],
      columns: columnsFor({ chain: [], peers: [SELF], reportsById: { 1: { rows: [] } } }),
    })
    expect(orphan).toContain('Top of the reporting line, no manager above.')
  })
})

describe('navigation state', () => {
  it('grows a LEVEL UP 2 column when a breadcrumb ancestor is pressed', () => {
    const chain = [person(31, 'Top Boss', 1, 'top'), MGR]
    const next = rlReduce(RL_INITIAL, { type: 'setUpDepth', n: 2, maxDepth: chain.length })
    expect(next.upDepth).toBe(2)
    expect(next.lastGrow).toBe('left')
    const cols = buildColumns({
      self: SELF,
      peers: [SELF],
      chain,
      chainAtTop: true,
      upDepth: next.upDepth,
      open: [],
      reportsById: { 1: { rows: [] } },
    })
    expect(cols.filter((c) => c.kind === 'up')).toHaveLength(2)
    const html = markup({ chain, columns: cols, state: next })
    expect(html).toContain('LEVEL UP 2')
    // The relation line names the person the column sits above, not the anchor.
    expect(html).toContain('Manager of Rahul Menon')
    expect(html).toContain('aria-pressed="true"')
  })

  it('grows a LEVEL DOWN 2 column when an "N under" control is pressed', () => {
    const next = rlReduce(RL_INITIAL, { type: 'openReport', depth: 1, id: R1.person_id })
    expect(next.open).toEqual([R1.person_id])
    expect(next.lastGrow).toBe('right')
    const grandchild = person(21, 'Sita Devi', 0, 'sita')
    const cols = columnsFor({
      peers: [SELF],
      open: next.open,
      reportsById: { 1: { rows: [R1, R2] }, 11: { rows: [grandchild] } },
    })
    expect(cols.filter((c) => c.kind === 'down')).toHaveLength(2)
    const html = markup({ columns: cols, state: next })
    expect(html).toContain('LEVEL DOWN 2')
    expect(html).toContain('Under Arun Kumar')
    expect(html).toContain('aria-expanded="true"')
    expect(html).toContain('2 under, open')
  })

  it('collapses back to the anchor from the collapse control', () => {
    const grown: RLState = { ...RL_INITIAL, upDepth: 3, open: [11], lastGrow: 'right' }
    const next = rlReduce(grown, { type: 'collapse' })
    expect(next.upDepth).toBe(1)
    expect(next.open).toEqual([])
    expect(next.lastGrow).toBeNull()
    expect(markup({ state: grown })).toContain('Collapse to Priya Sharma')
  })

  it('toggles a drill level closed when its own control is pressed again', () => {
    const open = rlReduce(RL_INITIAL, { type: 'openReport', depth: 1, id: 11 })
    const shut = rlReduce(open, { type: 'openReport', depth: 1, id: 11 })
    expect(shut.open).toEqual([])
    expect(shut.lastGrow).toBeNull()
  })

  it('clamps the climb at ORG_UP_MAX however deep the chain runs', () => {
    const next = rlReduce(RL_INITIAL, { type: 'setUpDepth', n: 40, maxDepth: 25 })
    expect(next.upDepth).toBe(ORG_UP_MAX)
  })

  it('scrolls the ANCHOR into view on first paint, not the last column', () => {
    const cols = columnsFor({})
    const anchor = anchorIndexOf(cols)
    expect(anchor).toBeGreaterThan(0)
    expect(revealIndex(null, anchor, cols.length)).toBe(anchor)
    expect(revealIndex('left', anchor, cols.length)).toBe(0)
    expect(revealIndex('right', anchor, cols.length)).toBe(cols.length - 1)
  })
})

describe('pill controls', () => {
  it('copies handle@ops.example.org without navigating', async () => {
    const pushed: string[] = []
    const copy = vi.fn(async () => true)
    const ok = await copyHandle('priya.sharma@', { copy, push: (m) => pushed.push(m) })
    expect(ok).toBe(true)
    expect(copy).toHaveBeenCalledWith('priya.sharma@ops.example.org')
    expect(emailOf('priya.sharma@')).toBe('priya.sharma@ops.example.org')
    expect(pushed).toEqual(['Copied priya.sharma@ops.example.org'])
  })

  it('never doubles the @ that the server already puts on OrgNode.handle', () => {
    // routes_org.py:133 sends 'priya.sharma@'. The pill used to append a second
    // '@', so it read 'priya.sharma@@' and copied an address that bounces.
    expect(emailOf('priya.sharma@')).toBe('priya.sharma@ops.example.org')
    // Tolerant of the bare shape too, so no caller has to know which it holds.
    expect(emailOf('priya.sharma')).toBe('priya.sharma@ops.example.org')
    const html = markup({
      columns: columnsFor({ peers: [SELF, PEER], reportsById: { 1: { rows: [R1, R2] } } }),
    })
    expect(html).not.toContain('@@')
    expect(html).toContain('>priya.sharma@</button>')
    expect(html).toContain('aria-label="Copy the email address priya.sharma@ops.example.org"')
  })

  it('reports a failed copy instead of failing silently', async () => {
    const pushed: string[] = []
    const ok = await copyHandle('priya.sharma@', {
      copy: async () => false,
      push: (m) => pushed.push(m),
    })
    expect(ok).toBe(false)
    expect(pushed).toEqual(['Could not copy'])
  })

  it('never nests an interactive element inside another one', () => {
    const html = markup({
      columns: columnsFor({ reportsById: { 1: { rows: [R1, R2] } }, open: [11] }),
    })
    // The pill is a role="group" holding three siblings, so no <button> may
    // appear between an <a ...> and its </a>.
    for (const chunk of html.split('<a ').slice(1)) {
      const anchor = chunk.slice(0, chunk.indexOf('</a>'))
      expect(anchor).not.toContain('<button')
    }
    expect(html).toContain('role="group"')
    expect(html).toContain('class="p-copy"')
  })

  it('labels every pill control for a screen reader', () => {
    const html = markup()
    expect(html).toContain('aria-label="Open the profile of Priya Sharma"')
    expect(html).toContain('aria-label="Copy the email address priya.sharma@ops.example.org"')
  })
})

describe('copy discipline', () => {
  it('ships no em dash in any rendered string', () => {
    const wide = markup({
      columns: columnsFor({ reportsById: { 1: { error: 'API 502' } } }),
    })
    expect(wide).not.toContain(EM_DASH)
    expect(markup()).not.toContain(EM_DASH)
  })
})
