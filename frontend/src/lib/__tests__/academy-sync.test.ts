import { describe, expect, it } from 'vitest'

import {
  formatNextSyncEta,
  STALE_THRESHOLD_HOURS,
  STALE_THRESHOLD_MS,
  formatLastSynced,
  formatRelativeStale,
  isStale,
  parseSyncMs,
} from '../academy-sync'

describe('next scheduled module sync', () => {
  it('uses the next three-hourly daytime tick', () => {
    expect(formatNextSyncEta(Date.parse('2026-09-05T11:06:00Z'))).toBe('~05 Sept 2026, 19:30 IST')
  })
  it('preserves the deliberate overnight gap', () => {
    expect(formatNextSyncEta(Date.parse('2026-09-05T23:01:00Z'))).toBe('~06 Sept 2026, 10:30 IST')
  })
})

// Fixed "now" = 2026-07-17T12:00:00Z  →  epoch-ms.
const NOW = Date.parse('2026-07-17T12:00:00Z')
// One hour in ms.
const HOUR = 60 * 60 * 1000

describe('academy-sync thresholds (PRD F31)', () => {
  it('locks the stale threshold at thirty-six hours', () => {
    expect(STALE_THRESHOLD_HOURS).toBe(36)
    expect(STALE_THRESHOLD_MS).toBe(36 * 60 * 60 * 1000)
    expect(STALE_THRESHOLD_MS).toBe(129_600_000)
  })
})

describe('parseSyncMs', () => {
  it('parses ISO strings and rejects garbage', () => {
    expect(parseSyncMs('2026-07-17T12:00:00Z')).toBe(NOW)
    expect(parseSyncMs(null)).toBeNull()
    expect(parseSyncMs(undefined)).toBeNull()
    expect(parseSyncMs('')).toBeNull()
    expect(parseSyncMs('not-a-date')).toBeNull()
  })
})

describe('isStale (PRD F31 strict greater-than threshold)', () => {
  it('returns false for a fresh sync (1 h old)', () => {
    expect(isStale(new Date(NOW - HOUR).toISOString(), NOW)).toBe(false)
  })

  it('returns false at exactly the threshold boundary (strict >)', () => {
    const exactly = new Date(NOW - STALE_THRESHOLD_MS).toISOString()
    expect(isStale(exactly, NOW)).toBe(false)
  })

  it('returns true one millisecond past the threshold boundary', () => {
    const past = new Date(NOW - STALE_THRESHOLD_MS - 1).toISOString()
    expect(isStale(past, NOW)).toBe(true)
  })

  it('treats missing / invalid sync as stale (never silently fresh)', () => {
    expect(isStale(null, NOW)).toBe(true)
    expect(isStale(undefined, NOW)).toBe(true)
    expect(isStale('', NOW)).toBe(true)
    expect(isStale('garbage', NOW)).toBe(true)
  })
})

describe('formatLastSynced (IST, never fabricate)', () => {
  it('formats a known UTC instant to IST DD Mon YYYY, HH:MM IST', () => {
    // 2026-07-17T12:00:00Z == 17:30 IST → "17 Jul 2026, 17:30 IST"
    expect(formatLastSynced('2026-07-17T12:00:00Z')).toBe(
      '17 Jul 2026, 17:30 IST',
    )
  })

  it('returns em-dash for null / invalid', () => {
    expect(formatLastSynced(null)).toBe('Not available')
    expect(formatLastSynced('')).toBe('Not available')
    expect(formatLastSynced('nope')).toBe('Not available')
  })
})

describe('formatRelativeStale', () => {
  it('reports hours under 48 h', () => {
    expect(
      formatRelativeStale(new Date(NOW - 2 * HOUR).toISOString(), NOW),
    ).toBe('last synced 2 h ago')
  })

  it('reports days at/over 48 h', () => {
    expect(
      formatRelativeStale(new Date(NOW - 72 * HOUR).toISOString(), NOW),
    ).toBe('last synced 3 d ago')
  })

  it('unknown when sync missing', () => {
    expect(formatRelativeStale(null, NOW)).toBe('last sync unknown')
  })
})
