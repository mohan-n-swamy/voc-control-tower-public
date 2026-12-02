const FRESHDESK_HOST = import.meta.env.VITE_FRESHDESK_HOST || 'NorthstarOps.freshdesk.com'

export function freshdeskTicketUrl(ticketId: string | number): string {
  return `https://${FRESHDESK_HOST}/a/tickets/${encodeURIComponent(String(ticketId))}`
}
