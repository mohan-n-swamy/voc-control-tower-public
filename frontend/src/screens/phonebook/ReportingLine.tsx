/* eslint-disable react-refresh/only-export-components --
 * This repo's vitest runs in the NODE environment: no jsdom, no
 * @testing-library. The only way to test a component's behaviour here is
 * through pure seams it exports (buildColumns, rlReduce, loadReportingLine,
 * revealIndex, copyHandle) plus react-dom/server for the markup. Splitting
 * those seams into a second file would put the generation guard and the cycle
 * guard in a different file from the effect that depends on them, which is
 * exactly how the old nested tree's cycle bug survived review the first
 * time. Same trade-off CopyValue.tsx and Toast.tsx already take, at file scope because
 * this component has twelve such exports rather than one.
 */
// C15. The deep reporting line. Replaces the caret-expand nested tree.
//
// Design source of truth (LOCKED, vendored):
//   specs/213-phonebook-fidelity/design/pack-reporting-line/README.md  §1-§5
//   specs/213-phonebook-fidelity/design/pack-reporting-line/reporting-line.js
//   specs/213-phonebook-fidelity/design/pack-reporting-line/reporting-line.css
//     (already ported into phonebook.css: rl-head / crumbs / framewrap / frame /
//      fade / sentinel / dg / wires / lvl / node / pill / p-go / p-copy /
//      p-open / pmeta / morebtn / captile / rl-foot)
//
// The chain climbs leftward, drill-downs grow rightward, and the SAME LEVEL
// column stays anchored with the viewed person outlined in orange.
//
// -------------------------------------------------------------------------
// Guards carried over from the caret-expand nested tree this file deletes
// (spec C15 BOUNDARY table names the old file and line for each). Every
// one of these is load-bearing; read the note before touching it.
//
//  1. Generation guard (`genRef`). A stale in-flight /org or /manager response
//     must never paint the previous person's line. The climb is a LOOP of
//     awaits, so the generation is re-checked after EVERY hop, not once at the
//     end (loadReportingLine below).
//  2. Cycle guard (`shouldContinueClimb`). routes_org.py returns everyone whose
//     manager_darwinbox_id matches, which INCLUDES a person who manages
//     themselves. That recursed forever in the old tree and threw RangeError on
//     first render; App.tsx wraps this surface in Suspense with no error
//     boundary, so the throw white-screened the whole control tower. Under the
//     deep design the body recurses again, so the guard is applied to BOTH the
//     breadcrumb climb and the drill-down walk, and a person already on the
//     current path renders a NON-interactive count so the walk cannot be
//     restarted into itself.
//  3. Depth caps. ORG_UP_MAX / ORG_DOWN_MAX bound both directions, and a cap
//     tile terminates each one rather than silently stopping.
//  4. Inline retry. A failed fetch renders a retry control, never a blank
//     section, at the panel level and per drill-down column.
//  5. peersWithSelf. /org may return `peers` WITH or WITHOUT self. Assuming one
//     shape leaves the viewed person absent from their own SAME LEVEL column,
//     which is the one place the design outlines them. risks.md R30.
//  6. Column cap. COLUMN_CAP (C14, 10) plus "Show all N people in this column".
//     Horizontal scroll solves width; a long report list is a HEIGHT problem.
//
// initialsOf comes from phonebookHelpers (whitespace-safe split(/\s+/)), not
// from the weaker copy in the helper module this component deletes.
// -------------------------------------------------------------------------
import { useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react'

import type { ManagerResponse, OrgNode, OrgResponse } from '../../api/phonebook'
import { getManager, getOrg, getReports } from '../../api/phonebook'
import { ORG_UP_MAX, copyText, initialsOf, profileHref } from './phonebookHelpers'
import {
  COLUMN_CAP,
  ORG_DOWN_MAX,
  alignOffsets,
  columnLabel,
  depthSummary,
  elbowPath,
  emptyCopy,
  levelCount,
  relationLine,
  shouldContinueClimb,
  trunkX,
} from './reportingLineHelpers'
import type { Rect } from './reportingLineHelpers'
import { useToast } from './Toast'

// --------------------------------------------------------------------------- //
// Small pure helpers                                                            //
// --------------------------------------------------------------------------- //

/** Bounded budget for the breadcrumb climb, in /manager round trips.
 *
 *  The breadcrumb is a chain to the TOP, and README §5 requires ancestors past
 *  the ten-level limit to render disabled, so the chain has to be allowed to
 *  run past ORG_UP_MAX. It cannot run unbounded: each hop is a sequential
 *  request, and a manager cycle the server did not catch would loop forever.
 *  Two past the column cap is enough for the limit to be visible in the chain
 *  while keeping the worst case at twelve requests. */
export const CHAIN_CLIMB_MAX = ORG_UP_MAX + 2

export function firstNameOf(fullName: string): string {
  return fullName.trim().split(/\s+/).filter(Boolean)[0] ?? fullName
}

/** Company address for a handle. The pill copies this, never the bare handle.
 *
 *  OrgNode.handle arrives from the server ALREADY ending in '@'
 *  (routes_org.py:133 `company_email.split("@",1)[0] + "@"`, routes_read.py:118
 *  `split_part(company_email,'@',1) || '@'`), so the trailing '@' is stripped
 *  before the domain is appended. Without this the pill copied
 *  priya.sharma@@ops.example.org, which bounces. */
export function emailOf(handle: string): string {
  return `${handle.replace(/@+$/, '')}@ops.example.org`
}

/** The peers row always contains the viewed person. Tolerates either server
 *  shape: self keeps its server-given position when present, else it leads the
 *  row. Ported verbatim in behaviour from the deleted helper module's
 *  peersWithSelf. risks.md R30. */
export function peersWithSelf(peers: readonly OrgNode[], self: OrgNode): OrgNode[] {
  return peers.some((p) => p.person_id === self.person_id) ? [...peers] : [self, ...peers]
}

/** Which column to bring into view after a render.
 *
 *  The design prototype calls reveal() unconditionally and falls through to the
 *  LAST column, so on first paint the frame scrolls right and LEVEL UP is
 *  clipped off the left edge (README §"Verification notes" 3). Only chase a
 *  column the user's own action created; otherwise show the anchor, because
 *  that is the person they asked for. risks.md R33. */
export function revealIndex(
  lastGrow: 'left' | 'right' | null,
  anchorIndex: number,
  columnCount: number,
): number {
  if (columnCount <= 0) return 0
  if (lastGrow === 'left') return 0
  if (lastGrow === 'right') return columnCount - 1
  return Math.min(Math.max(anchorIndex, 0), columnCount - 1)
}

function reducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  )
}

