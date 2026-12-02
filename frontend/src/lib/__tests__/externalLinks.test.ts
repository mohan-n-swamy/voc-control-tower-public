import { describe, expect, it } from 'vitest'

import { freshdeskTicketUrl } from '../externalLinks'

describe('freshdeskTicketUrl', () => {
  it('builds the production Freshdesk ticket URL', () => {
    expect(freshdeskTicketUrl(3321643)).toBe(
      'https://NorthstarOps.freshdesk.com/a/tickets/3321643',
    )
  })

  it('encodes unexpected string ticket identifiers', () => {
    expect(freshdeskTicketUrl('ticket/1')).toBe(
      'https://NorthstarOps.freshdesk.com/a/tickets/ticket%2F1',
    )
  })
})
