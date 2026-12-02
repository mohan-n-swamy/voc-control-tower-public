import { describe, it, expect } from 'vitest'
import {
  ORG_DOWN_MAX,
  COLUMN_CAP,
  elbowPath,
  trunkX,
  alignOffsets,
  columnLabel,
  relationLine,
  levelCount,
  depthSummary,
  emptyCopy,
  shouldContinueClimb,
  type ColumnKind,
} from './reportingLineHelpers'
import { ORG_UP_MAX } from './phonebookHelpers'

// Built from a char code so this guard does not itself trip the em-dash lint.
const EM_DASH = String.fromCharCode(8212)

describe('caps', () => {
  it('drills as deep as it climbs', () => {
    expect(ORG_DOWN_MAX).toBe(10)
    expect(ORG_DOWN_MAX).toBe(ORG_UP_MAX)
  })
  it('caps a column at 10, not 12', () => {
    expect(COLUMN_CAP).toBe(10)
  })
})

describe('elbowPath', () => {
  it('routes right edge to left edge via the trunk', () => {
    expect(
      elbowPath(
        { left: 0, top: 0, width: 100, height: 20 },
        { left: 200, top: 40, width: 100, height: 20 },
        150,
      ),
    ).toBe('M 100,10 H 150 V 50 H 200')
  })

  it('handles an upward route', () => {
    expect(
      elbowPath(
        { left: 0, top: 100, width: 100, height: 20 },
        { left: 200, top: 0, width: 100, height: 20 },
        150,
      ),
    ).toBe('M 100,110 H 150 V 10 H 200')
  })

  it('handles equal centres', () => {
    expect(
      elbowPath(
        { left: 0, top: 40, width: 100, height: 20 },
        { left: 200, top: 40, width: 100, height: 20 },
        150,
      ),
    ).toBe('M 100,50 H 150 V 50 H 200')
  })

  it('handles zero-size rects without NaN', () => {
    const d = elbowPath(
      { left: 0, top: 0, width: 0, height: 0 },
      { left: 0, top: 0, width: 0, height: 0 },
      0,
    )
    expect(d).toBe('M 0,0 H 0 V 0 H 0')
    expect(d).not.toContain('NaN')
  })
})

describe('trunkX', () => {
  it('sits midway between the two bodies', () => {
    expect(trunkX(100, 200)).toBe(150)
  })
  it('handles touching bodies', () => {
    expect(trunkX(100, 100)).toBe(100)
  })
  it('handles a negative frame-relative coordinate', () => {
    expect(trunkX(-40, 40)).toBe(0)
  })
})

describe('alignOffsets', () => {
  it('returns an empty array for no columns', () => {
    expect(alignOffsets([], 0, [])).toEqual([])
  })

  it('returns one offset per column, none negative', () => {
    const out = alignOffsets([[0], [10, 50, 90], [0, 30]], 1, [0, 2, 0])
    expect(out).toHaveLength(3)
    for (const v of out) {
      expect(v).toBeGreaterThanOrEqual(0)
    }
  })

  it('centres a lone up-pill on the midpoint of the column to its right', () => {
    // anchor spans 10..90, midpoint 50; the up-pill sits at 0 and must move to 50.
    expect(alignOffsets([[0], [10, 50, 90]], 1, [0, 0])).toEqual([50, 0])
  })

  it('centres a down-column on its SOURCE pill, not on the column midpoint', () => {
    // anchor has 3 pills at 10/50/90; source is index 2; the down column of one
    // pill must land opposite y=90, not opposite y=50.
    expect(alignOffsets([[10, 50, 90], [0]], 0, [2, 0])).toEqual([0, 90])
    // the same shape with source index 1 lands opposite y=50, proving the source
    // pill and not the midpoint drives it.
    expect(alignOffsets([[10, 50, 90], [0]], 0, [1, 0])).toEqual([0, 50])
  })

  it('normalises so the minimum offset is 0', () => {
    const out = alignOffsets([[100], [0, 20]], 1, [0, 0])
    expect(Math.min(...out)).toBe(0)
    expect(out).toEqual([0, 90])
  })

  it('survives an empty column without NaN', () => {
    const left = alignOffsets([[], [10, 50]], 1, [0, 0])
    const right = alignOffsets([[10, 50], []], 0, [0, 0])
    for (const v of [...left, ...right]) {
      expect(Number.isFinite(v)).toBe(true)
      expect(v).toBeGreaterThanOrEqual(0)
    }
  })

  it('clamps a source index past the end of its column', () => {
    // sourceIndex 9 on a 3-pill column falls back to the last pill, y=90.
    expect(alignOffsets([[10, 50, 90], [0]], 0, [9, 0])).toEqual([0, 90])
  })

  it('is stable at 7 columns', () => {
    const centres = [
      [0],
      [0],
      [0],
      [0, 40, 80, 120],
      [0, 40, 80],
      [0, 40],
      [0],
    ]
    const out = alignOffsets(centres, 3, [0, 0, 0, 2, 1, 0, 0])
    expect(out).toHaveLength(7)
    expect(Math.min(...out)).toBe(0)
    for (const v of out) {
      expect(Number.isInteger(v)).toBe(true)
      expect(v).toBeGreaterThanOrEqual(0)
    }
  })
})

