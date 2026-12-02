import { describe, expect, it } from 'vitest'

import {
  RungeID,
  LADDER_RUNGES,
  getLadderRung,
  getAllRunges,
} from '../ladder-levels'

describe('ladder-levels (C2 — single source of truth)', () => {
  it('exports RungeID enum with four locked values', () => {
    expect(RungeID.EXPERT_CERTIFIED).toBe('expert_certified')
    expect(RungeID.COMPLETED).toBe('completed')
    expect(RungeID.INCOMPLETE).toBe('incomplete')
    expect(RungeID.NOT_STARTED).toBe('not_started')
  })

  it('LADDER_RUNGES is Record keyed by rung_id string (NOT positional array)', () => {
    expect(typeof LADDER_RUNGES).toBe('object')
    expect(Object.keys(LADDER_RUNGES)).toEqual([
      'expert_certified',
      'completed',
      'incomplete',
      'not_started',
    ])
  })

  it('LADDER_RUNGES has exactly four entries', () => {
    expect(Object.keys(LADDER_RUNGES).length).toBe(4)
  })

  it('getLadderRung returns correct rung by string id', () => {
    const expertRung = getLadderRung('expert_certified')
    expect(expertRung.rung_id).toBe('expert_certified')
    expect(expertRung.label).toBe('Expert Certified')
    expect(expertRung.colour).toBe('#17A578')
    expect(expertRung.rank).toBe(3)
  })

  it('getLadderRung works for all four rungs', () => {
    const rungs = [
      { id: 'expert_certified', label: 'Expert Certified', color: '#17A578', rank: 3 },
      { id: 'completed', label: 'Completed', color: '#F7941D', rank: 2 },
      { id: 'incomplete', label: 'Incomplete', color: '#F57C00', rank: 1 },
      { id: 'not_started', label: 'Not Started', color: '#98A0A6', rank: 0 },
    ]

    for (const { id, label, color, rank } of rungs) {
      const rung = getLadderRung(id)
      expect(rung.label).toBe(label)
      expect(rung.colour).toBe(color)
      expect(rung.rank).toBe(rank)
    }
  })

  it('getLadderRung throws for unknown rung_id', () => {
    expect(() => getLadderRung('unknown_rung')).toThrow('Unknown rung_id: unknown_rung')
  })

  it('getAllRunges returns all four rungs sorted by rank descending (best first)', () => {
    const allRunges = getAllRunges()
    expect(allRunges.length).toBe(4)
    expect(allRunges.map((r) => r.rank)).toEqual([3, 2, 1, 0])
    expect(allRunges.map((r) => r.rung_id)).toEqual([
      'expert_certified',
      'completed',
      'incomplete',
      'not_started',
    ])
  })

  it('all rungs have correct labels', () => {
    expect(getLadderRung('expert_certified').label).toBe('Expert Certified')
    expect(getLadderRung('completed').label).toBe('Completed')
    expect(getLadderRung('incomplete').label).toBe('Incomplete')
    expect(getLadderRung('not_started').label).toBe('Not Started')
  })

  it('all rungs have TASTE-BRIEF hex colors', () => {
    expect(getLadderRung('expert_certified').colour).toBe('#17A578') // green
    expect(getLadderRung('completed').colour).toBe('#F7941D') // orange
    expect(getLadderRung('incomplete').colour).toBe('#F57C00') // orange-darker
    expect(getLadderRung('not_started').colour).toBe('#98A0A6') // grey
  })

  it('all rungs have explicers describing the 95% bar', () => {
    const expertRung = getLadderRung('expert_certified')
    expect(expertRung.explainer).toContain('95%')

    const completedRung = getLadderRung('completed')
    expect(completedRung.explainer).toContain('95%')
  })

  it('FORBIDDEN: never access rungs by position', () => {
    // This test documents the pattern that MUST NOT happen
    // BAD: const rung = Object.values(LADDER_RUNGES)[0];
    // GOOD: const rung = getLadderRung('expert_certified');

    const allRunges = getAllRunges()
    // Even if we iterate, we're using the rung_id key, not position
    for (const rung of allRunges) {
      expect(typeof rung.rung_id).toBe('string')
      expect(['expert_certified', 'completed', 'incomplete', 'not_started']).toContain(
        rung.rung_id
      )
    }
  })

  it('each rung has all required fields in LadderRung interface', () => {
    for (const rung of Object.values(LADDER_RUNGES)) {
      expect(rung).toHaveProperty('rung_id')
      expect(rung).toHaveProperty('label')
      expect(rung).toHaveProperty('colour')
      expect(rung).toHaveProperty('explainer')
      expect(rung).toHaveProperty('rank')

      // Type checks
      expect(typeof rung.rung_id).toBe('string')
      expect(typeof rung.label).toBe('string')
      expect(typeof rung.colour).toBe('string')
      expect(typeof rung.explainer).toBe('string')
      expect(typeof rung.rank).toBe('number')
    }
  })
})