// --------------------------------------------------------------------------- //
// State                                                                         //
// --------------------------------------------------------------------------- //

export interface RLState {
  /** Columns shown above the anchor, 1..ORG_UP_MAX. */
  upDepth: number
  /** person_id opened at each drill level; index 0 is the first LEVEL DOWN. */
  open: number[]
  /** Columns where "Show all" was pressed.
   *
   *  Keyed by a STABLE column key, not by column index as the prototype does.
   *  Indices shift under the user the moment a column grows on either side, so
   *  an index key silently expands a different column than the one pressed. */
  expandedCols: Set<string>
  expandedCrumbs: boolean
  /** Which side the user's last action grew, so exactly one column animates in
   *  and the frame chases it. Null on first paint and on collapse. */
  lastGrow: 'left' | 'right' | null
}

export const RL_INITIAL: RLState = {
  upDepth: 1,
  open: [],
  expandedCols: new Set<string>(),
  expandedCrumbs: false,
  lastGrow: null,
}

export type RLAction =
  | { type: 'reset' }
  /** `maxDepth` is the climbed chain length; the reducer also clamps at ORG_UP_MAX. */
  | { type: 'setUpDepth'; n: number; maxDepth: number }
  | { type: 'openReport'; depth: number; id: number }
  | { type: 'collapse' }
  | { type: 'showAll'; key: string }
  | { type: 'expandCrumbs' }

export function rlReduce(state: RLState, action: RLAction): RLState {
  switch (action.type) {
    case 'reset':
      return { ...RL_INITIAL, expandedCols: new Set<string>() }
    case 'setUpDepth': {
      const ceiling = Math.min(action.maxDepth, ORG_UP_MAX)
      const next = Math.max(1, Math.min(action.n, Math.max(ceiling, 1)))
      if (next === state.upDepth) return { ...state, lastGrow: null }
      return { ...state, upDepth: next, lastGrow: next > state.upDepth ? 'left' : null }
    }
    case 'openReport': {
      const i = action.depth - 1
      if (i < 0) return state
      if (state.open[i] === action.id) {
        // Pressing the open control again collapses that level and everything
        // past it. Nothing grew, so nothing animates or is chased.
        return { ...state, open: state.open.slice(0, i), lastGrow: null }
      }
      const open = state.open.slice(0, i)
      open[i] = action.id
      return { ...state, open, lastGrow: 'right' }
    }
    case 'collapse':
      return { ...state, upDepth: 1, open: [], lastGrow: null }
    case 'showAll': {
      const expandedCols = new Set(state.expandedCols)
      expandedCols.add(action.key)
      return { ...state, expandedCols, lastGrow: null }
    }
    case 'expandCrumbs':
      return { ...state, expandedCrumbs: true, lastGrow: null }
    default:
      return state
  }
}

// --------------------------------------------------------------------------- //
// Column model                                                                  //
// --------------------------------------------------------------------------- //

/** Lazily fetched reports for one person. Seeded for the viewed person from
 *  the /org response, so the first LEVEL DOWN column needs no second request. */
export interface ReportSlot {
  rows?: OrgNode[]
  loading?: boolean
  error?: string
}

export type CapKind = 'up-limit' | 'up-top' | 'down-limit'

export interface Column {
  key: string
  kind: 'up' | 'same' | 'down' | 'cap'
  /** 1-based distance from the anchor. 0 for the anchor and for cap tiles. */
  ordinal: number
  nodes: OrgNode[]
  /** Index in `nodes` that the next column hangs off. Drives both the wires and
   *  the vertical alignment (alignOffsets). */
  src: number
  /** Header relation line subject: the person this column is described against. */
  relationName: string | null
  /** LEVEL DOWN only: the person whose reports these are. */
  parent?: OrgNode
  /** LEVEL DOWN only: which node is currently opened into the next column. */
  openId?: number | null
  /** LEVEL DOWN only: person_ids already on the drill path. A node in this set
   *  renders a NON-interactive count so the walk cannot recurse into itself. */
  pathIds?: number[]
  loading?: boolean
  error?: string
  cap?: CapKind
  /** Cap tile subject: the person the escape-hatch link opens. */
  capNode?: OrgNode
}

