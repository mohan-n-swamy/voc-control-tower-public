// reportingLineHelpers.ts — pure logic for the deep reporting line.
// Design: design/pack-reporting-line/README.md §1-§5, implemented from
// design/pack-reporting-line/reporting-line.js. No React, no DOM.

import { ORG_UP_MAX } from './phonebookHelpers'

/** Drill-down cap. Mirrors ORG_UP_MAX in the other direction.
 *  design/pack-reporting-line/README.md §"The ten-level caps". */
export const ORG_DOWN_MAX = 10

/** People shown in one column before the "Show all" control appears.
 *  The shipped surface wrapped at this count; the design carries the threshold.
 *  README §"Columns of 12 or more" records the known gap: at EXACTLY 12 the cap
 *  does not fire and the column runs ~800px tall. We fire at 10 so a full column
 *  stays inside a screen. risks.md R31. */
export const COLUMN_CAP = 10

export interface Rect {
  left: number
  top: number
  width: number
  height: number
}

export type ColumnKind = 'up' | 'same' | 'down'

/** Elbow route, right edge of `from` to left edge of `to`, turning at `trunkX`.
 *  Pack §4 verbatim: "M rightEdge,centre H midX V targetCentre H leftEdge".
 *  Frame-relative; the caller converts from getBoundingClientRect() first.
 *  Unchanged from the original C14: the deep design calls it once per (source,
 *  target) pair rather than widening it. */
export function elbowPath(from: Rect, to: Rect, trunkX: number): string {
  const y1 = from.top + from.height / 2
  const y2 = to.top + to.height / 2
  const x1 = from.left + from.width
  const x2 = to.left
  return `M ${x1},${y1} H ${trunkX} V ${y2} H ${x2}`
}

/** The vertical the elbow turns on, for ONE adjacent pair: midway between the two
 *  column bodies. Every pair computes its own, so uneven column widths never bend
 *  the routing. README §2. */
export function trunkX(leftBodyRight: number, rightBodyLeft: number): number {
  return (leftBodyRight + rightBodyLeft) / 2
}

/** Vertical alignment across columns of different heights, as `margin-top` per
 *  column. README §2 "Columns of different heights".
 *
 *  `centres[i]` = the frame-relative Y centre of every anchor in column i, in
 *  render order. `anchorIndex` = the SAME LEVEL column. `sourceIndex[i]` = which
 *  anchor in column i the next column hangs off (the viewed person for SAME
 *  LEVEL, the opened pill for a LEVEL DOWN column).
 *
 *  Rule, walked outward from the anchor:
 *    leftward  — the up-pill centres on the MIDPOINT of the column to its right
 *    rightward — the column centres on its SOURCE PILL in the column to its left
 *  then every offset is normalised by the minimum so nothing is pushed above the
 *  frame. Returns one offset per column, all >= 0.
 */
export function alignOffsets(
  centres: readonly (readonly number[])[],
  anchorIndex: number,
  sourceIndex: readonly number[],
): number[] {
  const n = centres.length
  if (n === 0) return []
  const mid = (a: readonly number[]) => (a.length ? (a[0] + a[a.length - 1]) / 2 : 0)
  const t = new Array<number>(n).fill(0)

  for (let i = anchorIndex - 1; i >= 0; i--) {
    t[i] = mid(centres[i + 1]) + t[i + 1] - (centres[i][0] ?? 0)
  }
  for (let i = anchorIndex + 1; i < n; i++) {
    const prev = centres[i - 1]
    const s = Math.min(sourceIndex[i - 1] ?? 0, Math.max(prev.length - 1, 0))
    t[i] = (prev[s] ?? 0) + t[i - 1] - mid(centres[i])
  }

  const m = Math.min(...t)
  return t.map((v) => Math.round(v - m))
}

/** Column header label at depth. README §3.
 *  1st column each way keeps the pack's word; deeper columns carry the ordinal. */
export function columnLabel(kind: ColumnKind, ordinal: number): string {
  if (kind === 'same') return 'SAME LEVEL'
  const base = kind === 'up' ? 'LEVEL UP' : 'LEVEL DOWN'
  return ordinal <= 1 ? base : `${base} ${ordinal}`
}

/** The third header line, which says what the column actually is. README §3.
 *  Returns '' when the label alone is unambiguous (the 1st column each way). */
export function relationLine(
  kind: ColumnKind,
  ordinal: number,
  name: string | null,
): string {
  if (kind === 'same') {
    return name ? `Everyone reporting to ${name}` : 'Top of the reporting line'
  }
  if (ordinal <= 1 || !name) return ''
  return kind === 'up' ? `Manager of ${name}` : `Under ${name}`
}

/** Level header count. Pack §4: "N people" or "None", singular spelled out. */
export function levelCount(n: number): string {
  if (n <= 0) return 'None'
  if (n === 1) return '1 person'
  return `${n} people`
}

/** The panel's own position, shown beside the collapse control. README §3. */
export function depthSummary(up: number, down: number): string {
  const u = up > 0 ? `${up} ${up === 1 ? 'level' : 'levels'} up` : 'no level up'
  const d = down > 0 ? `${down} ${down === 1 ? 'level' : 'levels'} down` : 'no level down'
  return `${u}, ${d}`
}

/** Pack §4 empty-level copy, VERBATIM. No em dashes (TASTE-BRIEF). */
export function emptyCopy(level: ColumnKind, firstName: string): string {
  if (level === 'up') return 'Top of the reporting line, no manager above.'
  if (level === 'same') return 'No peers at this level.'
  return `No one reports to ${firstName} today.`
}

/** Breadcrumb climb guard.
 *
 * routes_org.py selects everyone whose manager_darwinbox_id matches, which
 * INCLUDES a person who manages themselves. The shipped OrgTree hit exactly this:
 * a self-managing row recursed forever and threw RangeError on first render
 * (OrgTree.tsx:143 comment), white-screening the tower.
 *
 * Under D6-R the body recurses again, so this guard now protects BOTH the
 * breadcrumb climb and the drill-down walk. Stop on a repeat person_id, or at the
 * cap. risks.md R19, invariant I9.
 */
export function shouldContinueClimb(
  visited: readonly number[],
  next: number,
  max: number = ORG_UP_MAX,
): boolean {
  if (visited.length >= max) return false
  return !visited.includes(next)
}
