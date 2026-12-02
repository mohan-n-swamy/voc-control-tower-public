import { describe, expect, it } from 'vitest'
import {
  R49_CAPTION,
  buildExitFooter,
  composeTriedSentence,
  describeOutcome,
  exitHashFor,
  fmtPct,
  isDvRescheduleFloorMet,
  isDvVppFloorMet,
  isLockedError,
  parseExitHash,
  per1000ToPct,
  validateOutcomeDraft,
} from './exitHelpers'

const slots = {
  name: 'Suresh M.',
  hub: null,
  tenure_months: null,
  intervention_count: 2,
  completed_orders_since: 312,
  weeks_since: 15,
  last_intervention_on: '2026-07-03',
  decision_supported_from: null,
}

describe('composeTriedSentence — three locked templates (prompt :55-57)', () => {
  it('not_tried', () => {
    expect(composeTriedSentence('not_tried', slots)).toBe(
      "Nothing has been tried. No intervention is logged for Suresh M. 'Not recoverable' is not supported by this record.",
    )
  })
  it('supported', () => {
    expect(composeTriedSentence('supported', slots)).toBe(
      'Record supports a decision: 2 interventions, 312 completed orders since the last, 15 weeks.',
    )
  })
  it('too_early with a date slot', () => {
    const s = composeTriedSentence('too_early', { ...slots, completed_orders_since: 40, decision_supported_from: '2026-08-28' })
    expect(s.startsWith('Too early: one intervention on ')).toBe(true)
    expect(s).toContain(', 40 completed orders since; the record supports a decision from ')
  })
  it('null slots render as em dash, never undefined / null / 0', () => {
    const s = composeTriedSentence('supported', { ...slots, intervention_count: null, completed_orders_since: null, weeks_since: null })
    expect(s).toBe('Record supports a decision: — interventions, — completed orders since the last, — weeks.')
    expect(s).not.toMatch(/undefined|null/)
  })
})

describe('floors (R46) live on the server; the client only checks presence', () => {
  it('DV VPP floor 20', () => {
    expect(isDvVppFloorMet(19)).toBe(false)
    expect(isDvVppFloorMet(20)).toBe(true)
    expect(isDvVppFloorMet(null)).toBe(false)
  })
  it('DV reschedule review floor 5', () => {
    expect(isDvRescheduleFloorMet(4)).toBe(false)
    expect(isDvRescheduleFloorMet(5)).toBe(true)
  })
  it('null rate never becomes 0', () => {
    expect(fmtPct(null)).toBe('—')
    expect(per1000ToPct(null)).toBeNull()
    expect(per1000ToPct(412)).toBe(41.2)
    expect(fmtPct(150)).toBe('15.0%')
  })
})

describe('hash — #specialist:{id}:exit only (SCREEN-LIST:230)', () => {
  it('parses the locked form', () => {
    expect(parseExitHash('#specialist:101:exit')).toBe(101)
    expect(parseExitHash('specialist:101:exit?scope=city')).toBe(101)
  })
  it('rejects #exit:{id} and the plain record', () => {
    expect(parseExitHash('#exit:101')).toBeNull()
    expect(parseExitHash('#specialist:101')).toBeNull()
    expect(parseExitHash('#specialist-profile:101')).toBeNull()
  })
  it('emits the locked form', () => {
    expect(exitHashFor(101)).toBe('#specialist:101:exit')
  })
})

describe('outcome sheet validation mirrors the server (C8)', () => {
  it('blank reason rejected', () => {
    expect(validateOutcomeDraft({ outcome: 'review_closed', review_date: '', reassign_segments: [], reason: '   ' })).not.toBeNull()
  })
  it('retained needs a date', () => {
    expect(validateOutcomeDraft({ outcome: 'retained', review_date: '', reassign_segments: [], reason: 'x' })).not.toBeNull()
    expect(validateOutcomeDraft({ outcome: 'retained', review_date: '2026-09-01', reassign_segments: [], reason: 'x' })).toBeNull()
  })
  it('reassigned needs at least one draw', () => {
    expect(validateOutcomeDraft({ outcome: 'reassigned', review_date: '', reassign_segments: [], reason: 'x' })).not.toBeNull()
    expect(validateOutcomeDraft({ outcome: 'reassigned', review_date: '', reassign_segments: ['pediatric'], reason: 'x' })).toBeNull()
  })
  it('history line uses the sheet labels', () => {
    expect(describeOutcome({ outcome: 'reassigned', review_date: null, reassign_segments: ['pediatric', 'difficult_vein'] })).toBe(
      'Reassigned, off pediatric, off difficult vein',
    )
    expect(describeOutcome({ outcome: 'review_closed', review_date: null, reassign_segments: [] })).toBe('Review closed')
  })
})

describe('R49 and the watermark footer', () => {
  it('caption is the locked sentence', () => {
    expect(R49_CAPTION).toBe(
      'Ships last. Deployed only after HR signs off the staffing-review outcome vocabulary, the employee-response evidence policy, and the access-log reviewer and cadence.',
    )
  })
  it('423 is recognised from ApiPostError.status and from apiFetch message', () => {
    expect(isLockedError({ status: 423 })).toBe(true)
    expect(isLockedError(new Error('API 423: /x'))).toBe(true)
    expect(isLockedError(new Error('API 500: /x'))).toBe(false)
  })
  it('footer carries all four slots — period · as-of · downloader · access-log id', () => {
    const f = buildExitFooter({ period: '2026-07-31..2026-08-30', asOf: null, viewer: 'head@ops.example.org', accessId: 4242 })
    expect(f).toContain('head@ops.example.org')
    expect(f).toContain('access log #4242')
    expect(f).toContain('period 2026-07-31..2026-08-30')
    expect(f).toContain('data as of —')
  })
})