export interface ColumnInput {
  self: OrgNode
  peers: readonly OrgNode[]
  /** Ancestors root-first; the last entry is the direct manager. */
  chain: readonly OrgNode[]
  /** True when the climb ended because someone had no manager (a real top),
   *  false when it ended on the cycle guard or the request budget. */
  chainAtTop: boolean
  upDepth: number
  open: readonly number[]
  reportsById: Readonly<Record<number, ReportSlot>>
}

/** The whole column list, left to right. Pure: no DOM, no fetching.
 *
 *  README §"The ten-level caps" for the cap tiles, §3 for the header copy the
 *  renderer derives from `kind` + `ordinal`. */
export function buildColumns(input: ColumnInput): Column[] {
  const { self, peers, chain, chainAtTop, upDepth, open, reportsById } = input
  const cols: Column[] = []

  // ----- upward -----------------------------------------------------------
  const shown = Math.min(Math.max(upDepth, 1), Math.min(chain.length, ORG_UP_MAX))
  const ups = chain.slice(chain.length - shown)

  if (ups.length === 0) {
    // Orphan or the genuine top of the org: the level above exists as a
    // statement, not as an empty gap. PRD: orphans render flagged, not hidden.
    cols.push({
      key: 'up:none',
      kind: 'up',
      ordinal: 1,
      nodes: [],
      src: 0,
      relationName: null,
    })
  } else {
    // Cap tile terminates the climb: either the real top, or the ten-level
    // limit with an escape hatch onto the topmost shown ancestor.
    const top = ups[0]
    if (chainAtTop && top.person_id === chain[0]?.person_id) {
      cols.push({
        key: 'cap:up-top',
        kind: 'cap',
        ordinal: 0,
        nodes: [],
        src: 0,
        relationName: null,
        cap: 'up-top',
        capNode: top,
      })
    } else if (ups.length >= ORG_UP_MAX) {
      cols.push({
        key: 'cap:up-limit',
        kind: 'cap',
        ordinal: 0,
        nodes: [],
        src: 0,
        relationName: null,
        cap: 'up-limit',
        capNode: top,
      })
    }
    ups.forEach((node, i) => {
      const below = i < ups.length - 1 ? ups[i + 1] : self
      cols.push({
        key: `up:${node.person_id}`,
        kind: 'up',
        ordinal: ups.length - i,
        nodes: [node],
        src: 0,
        relationName: below.full_name,
      })
    })
  }

  // ----- the anchor -------------------------------------------------------
  const same = peersWithSelf(peers, self)
  const selfIdx = same.findIndex((p) => p.person_id === self.person_id)
  const managerName = chain.length > 0 ? chain[chain.length - 1].full_name : null
  cols.push({
    key: 'same',
    kind: 'same',
    ordinal: 0,
    nodes: same,
    src: Math.max(selfIdx, 0),
    relationName: managerName,
  })

  // ----- downward ---------------------------------------------------------
  // The walk carries every person_id already on the path. A self-managing row
  // (or any manager cycle) therefore terminates the walk instead of recursing.
  const path: number[] = [self.person_id]
  let parent = self
  let depth = 0
  for (;;) {
    const slot = reportsById[parent.person_id]
    if (!slot || slot.loading) {
      cols.push({
        key: `down:${parent.person_id}`,
        kind: 'down',
        ordinal: depth + 1,
        nodes: [],
        src: 0,
        relationName: parent.full_name,
        parent,
        openId: null,
        pathIds: [...path],
        loading: true,
      })
      break
    }
    if (slot.error) {
      cols.push({
        key: `down:${parent.person_id}`,
        kind: 'down',
        ordinal: depth + 1,
        nodes: [],
        src: 0,
        relationName: parent.full_name,
        parent,
        openId: null,
        pathIds: [...path],
        error: slot.error,
      })
      break
    }
    const rows = slot.rows ?? []
    if (rows.length === 0) {
      if (depth === 0) {
        cols.push({
          key: `down:${parent.person_id}`,
          kind: 'down',
          ordinal: 1,
          nodes: [],
          src: 0,
          relationName: parent.full_name,
          parent,
          openId: null,
          pathIds: [...path],
        })
      }
      break
    }
    depth += 1
    const wantId = open[depth - 1]
    const idx = wantId == null ? -1 : rows.findIndex((r) => r.person_id === wantId)
    cols.push({
      key: `down:${parent.person_id}`,
      kind: 'down',
      ordinal: depth,
      nodes: rows,
      src: Math.max(idx, 0),
      relationName: parent.full_name,
      parent,
      openId: idx >= 0 ? rows[idx].person_id : null,
      pathIds: [...path],
    })
    if (idx < 0) break
    const next = rows[idx]
    if (!shouldContinueClimb(path, next.person_id, ORG_DOWN_MAX)) {
      // Depth cap gets a tile with an escape hatch. A cycle gets nothing extra:
      // the pill in the column above already renders a static count, so the
      // user never sees a control that would have produced this column.
      if (path.length >= ORG_DOWN_MAX) {
        cols.push({
          key: 'cap:down-limit',
          kind: 'cap',
          ordinal: 0,
          nodes: [],
          src: 0,
          relationName: null,
          cap: 'down-limit',
          capNode: next,
        })
      }
      break
    }
    path.push(next.person_id)
    parent = next
  }

  return cols
}

/** Index of the anchored SAME LEVEL column. Alignment and the default reveal
 *  both hang off it. */
