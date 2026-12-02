import { describe, expect, it } from 'vitest'

import { fmtIST, istDateKey } from '../time'

describe('fmtIST', () => {
  it('formats ISO timestamps in the locked IST shape', () => {
    expect(fmtIST('2026-07-13T08:35:00Z')).toBe('13 Jul 2026 Mon 14:05 (IST)')
  })

  it('coerces epoch-second strings and rejects invalid input', () => {
    expect(fmtIST('1783931700')).toBe('13 Jul 2026 Mon 14:05 (IST)')
    expect(fmtIST('not-a-date')).toBe('—')
  })
})

describe('istDateKey', () => {
  it.each([
    ['2026-09-05T18:29:59Z', '2026-09-05'],
    ['2026-09-05T18:30:00Z', '2026-09-06'],
    ['2026-12-31T18:30:00Z', '2027-01-01'],
  ])('uses the India event day for %s', (timestamp, day) => {
    expect(istDateKey(timestamp)).toBe(day)
  })
})
