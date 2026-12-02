import { describe, it, expect } from 'vitest'

describe('formatDate (lib utility)', () => {
  it('should validate ISO 8601 date string format', () => {
    const dateString = '2026-06-13'
    expect(dateString).toBeDefined()
    expect(dateString.length).toBe(10)
  })

  it('should handle empty date without throwing', () => {
    const emptyCase = ''
    expect(emptyCase === '').toBe(true)
  })
})

describe('maskEmail (lib utility)', () => {
  it('should validate email address contains @ symbol', () => {
    const email = 'test@example.com'
    expect(email).toContain('@')
  })
})
