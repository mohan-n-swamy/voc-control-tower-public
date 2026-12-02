/**
 * S6 csvSafe unit tests (vitest node env).
 * Asserts that safeCsvCell blocks formula injection vectors correctly.
 */
import { describe, it, expect } from 'vitest'
import { safeCsvCell, assertSafeCsvCell } from '../csvSafe'

describe('csvSafe.safeCsvCell', () => {
  it('blocks formula injection: = + - @ at cell start', () => {
    expect(safeCsvCell('=cmd("calc")')).toBe("'=cmd(\"calc\")")
    expect(safeCsvCell('+1E9')).toBe("'+1E9")
    expect(safeCsvCell('-1E9')).toBe("'-1E9")
    expect(safeCsvCell('@shell')).toBe("'@shell")
    expect(safeCsvCell('=A1+B1')).toBe("'=A1+B1")
  })

  it('preserves normal values without quote prefix', () => {
    expect(safeCsvCell('hello')).toBe('hello')
    expect(safeCsvCell('123')).toBe('123')
    expect(safeCsvCell('user@example.com')).toBe('user@example.com') // @ not at start
    expect(safeCsvCell('test-value')).toBe('test-value')
  })

  it('trims whitespace before checking for formula chars', () => {
    expect(safeCsvCell('  =calc')).toBe("'=calc")
    expect(safeCsvCell('\t+1E9')).toBe("'+1E9")
    expect(safeCsvCell('  -2')).toBe("'-2")
  })

  it('handles null and undefined as empty strings', () => {
    expect(safeCsvCell(null)).toBe('')
    expect(safeCsvCell(undefined)).toBe('')
  })

  it('handles empty strings', () => {
    expect(safeCsvCell('')).toBe('')
    expect(safeCsvCell('   ')).toBe('')
  })

  it('coerces non-string types to string safely', () => {
    expect(safeCsvCell(42)).toBe('42')
    expect(safeCsvCell(3.14)).toBe('3.14')
    expect(safeCsvCell(false)).toBe('false')
    expect(safeCsvCell(true)).toBe('true')
  })

  it('assertSafeCsvCell smoke test runs without error', () => {
    // Just verify the assertion function itself works
    expect(() => assertSafeCsvCell()).not.toThrow()
  })
})
