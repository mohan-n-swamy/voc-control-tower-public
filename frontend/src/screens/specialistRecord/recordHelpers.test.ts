/**
 * V2-specialist C16 — recordHelpers unit tests. The two R43 templates are pinned
 * character-for-character; null slots render as an em dash, never 0.
 */
import { describe, expect, it } from 'vitest'
import type { SentenceSlots } from '../../api/specialistRecord'
import {
  EM_DASH,
  NOT_ENOUGH_DATA_SENTENCE,
  NOT_TRIED_SENTENCE,
  TIER_RANK,
  composeFirstSentence,
  dash,
  exitEvidenceHash,
  logHandoffHash,
  markerX,
  pct,
  rankOf,
  rate,
} from './recordHelpers'

const fullSlots: SentenceSlots = {
  name: 'Suresh M',
  hub: 'Metro Central',
  tenure_months: 14,
  cohort_label: 'Hematoma',
  wave_no: 1,
  intervention_count: 2,
  pivot_type: 'Refresher',
  pivot_on: '2026-05-11',
  pediatric_share: 0.38,
  pediatric_hub_share: 0.12,
  before_n: 390,
  after_n: 312,
  enough_data: true,
  painful_before: 6.4,
  painful_after: 5.9,
  hematoma_before: 5.1,
  hematoma_after: 0,
  hematoma_wire_state: 'live',
}

describe('composeFirstSentence — supported (R43 pinned)', () => {
  it('fills every slot with the design literals', () => {
    const c = composeFirstSentence({ template_id: 'supported', slots: fullSlots })
    expect(c.headline).toBe('Suresh M, Metro Central hub, 14 months, hematoma wave 1. 2 interventions logged.')
    expect(c.bullets[0]).toBe(
      'Hematoma, after the refresher on 11 May: 5.1 → 0 per 1000 completed orders (before n=390, after n=312).',
    )
    expect(c.bullets[1]).toBe(
      'Painful pricks are unchanged: 6.4 → 5.9 per 1000 (before n=390, after n=312). Not a meaningful change.',
    )
    expect(c.bullets[2]).toBe('Pediatric exposure: 38% of his completed orders, against 12% for his hub.')
  })

  it('null slots render as em dash — never coerced to 0 (MEA-4)', () => {
    const c = composeFirstSentence({
      template_id: 'supported',
      slots: { ...fullSlots, hematoma_before: null, hematoma_after: null, hematoma_wire_state: 'needs_live_wire' },
    })
    expect(c.bullets[0]).toContain(`${EM_DASH} → ${EM_DASH} per 1000 completed orders`)
    expect(c.bullets[0]).not.toContain('0 → 0')
    expect(c.foot).toContain('MEA-4')
  })
})

describe('composeFirstSentence — not_enough_data (pinned)', () => {
  it('is the locked floor sentence', () => {
    const c = composeFirstSentence({ template_id: 'not_enough_data', slots: { ...fullSlots, after_n: 40, enough_data: false } })
    expect(c.text).toBe('Fewer than 100 completed orders since the last intervention; the after-rate is not shown.')
    expect(c.text).toBe(NOT_ENOUGH_DATA_SENTENCE)
    expect(c.bullets).toEqual([])
    expect(c.foot).toBe('The before-rate stands. The after-rate appears when the post-intervention window reaches 100 completed orders.')
  })
})

describe('composeFirstSentence — never intervened', () => {
  // Shipped bug (found in QA 2026-08-31): an FieldSpecialist with no intervention got
  // the under-floor copy, which asserts a "last intervention" and a standing
  // before-rate. Neither exists when pivot_on is null.
  const noPivot = { ...fullSlots, pivot_on: null, pivot_type: null, intervention_count: 0,
                    before_n: null, after_n: null, enough_data: false }

  it('claims no intervention and no before-rate', () => {
    const c = composeFirstSentence({ template_id: 'not_enough_data', slots: noPivot })
    // Assert the FALSEHOODS are absent, not merely that the text equals a
    // constant — a constant comparison would still pass if the constant itself
    // carried the false claim.
    expect(c.text).not.toMatch(/last intervention/i)
    expect(c.text).not.toMatch(/post-intervention/i)
    expect(c.text).not.toMatch(/before-rate stands/i)
    expect(c.foot).not.toMatch(/last intervention/i)
    expect(c.foot).not.toMatch(/before-rate stands/i)
    expect(c.text).toBe(NOT_TRIED_SENTENCE)
    expect(c.bullets).toEqual([])
  })

  it('still reports the true count in the headline', () => {
    const c = composeFirstSentence({ template_id: 'not_enough_data', slots: noPivot })
    expect(c.headline).toContain('0 interventions logged.')
  })

  it('does NOT reword the under-floor case, which does have a pivot', () => {
    const c = composeFirstSentence({ template_id: 'not_enough_data', slots: { ...fullSlots, after_n: 40, enough_data: false } })
    expect(c.text).toBe(NOT_ENOUGH_DATA_SENTENCE)
  })
})

describe('formatters', () => {
  it('dash/rate/pct treat null as absence', () => {
    expect(dash(null)).toBe(EM_DASH)
    expect(dash(0)).toBe('0')
    expect(rate(null)).toBe(EM_DASH)
    expect(rate(5.123)).toBe('5.1')
    expect(rate(0)).toBe('0')
    expect(pct(null)).toBe(EM_DASH)
    expect(pct(0.38)).toBe('38%')
  })
})

describe('G-9 ladder mirror (LOCKED ranks)', () => {
  it('matches decisions-G9-R6-R49-LOCKED.md', () => {
    expect(TIER_RANK).toEqual({
      org_viewer: 0, trainer: 5, voc_agent: 10, stakeholder: 10,
      hmo: 12, logistic_manager: 14, city_head: 16, training_team: 18, rbac_admin: 20,
    })
    expect(rankOf('trainer')).toBe(5)
    expect(rankOf('unknown')).toBe(0)
  })
})

describe('hand-off hashes', () => {
  it('Log intervention goes to V2-LOG pre-ticked (R65)', () => {
    expect(logHandoffHash(592)).toBe('log/new?specialist=592')
  })
  it('Exit evidence goes to #specialist:{id}:exit (master lld R-3, not #exit:{id})', () => {
    expect(exitEvidenceHash(592)).toBe('specialist:592:exit')
  })
})

describe('markerX', () => {
  it('positions inside the window and rejects outside', () => {
    expect(markerX('2026-05-11', '2026-05-01', '2026-05-21')).toBe(50)
    expect(markerX('2026-06-01', '2026-05-01', '2026-05-21')).toBeNull()
  })
})
