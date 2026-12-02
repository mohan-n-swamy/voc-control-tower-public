import { describe, expect, it } from 'vitest'
import { composeComplaintSentence, type SentenceSlots } from '../../../api/complaintSource'

const base: SentenceSlots = {
  'request-id': 'HYD1002036', 'specialist-name': 'Priya', 'hub-name': 'Southgate',
  'verified-complaints': 2, 'survey-painful-pricks': 4, draws: 260, weeks: 8, agreement: 'agree',
  'cohort-name': null, 'cohort-type': null, 'intervention-type': null, 'intervention-date': null,
  'route-recommendation': 'trainer',
}

describe('composeComplaintSentence (R43 — slots only, never invented)', () => {
  it('pins the agree shape character for character', () => {
    const s = composeComplaintSentence(base)
    expect(s.headline).toBe('Request HYD1002036 was drawn by Priya, Southgate hub — the signals agree.')
    expect(s.bullets).toEqual([
      '2 verified complaints and 4 survey painful pricks in 8 weeks on 260 draws',
      'Not in any cohort; no intervention logged',
      'Route recommended: trainer',
    ])
  })
  it('renders every null slot as an em dash and never an agree-statement', () => {
    const s = composeComplaintSentence({
      ...base, 'request-id': null, 'specialist-name': null, 'hub-name': null,
      'verified-complaints': null, 'survey-painful-pricks': null, draws: null, agreement: 'unknown',
      'route-recommendation': null,
    })
    expect(s.headline).toBe('Request — was drawn by —, — hub — —.')
    expect(s.bullets[0]).toBe('— verified complaints and — survey painful pricks in 8 weeks on — draws')
    expect(s.bullets[2]).toBe('Route recommended: —')
    expect(s.headline).not.toMatch(/agree/)
  })
  it('states cohort and intervention from the wire', () => {
    const s = composeComplaintSentence({
      ...base, agreement: 'disagree', 'cohort-name': 'Hematoma W2', 'cohort-type': 'hematoma',
      'intervention-type': 'Phlebotomy refresher', 'intervention-date': '2026-07-01',
    })
    expect(s.agreement).toBe('the signals disagree')
    expect(s.bullets[1]).toBe('In cohort Hematoma W2 (hematoma); last intervention Phlebotomy refresher on 2026-07-01')
  })
})