export function anchorIndexOf(cols: readonly Column[]): number {
  const i = cols.findIndex((c) => c.kind === 'same')
  return i < 0 ? 0 : i
}

// --------------------------------------------------------------------------- //
// Loading. The generation guard lives here so it is testable without a DOM     //
// --------------------------------------------------------------------------- //

export interface LoadDeps {
  getOrg(personId: number): Promise<OrgResponse>
  getManager(personId: number): Promise<ManagerResponse>
  /** False once this load's generation has been superseded. Checked after EVERY
   *  await, including inside the climb loop. */
  isCurrent(): boolean
  onOrg(org: OrgResponse): void
  onChain(chain: OrgNode[], atTop: boolean): void
  onError(message: string): void
}

/** Fetch /org, then climb /manager to the top for the breadcrumb.
 *
 *  Generation guard: a slow climb plus a fast navigation would otherwise paint
 *  the previous person's chain, so `isCurrent()` is re-checked after every hop
 *  rather than once at the end.
 *
 *  Cycle guard: `shouldContinueClimb` stops on a repeated person_id. `visited`
 *  carries the VIEWED person as its zeroth entry, which is what catches a
 *  person who manages themselves, so the length budget is ancestors + 1. */
export async function loadReportingLine(personId: number, d: LoadDeps): Promise<void> {
  let org: OrgResponse
  try {
    org = await d.getOrg(personId)
  } catch (e: unknown) {
    if (!d.isCurrent()) return
    d.onError((e as Error)?.message ?? String(e))
    return
  }
  if (!d.isCurrent()) return
  d.onOrg(org)

  const visited: number[] = [org.self.person_id]
  const ancestors: OrgNode[] = []
  let cursor: OrgNode | null = org.manager
  let atTop = false
  while (cursor) {
    if (!shouldContinueClimb(visited, cursor.person_id, CHAIN_CLIMB_MAX + 1)) break
    visited.push(cursor.person_id)
    ancestors.push(cursor)
    let next: ManagerResponse
    try {
      next = await d.getManager(cursor.person_id)
    } catch {
      // A broken hop truncates the chain rather than blanking the panel: the
      // columns already have everything they need from /org.
      break
    }
    if (!d.isCurrent()) return
    cursor = next.manager
    if (!cursor) atTop = true
  }
  if (!d.isCurrent()) return
  ancestors.reverse()
  d.onChain(ancestors, atTop)
}

// --------------------------------------------------------------------------- //
// Copy                                                                          //
// --------------------------------------------------------------------------- //

export interface CopyFx {
  copy(value: string): Promise<boolean>
  push(message: string): void
}

/** Copies handle@ops.example.org. Never navigates: the copy control is a
 *  SIBLING of the profile anchor, never nested inside it. */
export async function copyHandle(handle: string, fx: CopyFx): Promise<boolean> {
  const address = emailOf(handle)
  const ok = await fx.copy(address)
  fx.push(ok ? `Copied ${address}` : 'Could not copy')
  return ok
}

// --------------------------------------------------------------------------- //
// Geometry. Layout THEN wires, both from measured rectangles                    //
// --------------------------------------------------------------------------- //

const ANCHOR_SELECTOR = '.lvl-b .pill, .lvl-b .captile, .lvl-b .lvl-empty'

/** Align columns, then draw one path for the whole diagram.
 *
 *  Alignment runs FIRST and is the only reason the wires are horizontal at both
 *  ends: alignOffsets puts each column's source anchor on its neighbour's line,
 *  so elbowPath never has to bend to compensate. Never align column tops by
 *  hand instead. */
export function drawDiagram(host: HTMLElement): void {
  const dg = host.querySelector<HTMLElement>('.dg')
  if (!dg) return
  const cols = Array.from(dg.querySelectorAll<HTMLElement>('.lvl'))
  const svg = dg.querySelector<SVGSVGElement>('svg.wires')
  const path = svg?.querySelector<SVGPathElement>('path')
  if (cols.length === 0 || !svg || !path) return

  const bodies = cols.map((c) => c.querySelector<HTMLElement>('.lvl-b'))
  const anchorsOf = (c: HTMLElement) => Array.from(c.querySelectorAll<HTMLElement>(ANCHOR_SELECTOR))
  const srcOf = (i: number) => Number(cols[i].dataset.src ?? '0') || 0

  // 1. measure with every offset cleared
  bodies.forEach((b) => {
    if (b) b.style.marginTop = '0px'
  })
  const box = dg.getBoundingClientRect()
  const centres = cols.map((c) =>
    anchorsOf(c).map((el) => {
      const r = el.getBoundingClientRect()
      return r.top + r.height / 2 - box.top
    }),
  )
  const anchorIndex = Math.max(
    cols.findIndex((c) => c.dataset.kind === 'same'),
    0,
  )
  const sources = cols.map((_, i) => srcOf(i))

  // 2. align
  const offsets = alignOffsets(centres, anchorIndex, sources)
  bodies.forEach((b, i) => {
    if (b) b.style.marginTop = `${offsets[i] ?? 0}px`
  })

  // 3. re-measure, then one elbow per (source, target) pair, concatenated into
  //    ONE path so the 700ms stroke-dasharray reveal is a single animation.
  const box2 = dg.getBoundingClientRect()
  const rel = (el: Element): Rect => {
    const r = el.getBoundingClientRect()
    return { left: r.left - box2.left, top: r.top - box2.top, width: r.width, height: r.height }
  }
  let d = ''
  for (let i = 0; i < cols.length - 1; i += 1) {
    const from = anchorsOf(cols[i])
    const to = anchorsOf(cols[i + 1])
    const leftBody = bodies[i]
    const rightBody = bodies[i + 1]
    if (from.length === 0 || to.length === 0 || !leftBody || !rightBody) continue
    const source = from[Math.min(sources[i], from.length - 1)]
    const lb = leftBody.getBoundingClientRect()
    const rb = rightBody.getBoundingClientRect()
    const x = trunkX(lb.right - box2.left, rb.left - box2.left)
    const s = rel(source)
    for (const t of to) d += `${elbowPath(s, rel(t), x)} `
  }
  path.setAttribute('d', d.trim())
  svg.setAttribute('width', String(Math.round(box2.width)))
  svg.setAttribute('height', String(Math.round(box2.height)))
  svg.setAttribute('viewBox', `0 0 ${Math.round(box2.width)} ${Math.round(box2.height)}`)

  // Stroke length feeds the CSS dash reveal. The keyframes live inside
  // @media (prefers-reduced-motion: no-preference), so under reduced motion the
  // path simply renders at its final offset. Nothing here is set inline.
  const length = typeof path.getTotalLength === 'function' ? path.getTotalLength() : 0
  dg.style.setProperty('--pb-wire-len', String(Math.ceil(length) || 2000))
}

