import { describe, expect, it } from 'vitest'

import { fmtDuration } from '../academy-api'

describe('fmtDuration', () => {
  describe('null and zero cases', () => {
    it('returns "Not available" for null', () => {
      expect(fmtDuration(null)).toBe('Not available')
    })

    it('returns "Not available" for 0', () => {
      expect(fmtDuration(0)).toBe('Not available')
    })

    it('returns "Not available" for negative values', () => {
      expect(fmtDuration(-100)).toBe('Not available')
    })
  })

  describe('minutes only (<60m)', () => {
    it('formats 30 seconds as 1m (rounded)', () => {
      expect(fmtDuration(30)).toBe('1m')
    })

    it('formats 45 seconds as 1m (rounded)', () => {
      expect(fmtDuration(45)).toBe('1m')
    })

    it('formats 1800 seconds as 30m', () => {
      expect(fmtDuration(1800)).toBe('30m')
    })

    it('formats 3599 seconds as 1h (rounds to 60 min = 1h)', () => {
      expect(fmtDuration(3599)).toBe('1h')
    })
  })

  describe('hours and minutes (≥60m)', () => {
    it('formats 3600 seconds as 1h', () => {
      expect(fmtDuration(3600)).toBe('1h')
    })

    it('formats 3660 seconds as 1h 1m', () => {
      expect(fmtDuration(3660)).toBe('1h 1m')
    })

    it('formats 5400 seconds as 1h 30m', () => {
      expect(fmtDuration(5400)).toBe('1h 30m')
    })

    it('formats 7200 seconds as 2h', () => {
      expect(fmtDuration(7200)).toBe('2h')
    })

    it('formats 7325 seconds as 2h 2m', () => {
      expect(fmtDuration(7325)).toBe('2h 2m')
    })

    it('formats 9000 seconds as 2h 30m', () => {
      expect(fmtDuration(9000)).toBe('2h 30m')
    })

    it('formats 86400 seconds as 24h', () => {
      expect(fmtDuration(86400)).toBe('24h')
    })
  })

  describe('rounding edge cases', () => {
    it('rounds 30 seconds to 1m', () => {
      expect(fmtDuration(30)).toBe('1m')
    })

    it('rounds 29 seconds to 0m, returns Not available', () => {
      expect(fmtDuration(29)).toBe('Not available')
    })

    it('formats 3630 seconds as 1h 1m (60.5 → 61 min)', () => {
      expect(fmtDuration(3630)).toBe('1h 1m')
    })

    it('formats large duration 1000000 seconds', () => {
      // 1000000 / 60 = 16666.67 → 16667 min = 277h 47m
      expect(fmtDuration(1000000)).toBe('277h 47m')
    })
  })

  describe('DATA-CONTRACT F2 test cases', () => {
    it('test case: 45 minutes = 2700 seconds', () => {
      expect(fmtDuration(2700)).toBe('45m')
    })

    it('test case: 1h 20m = 4800 seconds', () => {
      expect(fmtDuration(4800)).toBe('1h 20m')
    })
  })
})
