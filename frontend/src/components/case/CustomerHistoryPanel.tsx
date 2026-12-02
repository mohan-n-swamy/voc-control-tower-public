import { useApi } from '../../api/client'
import type { CustomerHistoryResp } from '../../api/types'
import { freshdeskTicketUrl } from '../../lib/externalLinks'
import { fmtIST } from '../../lib/time'
import { EmptyState, ErrorBanner, SkeletonRows } from '../UXStates'

interface CustomerHistoryPanelProps {
  vocCaseId: number
  owner?: string | null
}

const compactChip = { height: 18, fontSize: 9, padding: '0 6px' }

function initials(actor: string): string {
  const name = actor.includes('@') ? actor.split('@')[0] : actor
  const parts = name.split(/[._\s-]+/).filter(Boolean)
  return (parts.length > 1 ? parts.slice(0, 2).map(part => part[0]).join('') : name.slice(0, 2)).toUpperCase()
}

function shortSubject(subject: string | null): string {
  const text = subject?.trim() || 'No subject'
  return text.length > 60 ? `${text.slice(0, 57)}...` : text
}

function isOwner(actor: string, owner?: string | null): boolean {
  return Boolean(owner && actor.localeCompare(owner, undefined, { sensitivity: 'accent' }) === 0)
}

function Group({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section aria-label={title}>
      <div className="ty-micro" style={{ marginBottom: 6, color: 'var(--brand-text-soft)' }}>{title}</div>
      {children}
    </section>
  )
}

export function CustomerHistoryPanel({ vocCaseId, owner }: CustomerHistoryPanelProps) {
  const { data, loading, error, retry } = useApi<CustomerHistoryResp>(
    `/voc-complaints/v1/voc/case/${vocCaseId}/customer-history`,
  )

  if (loading && !data) return <SkeletonRows count={3} height={42} />
  if (error && !data) {
    return <ErrorBanner message="Could not load customer history" detail={error} onRetry={retry} />
  }
  if (!data) return null

  const fdDegraded = data.degraded.includes('fd_tickets') || data.fd_tickets === null
  const empty = data.prior_cases.length === 0
    && data.contributors.length === 0
    && data.fd_tickets?.length === 0
    && !fdDegraded

  if (empty) {
    return <EmptyState title="First contact with this customer." size="compact" />
  }

  const contributors = [...data.contributors].sort((a, b) => Number(isOwner(b.actor, owner)) - Number(isOwner(a.actor, owner)))

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <Group title="Prior VOC cases">
        {data.prior_cases.length === 0 ? (
          <div className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>None</div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {data.prior_cases.map(item => (
              <a
                key={item.voc_case_id}
                href={`#s2:${item.voc_case_id}`}
                style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', textDecoration: 'none' }}
                aria-label={`Open VOC case ${item.voc_case_id}`}
              >
                <span className="ty-mono" style={{ fontSize: 11, fontWeight: 600 }}>#{item.voc_case_id}</span>
                <span className="ty-caption">{fmtIST(item.received_at)}</span>
                <span className="chip chip--outline" style={compactChip}>{item.source}</span>
                <span className="ty-caption" style={{ color: 'var(--brand-text)' }}>{item.voc_category ?? 'Uncategorised'}</span>
                <span className={`chip ${item.pipeline_status === 'closed' || item.pipeline_status === 'resolved' ? 'chip--green' : 'chip--amber'}`} style={compactChip}>
                  {item.pipeline_status}
                </span>
              </a>
            ))}
          </div>
        )}
      </Group>

      <Group title="Recent Freshdesk tickets">
        {fdDegraded ? (
          <div className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>FD history unavailable</div>
        ) : data.fd_tickets?.length ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {data.fd_tickets.map(ticket => (
              <div key={ticket.freshdesk_ticket_id} style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <a
                  className="ty-mono"
                  href={freshdeskTicketUrl(ticket.freshdesk_ticket_id)}
                  target="_blank"
                  rel="noreferrer"
                  aria-label={`Open Freshdesk ticket ${ticket.freshdesk_ticket_id}`}
                  style={{ fontSize: 11, fontWeight: 600 }}
                >
                  #{ticket.freshdesk_ticket_id}
                </a>
                <span className="ty-caption" title={ticket.fd_subject ?? 'No subject'} style={{ color: 'var(--brand-text)' }}>
                  {shortSubject(ticket.fd_subject)}
                </span>
                <span className="chip chip--outline" style={compactChip}>{ticket.status ?? 'unknown'}</span>
                <span className="ty-caption">{fmtIST(ticket.fd_created_at)}</span>
              </div>
            ))}
          </div>
        ) : (
          <div className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>None</div>
        )}
      </Group>

      <Group title="Worked by">
        {contributors.length === 0 ? (
          <div className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>None</div>
        ) : (
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {contributors.map(contributor => {
              const ownerActor = isOwner(contributor.actor, owner)
              return (
                <div
                  key={contributor.actor}
                  title={contributor.actor}
                  style={{ display: 'inline-flex', alignItems: 'center', gap: 6, padding: '5px 8px', border: '1px solid var(--brand-border-soft)', borderRadius: 8 }}
                >
                  <span className="avatar sm">{initials(contributor.actor)}</span>
                  <span className="ty-caption">{contributor.actions} {contributor.actions === 1 ? 'action' : 'actions'}</span>
                  <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>{fmtIST(contributor.last_touch)}</span>
                  {ownerActor && <span className="chip chip--orange" style={compactChip}>owner</span>}
                </div>
              )
            })}
          </div>
        )}
      </Group>
    </div>
  )
}