/** Bring one column into the scrolling frame. 21px of breathing room, matching
 *  the design prototype. */
export function revealColumn(host: HTMLElement, index: number): void {
  const frame = host.querySelector<HTMLElement>('.frame')
  const cols = Array.from(host.querySelectorAll<HTMLElement>('.lvl'))
  const target = cols[index]
  if (!frame || !target || typeof frame.scrollTo !== 'function') return
  const b = target.getBoundingClientRect()
  const f = frame.getBoundingClientRect()
  let left = frame.scrollLeft
  if (b.right > f.right) left += b.right - f.right + 21
  if (b.left < f.left) left -= f.left - b.left + 21
  frame.scrollTo({ left, behavior: reducedMotion() ? 'auto' : 'smooth' })
}

// --------------------------------------------------------------------------- //
// View                                                                          //
// --------------------------------------------------------------------------- //

export interface ReportingLineViewProps {
  self: OrgNode
  chain: readonly OrgNode[]
  columns: readonly Column[]
  state: RLState
  onSetUpDepth(levelsUp: number): void
  onOpenReport(depth: number, id: number): void
  onCollapse(): void
  onShowAll(key: string): void
  onExpandCrumbs(): void
  onCopy(handle: string): void
  onRetryColumn(parentId: number): void
}

interface NodeProps {
  node: OrgNode
  isSelf: boolean
  isOpen: boolean
  /** False renders the count as a non-interactive span. */
  expandable: boolean
  onOpen(): void
  onCopy(handle: string): void
}

function PillNode({ node, isSelf, isOpen, expandable, onOpen, onCopy }: NodeProps) {
  // The pill is a role="group", NOT a control. Three siblings, no nesting:
  // a <button> inside an <a> is invalid HTML and breaks keyboard navigation.
  const label = node.designation ? `${node.full_name}, ${node.designation}` : node.full_name
  return (
    <div className="node">
      <div
        role="group"
        aria-label={label}
        className={`pill${isSelf ? ' self' : ''}${isOpen ? ' open' : ''}`}
      >
        <a
          className="p-go"
          href={profileHref(node)}
          aria-label={`Open the profile of ${node.full_name}`}
        >
          <span className="avatar xs">{initialsOf(node.full_name)}</span>
          <b>{node.full_name}</b>
          {isSelf && <span className="vtag">VIEWING</span>}
        </a>
        {node.handle && (
          <button
            type="button"
            className="p-copy"
            aria-label={`Copy the email address ${emailOf(node.handle)}`}
            onClick={() => onCopy(node.handle as string)}
          >
            {/* handle already ends in '@' on the wire, so no suffix here. */}
            {node.handle}
          </button>
        )}
        {node.report_count > 0 &&
          (expandable ? (
            <button
              type="button"
              className="p-open"
              aria-expanded={isOpen}
              aria-label={`${isOpen ? 'Hide' : 'Show'} the ${node.report_count} people who report to ${node.full_name}`}
              onClick={onOpen}
            >
              {node.report_count} under{isOpen ? ', open' : ''}
            </button>
          ) : (
            <span className="p-open static">{node.report_count} under</span>
          ))}
      </div>
      {node.designation && <p className="pmeta">{node.designation}</p>}
    </div>
  )
}

function CapTile({ cap, node }: { cap: CapKind; node: OrgNode | undefined }) {
  if (cap === 'up-top') {
    return (
      <div className="captile">
        <p className="cap-t">Top of the line</p>
        <p className="cap-b">{node ? `${node.full_name} has no manager above.` : 'No manager above.'}</p>
      </div>
    )
  }
  const title = cap === 'up-limit' ? 'Ten levels up' : 'Ten levels down'
  const body =
    cap === 'up-limit'
      ? 'That is as far as this view climbs in one go.'
      : 'That is as far as this view drills in one go.'
  return (
    <div className="captile">
      <p className="cap-t">{title}</p>
      <p className="cap-b">{body}</p>
      {node && (
        <p className="cap-b">
          Open{' '}
          <a className="cap-a" href={profileHref(node)}>
            {node.full_name}
          </a>{' '}
          to keep going from there.
        </p>
      )}
    </div>
  )
}

