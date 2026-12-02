import { describe, expect, it } from 'vitest'
import { composeVisitSentence, EM_DASH } from './composeVisitSentence'
import type { SentenceSlots } from '../../api/visit'

// C13 row 12 — the sanctioned fixture 9/23/6/4/3/Westside/5 (test-only; never on the screen path).
const FULL: SentenceSlots = {
  'places-needing-visit': 9,
  'recerts-due': 23,
  'never-certified': 6,
  'hubs-no-session-6mo': 4,
  'pending-requests': 3,
  'nearest-place': 'Westside',
  'nearest-due-count': 5,
}

describe('composeVisitSentence', () => {
  it('renders the locked full shape character for character', () => {
    expect(composeVisitSentence(FULL)).toBe(
      'This week: 9 places need a visit — 23 recertifications due, 6 FieldSpecialist never certified, '
      + '4 hubs with no in-person session in 6 months, 3 pending trainer requests. Nearest: Westside (5 due).',
    )
  })

  it('empty variant keeps pending-requests', () => {
    expect(composeVisitSentence({ ...FULL, 'places-needing-visit': 0 })).toBe(
      'Nothing due in your scope this week. 3 pending trainer requests.',
    )
  })

  it('all-null due counts is the empty variant with an em dash for pending when null', () => {
    const nulls: SentenceSlots = {
      'places-needing-visit': null, 'recerts-due': null, 'never-certified': null,
      'hubs-no-session-6mo': null, 'pending-requests': null, 'nearest-place': null, 'nearest-due-count': null,
    }
    expect(composeVisitSentence(nulls)).toBe(`Nothing due in your scope this week. ${EM_DASH} pending trainer requests.`)
  })

  it('a single null slot renders an em dash, never 0', () => {
    const out = composeVisitSentence({ ...FULL, 'hubs-no-session-6mo': null, 'nearest-place': null })
    expect(out).toContain(`${EM_DASH} hubs with no in-person session`)
    expect(out).toContain(`Nearest: ${EM_DASH} (5 due).`)
    expect(out).not.toContain('0 hubs')
  })
})
