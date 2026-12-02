import { describe, expect, it } from 'vitest'

import { definitionHref } from '../definitionsLink'

describe('definitionHref (C6, sole producer of #definitions:{metric_id})', () => {
  it('builds the colon form', () => {
    expect(definitionHref('vpp-per-1000')).toBe(['#definitions', 'vpp-per-1000'].join(':'))
  })
  it('empty / null / whitespace → the list', () => {
    expect(definitionHref('')).toBe('#definitions')
    expect(definitionHref(null)).toBe('#definitions')
    expect(definitionHref('   ')).toBe('#definitions')
  })
  it('escapes an accidental slash', () => {
    expect(definitionHref('a/b')).toBe(['#definitions', 'a%2Fb'].join(':'))
  })
})