function headerFor(col: Column, selfName: string) {
  if (col.kind === 'cap') return { label: 'LIMIT', count: levelCount(0), rel: '' }
  const kind = col.kind
  const label = columnLabel(kind, col.ordinal)
  const count = levelCount(col.nodes.length)
  const rel =
    kind === 'same'
      ? relationLine('same', 0, col.relationName)
      : relationLine(kind, col.ordinal, col.relationName ?? selfName)
  return { label, count, rel }
}

function ColumnView({
  col,
  index,
  view,
}: {
  col: Column
  index: number
  view: ReportingLineViewProps
}) {
  const { self, state, onOpenReport, onShowAll, onCopy, onRetryColumn } = view
  const head = headerFor(col, self.full_name)
  const expanded = state.expandedCols.has(col.key)
  const capped = col.nodes.length > COLUMN_CAP && !expanded
  // Guard 6 must not eat guard 5. The source anchor (the viewed person in SAME
  // LEVEL, the opened pill in a LEVEL DOWN column) is what the next column hangs
  // off, so it can never be what the cap truncates away. Appending it preserves
  // order, because an index past the cap sorts after everything kept.
  const shownNodes = capped
    ? col.src < COLUMN_CAP
      ? col.nodes.slice(0, COLUMN_CAP)
      : [...col.nodes.slice(0, COLUMN_CAP - 1), col.nodes[col.src]]
    : col.nodes
  // The wires and alignOffsets read data-src as an index into what was
  // RENDERED, so a truncated column must publish the rendered position.
  const shownSrc = capped && col.src >= COLUMN_CAP ? COLUMN_CAP - 1 : col.src

  let body: JSX.Element
  if (col.kind === 'cap') {
    body = <CapTile cap={col.cap as CapKind} node={col.capNode} />
  } else if (col.loading) {
    body = <p className="lvl-empty">Loading the next level.</p>
  } else if (col.error) {
    body = (
      <>
        <p className="lvl-empty">Could not load this level. {col.error}</p>
        <button
          type="button"
          className="morebtn"
          onClick={() => col.parent && onRetryColumn(col.parent.person_id)}
        >
          Retry
        </button>
      </>
    )
  } else if (col.nodes.length === 0) {
    const who = col.kind === 'down' ? (col.parent ?? self) : self
    body = <p className="lvl-empty">{emptyCopy(col.kind, firstNameOf(who.full_name))}</p>
  } else {
    body = (
      <>
        {shownNodes.map((node) => {
          const isSelf = col.kind === 'same' && node.person_id === self.person_id
          const isOpen = col.kind === 'down' && col.openId === node.person_id
          // Interactive ONLY in a LEVEL DOWN column, and only for a person not
          // already on the drill path.
          //  - LEVEL UP: expanding would contradict the column above it.
          //  - SAME LEVEL: the LEVEL DOWN column already belongs to the viewed
          //    person, and a peer's reports are not a level down of THIS
          //    diagram. The way to explore a peer is their name, which opens
          //    their profile. A control that did nothing would be worse.
          //  - a person already on the path: the cycle guard. Rendering the
          //    control would offer a walk that terminates immediately.
          const onPath = (col.pathIds ?? []).includes(node.person_id)
          const expandable = col.kind === 'down' && !onPath && node.report_count > 0
          // A node in the column of ordinal d becomes the parent of column
          // d+1, and buildColumns reads that choice from open[d-1]. The design
          // prototype passes `depth + 1` here, which writes one slot too deep
          // and makes the whole drill-down inert; do not copy it.
          return (
            <PillNode
              key={node.person_id}
              node={node}
              isSelf={isSelf}
              isOpen={isOpen}
              expandable={expandable}
              onOpen={() => onOpenReport(col.ordinal, node.person_id)}
              onCopy={onCopy}
            />
          )
        })}
        {capped && (
          <button type="button" className="morebtn" onClick={() => onShowAll(col.key)}>
            Show all {col.nodes.length} people in this column
          </button>
        )}
      </>
    )
  }

  const grew =
    state.lastGrow === 'right' && index === view.columns.length - 1
      ? 'enter-right'
      : state.lastGrow === 'left' && index === 0
        ? 'enter-left'
        : ''

  return (
    <div className={`lvl${grew ? ` ${grew}` : ''}`} data-kind={col.kind} data-src={shownSrc}>
      <div className="lvl-h">
        <span className="lv">{head.label}</span>
        <span className="ct">{head.count}</span>
        {head.rel && <span className="rel">{head.rel}</span>}
      </div>
      <div className="lvl-b">{body}</div>
    </div>
  )
}

const CRUMB_COLLAPSE_AT = 6

/** Presentational half. Exported so the markup is testable in this repo's
 *  node-environment vitest (no jsdom) via react-dom/server. */
