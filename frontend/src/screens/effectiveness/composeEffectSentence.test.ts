/**
 * composeEffectSentence.test.ts — C2b / C10 case 1. Character pin against lld §5.
 * The locked M3 figures below are TEST-ONLY fixtures (R43); they never live in the
 * composer or any production path.
 */
import { describe, expect, it } from 'vitest'
import type { SentenceSlots } from '../../api/effect'
import { composeEffectSentence } from './composeEffectSentence'

const M3_SLOTS: SentenceSlots = {
  scope_label: 'National scope',
  cohort_type_label: 'Hematoma',
  wave_no: 1,
  cohort_n: 34,
  cohort_before_rate: 4.8,
  cohort_after_rate: 0.6,
  recurrence_k: 2,
  recurrence_n: 34,
  overall_before_rate: 2.1,
  overall_after_rate: 2.0,
  never_trained_n: 823,
  never_trained_before_rate: 1.7,
  never_trained_after_rate: 1.9,
  comparator_n: null,
  comparator_before_rate: null,
  comparator_after_rate: null,
  floor_state: 'ok',
  city_member_n: null,
  window_weeks: 12,
  period_label: '2025-12-08 → 2026-05-25',
}

const ALL_NULL: SentenceSlots = {
  ...M3_SLOTS,
  wave_no: null,
  cohort_n: null,
  cohort_before_rate: null,
  cohort_after_rate: null,
  recurrence_k: null,
  recurrence_n: null,
  overall_before_rate: null,
  overall_after_rate: null,
  never_trained_n: null,
  never_trained_before_rate: null,
  never_trained_after_rate: null,
  floor_state: 'no_wave',
}

describe('composeEffectSentence', () => {
  it('state 1 — pinned character-for-character (SCREENS-BY-JOB:82 / prompt:49)', () => {
    expect(composeEffectSentence(M3_SLOTS)).toBe(
      'National scope. Hematoma wave 1: the trained group improved — 34 FieldSpecialist went from 4.8 to 0.6 per 1000 completed orders over 12 weeks either side of training, 2 of 34 recurred. The overall rate barely moved (2.1 → 2.0) because the 823 never trained rose from 1.7 to 1.9. How much of the cohort\'s fall is the training is interpretable only against the qualified-but-unselected comparator and the event-date attribution shown below.',
    )
  })

  it('never says worked; both halves present', () => {
    const s = composeEffectSentence(M3_SLOTS)
    expect(s).not.toMatch(/\bworked\b/i)
    expect(s).toMatch(/34 FieldSpecialist went from 4\.8 to 0\.6/)
    expect(s).toMatch(/overall rate barely moved/)
  })

  it('null slots render as em dash, never 0, and neither half is dropped', () => {
    const s = composeEffectSentence(ALL_NULL)
    expect(s).toContain('— FieldSpecialist went from — to — per 1000')
    expect(s).toContain('— of — recurred')
    expect(s).toContain('The overall rate barely moved (— → —)')
    expect(s).not.toMatch(/\b0\.0\b/)
    expect(s).not.toMatch(/\bworked\b/i)
  })

  it('state 3 — city n-too-low variant (prompt:62-63)', () => {
    const s = composeEffectSentence({ ...M3_SLOTS, scope_label: 'Bengaluru scope', floor_state: 'n_too_low', city_member_n: 6 })
    expect(s).toBe('Bengaluru scope: the Hematoma cohort has 6 members in this city; the verdict is not computed below the floor.')
  })

  it('n_too_low at national scope keeps the both-half shape with dashes (no city slot)', () => {
    const s = composeEffectSentence({ ...ALL_NULL, floor_state: 'n_too_low', wave_no: 1 })
    expect(s.startsWith('National scope. Hematoma wave 1: the trained group improved —')).toBe(true)
  })
})
