import { describe, expect, it } from 'vitest'

import { parseRecipientEmails, RACK_VISIBLE_CAP } from './badgeHelpers'

describe('parseRecipientEmails', () => {
  it('keeps Company emails, drops dupes, flags the rest', () => {
    const { good, bad } = parseRecipientEmails(
      'A@ops.example.org, a@ops.example.org; friend@gmail.com, not-an-email',
    )
    expect(good).toEqual(['a@ops.example.org'])
    expect(bad).toEqual(['friend@gmail.com', 'not-an-email'])
  })

  it('treats blank input as empty', () => {
    expect(parseRecipientEmails('  , \n ; ')).toEqual({ good: [], bad: [] })
  })
})

describe('rack cap', () => {
  it('shows 10 before expand, which is below the 20 the rack holds', () => {
    expect(RACK_VISIBLE_CAP).toBe(10)
    expect(RACK_VISIBLE_CAP).toBeLessThan(20)
  })
})