export function ReportingLineView(props: ReportingLineViewProps): JSX.Element {
  const { self, chain, columns, state, onSetUpDepth, onCollapse, onExpandCrumbs } = props
  const shownUp = Math.min(state.upDepth, chain.length)
  const downCols = columns.filter((c) => c.kind === 'down' && c.nodes.length > 0).length

  // Breadcrumb IS the expand-up control (README §5). There is no separate
  // expand button: the chain is already the list of levels you could climb to.
  const list: (OrgNode | 'MORE')[] = [...chain, self]
  const collapsible = list.length > CRUMB_COLLAPSE_AT && !state.expandedCrumbs
  const items: (OrgNode | 'MORE')[] = collapsible
    ? [list[0], 'MORE', ...list.slice(-3)]
    : list
  const hiddenCount = list.length - 4

  return (
    <>
      <div className="rl-head">
        <div className="rl-title">
          <span className="sec-sub">REPORTING LINE</span>
          <h2>Where {firstNameOf(self.full_name)} sits</h2>
        </div>
        <div className="rl-tools">
          <span className="rl-count">{depthSummary(shownUp, downCols)}</span>
          {(shownUp > 1 || state.open.length > 0) && (
            <button type="button" className="ghost" onClick={onCollapse}>
              Collapse to {self.full_name}
            </button>
          )}
        </div>
      </div>

      <div
        className="crumbs"
        aria-label="Reporting chain. Select a name to climb the view to that level"
      >
        <span className="crumb-lead">Chain to the top</span>
        {items.map((entry, i) => {
          const sep = i > 0 ? <span className="sep" key={`sep${i}`}>/</span> : null
          if (entry === 'MORE') {
            return (
              <span key="more-wrap">
                {sep}
                <button
                  type="button"
                  className="crumb more"
                  aria-label={`Show the ${hiddenCount} names hidden in the middle of the chain`}
                  onClick={onExpandCrumbs}
                >
                  {hiddenCount} more
                </button>
              </span>
            )
          }
          if (entry.person_id === self.person_id) {
            return (
              <span key={`now-${entry.person_id}`}>
                {sep}
                <b className="crumb now">{entry.full_name}</b>
              </span>
            )
          }
          const at = chain.findIndex((c) => c.person_id === entry.person_id)
          const levelsUp = chain.length - at
          const shown = levelsUp <= shownUp
          const capped = levelsUp > ORG_UP_MAX
          const title = capped
            ? `Beyond the 10 level limit, open ${entry.full_name} to continue from there`
            : shown
              ? `Collapse the view up to ${entry.full_name}`
              : `Expand the view up to ${entry.full_name}`
          return (
            <span key={`crumb-${entry.person_id}`}>
              {sep}
              <button
                type="button"
                className={`crumb${shown ? ' shown' : ''}`}
                disabled={capped}
                title={title}
                aria-label={title}
                aria-pressed={shown}
                onClick={() => onSetUpDepth(levelsUp)}
              >
                <i className="dot" />
                {entry.full_name}
              </button>
            </span>
          )
        })}
      </div>

      <div className="framewrap">
        <div
          className="frame"
          tabIndex={0}
          role="region"
          aria-label={`Reporting line diagram for ${self.full_name}`}
        >
          <div className="dg">
            <svg className="wires" aria-hidden="true">
              <path d="" />
            </svg>
            <span className="sentinel" data-edge="left" />
            {columns.map((col, i) => (
              <ColumnView key={col.key} col={col} index={i} view={props} />
            ))}
            <span className="sentinel" data-edge="right" />
          </div>
        </div>
        <div className="fade fade-l" />
        <div className="fade fade-r" />
      </div>

      <p className="rl-foot">
        Names open a profile. The chain above climbs the view. The count on a pill opens the people
        under that person.
      </p>
    </>
  )
}

// --------------------------------------------------------------------------- //
// Container                                                                     //
// --------------------------------------------------------------------------- //

export interface ReportingLineProps {
  /** person_id of the profile being viewed. The anchor of the diagram. */
  personId: number
}