describe('columnLabel', () => {
  it.each<[ColumnKind, number, string]>([
    ['up', 1, 'LEVEL UP'],
    ['up', 2, 'LEVEL UP 2'],
    ['up', 7, 'LEVEL UP 7'],
    ['down', 1, 'LEVEL DOWN'],
    ['down', 3, 'LEVEL DOWN 3'],
    ['same', 1, 'SAME LEVEL'],
    ['same', 9, 'SAME LEVEL'],
  ])('labels %s at ordinal %i as %s', (kind, ordinal, expected) => {
    expect(columnLabel(kind, ordinal)).toBe(expected)
  })
})

describe('relationLine', () => {
  it('is empty for the first column each way', () => {
    expect(relationLine('up', 1, 'Priya')).toBe('')
    expect(relationLine('down', 1, 'Priya')).toBe('')
  })
  it('reads "Manager of X" for a deeper up column', () => {
    expect(relationLine('up', 2, 'Priya')).toBe('Manager of Priya')
  })
  it('reads "Under X" for a deeper down column', () => {
    expect(relationLine('down', 4, 'Rahul')).toBe('Under Rahul')
  })
  it('reads "Everyone reporting to X" for the anchor', () => {
    expect(relationLine('same', 1, 'Vandana')).toBe('Everyone reporting to Vandana')
  })
  it('reads "Top of the reporting line" for an anchor with no manager', () => {
    expect(relationLine('same', 1, null)).toBe('Top of the reporting line')
  })
  it('falls back to empty when a deeper column has no name', () => {
    expect(relationLine('up', 3, null)).toBe('')
    expect(relationLine('down', 3, null)).toBe('')
  })
})

describe('levelCount', () => {
  it.each<[number, string]>([
    [0, 'None'],
    [1, '1 person'],
    [2, '2 people'],
    [40, '40 people'],
  ])('renders %i as %s', (n, expected) => {
    expect(levelCount(n)).toBe(expected)
  })
  it('treats a negative count as None', () => {
    expect(levelCount(-3)).toBe('None')
  })
})

describe('depthSummary', () => {
  it('reads "3 levels up, 2 levels down"', () => {
    expect(depthSummary(3, 2)).toBe('3 levels up, 2 levels down')
  })
  it('singularises one level', () => {
    expect(depthSummary(1, 1)).toBe('1 level up, 1 level down')
  })
  it('reads "no level up" at the top', () => {
    expect(depthSummary(0, 2)).toBe('no level up, 2 levels down')
  })
  it('reads "no level down" at the bottom', () => {
    expect(depthSummary(2, 0)).toBe('2 levels up, no level down')
  })
})

describe('emptyCopy', () => {
  it('returns the pack strings verbatim', () => {
    expect(emptyCopy('up', 'Priya')).toBe('Top of the reporting line, no manager above.')
    expect(emptyCopy('same', 'Priya')).toBe('No peers at this level.')
    expect(emptyCopy('down', 'Priya')).toBe('No one reports to Priya today.')
  })
  it('has no em dash in any string', () => {
    for (const l of ['up', 'same', 'down'] as const) {
      expect(emptyCopy(l, 'Priya')).not.toContain(EM_DASH)
    }
  })
})

describe('shouldContinueClimb', () => {
  it('continues on an unseen id', () => {
    expect(shouldContinueClimb([1, 2], 3)).toBe(true)
  })
  it('stops on a repeat id', () => {
    expect(shouldContinueClimb([1, 2], 2)).toBe(false)
  })
  it('stops on a self-managing root', () => {
    expect(shouldContinueClimb([7], 7)).toBe(false)
  })
  it('stops at ORG_UP_MAX', () => {
    const visited = Array.from({ length: ORG_UP_MAX }, (_, i) => i)
    expect(shouldContinueClimb(visited, 999)).toBe(false)
  })
  it('stops at ORG_DOWN_MAX when that cap is passed', () => {
    const visited = Array.from({ length: ORG_DOWN_MAX }, (_, i) => i)
    expect(shouldContinueClimb(visited, 999, ORG_DOWN_MAX)).toBe(false)
  })
  it('continues one step below the cap', () => {
    const visited = Array.from({ length: ORG_UP_MAX - 1 }, (_, i) => i)
    expect(shouldContinueClimb(visited, 999)).toBe(true)
  })
})
