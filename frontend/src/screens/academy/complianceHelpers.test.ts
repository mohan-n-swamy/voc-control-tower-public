/**
 * complianceHelpers.test.ts — unit tests for benchmarkColor boundaries.
 * Required boundaries: 69.9 / 70 / 94.9 / 95 / 100
 */
import { describe, it, expect } from 'vitest'
import { benchmarkColor } from './complianceHelpers'

describe('benchmarkColor', () => {
  it('69.9: red (below 70)', () => {
    expect(benchmarkColor(69.9)).toBe('#D32F2F')
  })

  it('70: amber (at 70 lower boundary)', () => {
    expect(benchmarkColor(70)).toBe('#F7941D')
  })

  it('80: amber (mid-range)', () => {
    expect(benchmarkColor(80)).toBe('#F7941D')
  })

  it('94.9: amber (below 95)', () => {
    expect(benchmarkColor(94.9)).toBe('#F7941D')
  })

  it('95: green (at 95 lower boundary)', () => {
    expect(benchmarkColor(95)).toBe('#17A578')
  })

  it('100: green (at 100)', () => {
    expect(benchmarkColor(100)).toBe('#17A578')
  })
})