export function ReportingLine({ personId }: ReportingLineProps): JSX.Element {
  const [org, setOrg] = useState<OrgResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [chain, setChain] = useState<OrgNode[]>([])
  const [chainAtTop, setChainAtTop] = useState(false)
  const [reportsById, setReportsById] = useState<Record<number, ReportSlot>>({})
  const [reloadToken, setReloadToken] = useState(0)
  const [state, dispatch] = useReducer(rlReduce, RL_INITIAL)
  const { push } = useToast()

  const hostRef = useRef<HTMLDivElement | null>(null)
  const revealSigRef = useRef<string | null>(null)

  // Generation guard. Bumped on every personId change and every retry, so a
  // stale in-flight resolution can never write into the fresh line.
  const genRef = useRef(0)

  useEffect(() => {
    genRef.current += 1
    const gen = genRef.current
    setOrg(null)
    setLoading(true)
    setError(null)
    setChain([])
    setChainAtTop(false)
    setReportsById({})
    dispatch({ type: 'reset' })
    revealSigRef.current = null

    void loadReportingLine(personId, {
      getOrg,
      getManager,
      isCurrent: () => genRef.current === gen,
      onOrg: (d) => {
        setOrg(d)
        // The direct manager rides /org. Seed the chain with it so LEVEL UP
        // paints on the first frame instead of asserting "no manager above"
        // for the duration of the sequential /manager climb. onChain below
        // emits a superset (ancestors[0] IS d.manager), so this is never
        // contradicted, and a genuine orphan (manager null) still gets the
        // up:none column truthfully.
        setChain(d.manager ? [d.manager] : [])
        // The viewed person's reports ride the /org response, so the first
        // LEVEL DOWN column costs no extra request.
        setReportsById({ [d.self.person_id]: { rows: d.reports } })
        setLoading(false)
      },
      onChain: (c, atTop) => {
        setChain(c)
        setChainAtTop(atTop)
      },
      onError: (message) => {
        setLoading(false)
        setError(message)
      },
    })

    // Unmount is a generation change too. Without this, `isCurrent` keeps
    // returning true for a dead instance and the sequential /manager climb
    // runs every remaining hop against people-api for a panel nobody is
    // looking at. PhoneBookApp keys the error boundary by `sub`, so every
    // navigation unmounts this component mid climb. Cleanup bumps to gen+1 and
    // the next effect run bumps to gen+2 and captures gen+2, so no live
    // generation is ever falsely invalidated.
    return () => {
      genRef.current += 1
    }
  }, [personId, reloadToken])

  const ensureReports = useCallback((id: number, force = false) => {
    const gen = genRef.current
    setReportsById((prev) => {
      if (!force && prev[id] && !prev[id].error) return prev
      return { ...prev, [id]: { loading: true } }
    })
    getReports(id)
      .then((d) => {
        if (genRef.current !== gen) return
        setReportsById((prev) => ({ ...prev, [id]: { rows: d.reports } }))
      })
      .catch((e: unknown) => {
        if (genRef.current !== gen) return
        setReportsById((prev) => ({
          ...prev,
          [id]: { error: (e as Error)?.message ?? String(e) },
        }))
      })
  }, [])

  const columns = useMemo(
    () =>
      org
        ? buildColumns({
            self: org.self,
            peers: org.peers,
            chain,
            chainAtTop,
            upDepth: state.upDepth,
            open: state.open,
            reportsById,
          })
        : [],
    [org, chain, chainAtTop, state.upDepth, state.open, reportsById],
  )

  // Layout THEN wires, on every render plus resize and font load. No scroll
  // listener anywhere: the frame's own overflow does the scrolling and the
  // sentinels below report the edges.
  useLayoutEffect(() => {
    const host = hostRef.current
    if (!host || columns.length === 0) return
    drawDiagram(host)
    const sig = `${state.upDepth}|${state.open.join(',')}|${columns.length}`
    if (revealSigRef.current !== sig) {
      revealSigRef.current = sig
      revealColumn(host, revealIndex(state.lastGrow, anchorIndexOf(columns), columns.length))
    }
  })

  useEffect(() => {
    const host = hostRef.current
    const frame = host?.querySelector<HTMLElement>('.frame')
    if (!host || !frame) return
    let ro: ResizeObserver | null = null
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(() => drawDiagram(host))
      ro.observe(frame)
    }
    if (typeof document !== 'undefined' && document.fonts?.ready) {
      void document.fonts.ready.then(() => {
        if (hostRef.current === host) drawDiagram(host)
      })
    }
    return () => ro?.disconnect()
  }, [columns.length])

  // Edge signal: two sentinels, two IntersectionObservers rooted on the frame.
  // The fade appears exactly when there is something past that edge.
  useEffect(() => {
    const host = hostRef.current
    const frame = host?.querySelector<HTMLElement>('.frame')
    if (!host || !frame || typeof IntersectionObserver === 'undefined') return
    const pairs: [HTMLElement | null, HTMLElement | null][] = [
      [
        host.querySelector<HTMLElement>('.sentinel[data-edge="left"]'),
        host.querySelector<HTMLElement>('.fade-l'),
      ],
      [
        host.querySelector<HTMLElement>('.sentinel[data-edge="right"]'),
        host.querySelector<HTMLElement>('.fade-r'),
      ],
    ]
    const observers = pairs.flatMap(([sentinel, fade]) => {
      if (!sentinel || !fade) return []
      const io = new IntersectionObserver(
        (entries) => entries.forEach((e) => fade.classList.toggle('on', !e.isIntersecting)),
        { root: frame, threshold: 1 },
      )
      io.observe(sentinel)
      return [io]
    })
    return () => observers.forEach((io) => io.disconnect())
  }, [columns.length])

  if (loading) {
    return (
      <div className="rl">
        <p className="rl-foot">Loading the reporting line.</p>
      </div>
    )
  }

  // Inline retry, ported from the deleted tree's panel-level retry. A failed
  // fetch must never render
  // a blank section.
  if (error || !org) {
    return (
      <div className="rl">
        <p className="rl-foot">Could not load the reporting line. {error ?? 'No data returned.'}</p>
        <button
          type="button"
          className="ghost"
          style={{ alignSelf: 'flex-start', margin: '0 var(--pb-s4) var(--pb-s4)' }}
          onClick={() => setReloadToken((t) => t + 1)}
        >
          Retry
        </button>
      </div>
    )
  }

  return (
    <div className="rl" ref={hostRef}>
      <ReportingLineView
        self={org.self}
        chain={chain}
        columns={columns}
        state={state}
        onSetUpDepth={(levelsUp) =>
          dispatch({ type: 'setUpDepth', n: levelsUp, maxDepth: chain.length })
        }
        onOpenReport={(depth, id) => {
          dispatch({ type: 'openReport', depth, id })
          if (!reportsById[id]) ensureReports(id)
        }}
        onCollapse={() => dispatch({ type: 'collapse' })}
        onShowAll={(key) => dispatch({ type: 'showAll', key })}
        onExpandCrumbs={() => dispatch({ type: 'expandCrumbs' })}
        onCopy={(handle) => {
          void copyHandle(handle, { copy: copyText, push })
        }}
        onRetryColumn={(parentId) => ensureReports(parentId, true)}
      />
    </div>
  )
}
