/**
 * HubDetail — H2 hub-detail drill-down.
 *
 * Mohan 2026-05-19: "when I click the hub name I should see the hub
 * members, the HMO, and their numbers of VPP, MPP, NPS, no of painful
 * pricks in last 90 days".
 *
 * Reached from H1 row click. Hash: #hub:<hub_id>. Source:
 * GET /hub-org/v1/hubs/{id}/members-ranked.
 *
 * Layout: hub header (name · city · channel · HMO chip) → members
 * table sorted by painful_count DESC.
 */
import { useEffect, useState } from 'react'
import { AppShell } from '../components/AppShell'
import { ErrorBanner } from '../components/UXStates'
import { apiFetch } from '../api/client'

interface HubIdentity {
  hub_id: number
  hub_name: string
  city_code: string
  channel: string
  is_active: boolean
  hmo_specialist_id: number | null
  hmo_name: string | null
  hmo_emp_id: string | null
}
interface HubMember {
  specialist_id: number
  emp_id: string | null
  name: string
  status: string
  painful_count: number
  orders_completed: number
  nps_sample: number
  nps_avg: number | null
  mpp_count: number
  vpp_per_1k: number | null
  is_hmo: boolean
}
interface HubDetailResponse {
  hub: HubIdentity
  window: string
  member_count: number
  members: HubMember[]
}

function fmtNum(v: number | null, digits = 1): string {
  if (v === null || v === undefined) return '—'
  return Number(v).toFixed(digits).replace(/\.0$/, '')
}

function bucketBg(value: number | null, values: number[], polarity: 'asc' | 'desc' = 'asc'): string {
  if (value === null || value === undefined) return 'transparent'
  const cleaned = values.filter(v => v !== null && v !== undefined)
  if (cleaned.length < 4) return 'transparent'
  const sorted = [...cleaned].sort((a, b) => a - b)
  const q1 = sorted[Math.floor(sorted.length * 0.25)]
  const q3 = sorted[Math.floor(sorted.length * 0.75)]
  if (polarity === 'asc') {
    if (value <= q1) return 'rgba(23, 165, 120, 0.12)'   // green
    if (value >= q3) return 'rgba(214, 69, 65, 0.10)'    // red
    return 'rgba(120, 134, 145, 0.08)'                    // neutral
  }
  if (value >= q3) return 'rgba(23, 165, 120, 0.12)'
  if (value <= q1) return 'rgba(214, 69, 65, 0.10)'
  return 'rgba(120, 134, 145, 0.08)'
}

export function HubDetail({ hubId, onBack }: { hubId?: number; onBack?: () => void }) {
  const [data, setData] = useState<HubDetailResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!hubId) {
      setLoading(false)
      setError('No hub_id provided in URL')
      return
    }
    let cancelled = false
    setLoading(true)
    setError(null)
    apiFetch<HubDetailResponse>(`/hub-org/v1/hubs/${hubId}/members-ranked?window=90d`)
      .then(r => { if (!cancelled) setData(r) })
      .catch(e => {
        console.error('[HubDetail] fetch failed:', e)
        if (!cancelled) setError(String(e?.message ?? e))
      })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [hubId])

  const hub = data?.hub
  const members = data?.members ?? []
  const painfulValues = members.map(m => m.painful_count)
  const mppValues = members.map(m => m.mpp_count)
  const npsValues = members.map(m => m.nps_avg).filter((v): v is number => v !== null)
  const vppValues = members.map(m => m.vpp_per_1k).filter((v): v is number => v !== null)

  return (
    <AppShell active="hubs" dense breadcrumbs={hub ? [
      <a key="back" href="#hubs" onClick={e => { if (onBack) { e.preventDefault(); onBack() } }} style={{ color: 'var(--brand-text-muted)', textDecoration: 'none' }}>Hubs</a>,
      <strong key="name" style={{ color: 'var(--brand-text)' }}>{hub.hub_name}</strong>,
    ] : undefined}>
      <div style={{ padding: '18px 24px', background: '#fff', borderBottom: '1px solid var(--brand-border)' }}>
        <div className="ty-h1" style={{ fontSize: 24, fontWeight: 700, letterSpacing: '-0.01em', marginBottom: 6 }}>
          {hub?.hub_name ?? (loading ? '…' : 'Hub')}
        </div>
        <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
          <span className="ty-caption" style={{ font: '600 11px var(--font-mono)', color: 'var(--brand-text-muted)' }}>
            {hub?.city_code ?? '—'}
          </span>
          <span style={{ font: '500 11px var(--font)', padding: '2px 8px', borderRadius: 999, background: 'var(--brand-bg-soft, rgba(0,0,0,.05))', color: 'var(--brand-text-muted)' }}>
            {hub?.channel ?? '—'}
          </span>
          <span className="ty-caption">{data ? `${data.member_count} active members · 90d window` : ''}</span>
          {hub?.hmo_name && (
            <span style={{
              marginLeft: 'auto',
              padding: '4px 10px', borderRadius: 999,
              background: 'var(--brand-orange-soft, #FEF3E2)',
              color: 'var(--brand-orange, #C2410C)',
              font: '600 12px/1 var(--font)',
            }}>
              HMO · {hub.hmo_name}
            </span>
          )}
        </div>
      </div>

      <div style={{ padding: 16 }}>
        {loading && <div style={{ padding: 24, color: 'var(--brand-text-muted)' }}>Loading members…</div>}
        {error && <ErrorBanner size="full" message="Couldn't load hub detail" detail={error} />}
        {!loading && !error && members.length === 0 && (
          <div style={{ padding: '32px 18px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>
            <div className="ty-caption">No active members in this hub.</div>
          </div>
        )}
        {!loading && !error && members.length > 0 && (
          <div style={{ overflowX: 'auto', background: '#fff', border: '1px solid var(--brand-border)', borderRadius: 8 }}>
            <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead>
                <tr>
                  <th style={hStyle('left', 32)}>#</th>
                  <th style={hStyle('left')}>FieldSpecialist</th>
                  <th style={hStyle('right')}>NPS</th>
                  <th style={hStyle('right')}>Painful pricks · 90d</th>
                  <th style={hStyle('right')}>MPP · 90d</th>
                  <th style={hStyle('right')}>VPP / 1k</th>
                  <th style={hStyle('right')}>Orders · 90d</th>
                  <th style={hStyle('right')}>NPS sample</th>
                </tr>
              </thead>
              <tbody>
                {members.map((m, idx) => (
                  <tr key={m.specialist_id}
                      onClick={() => { location.hash = `specialist-profile:${m.specialist_id}` }}
                      style={{ borderBottom: '1px solid var(--brand-border-soft)', cursor: 'pointer' }}
                      onMouseEnter={e => { (e.currentTarget as HTMLTableRowElement).style.background = 'rgba(0,0,0,.02)' }}
                      onMouseLeave={e => { (e.currentTarget as HTMLTableRowElement).style.background = 'transparent' }}>
                    <td style={cStyle('right', 'var(--brand-text-muted)')}>{idx + 1}</td>
                    <td style={cStyle('left')}>
                      {m.name}
                      {m.is_hmo && (
                        <span style={{ marginLeft: 8, font: '600 9px var(--font)', color: 'var(--brand-orange)', textTransform: 'uppercase', letterSpacing: '0.06em' }}>
                          HMO
                        </span>
                      )}
                      <span style={{ marginLeft: 8, font: '500 11px var(--font-mono)', color: 'var(--brand-text-disabled)' }}>
                        {m.emp_id ?? `E-${m.specialist_id}`}
                      </span>
                    </td>
                    <td style={{ ...cStyle('right'), background: bucketBg(m.nps_avg, npsValues, 'desc') }}>{fmtNum(m.nps_avg, 2)}</td>
                    <td style={{ ...cStyle('right'), background: bucketBg(m.painful_count, painfulValues, 'asc') }}>{m.painful_count}</td>
                    <td style={{ ...cStyle('right'), background: bucketBg(m.mpp_count, mppValues, 'asc') }}>{m.mpp_count}</td>
                    <td style={{ ...cStyle('right'), background: bucketBg(m.vpp_per_1k, vppValues, 'asc') }}>{fmtNum(m.vpp_per_1k)}</td>
                    <td style={cStyle('right', 'var(--brand-text-muted)')}>{m.orders_completed.toLocaleString('en-IN')}</td>
                    <td style={cStyle('right', 'var(--brand-text-muted)')}>{m.nps_sample}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </AppShell>
  )
}

function hStyle(align: 'left' | 'right', width?: number): React.CSSProperties {
  return {
    textAlign: align,
    padding: '10px 12px',
    font: '600 11px/1.2 var(--font)',
    textTransform: 'uppercase',
    letterSpacing: '0.04em',
    color: 'var(--brand-text-muted)',
    borderBottom: '1px solid var(--brand-border)',
    whiteSpace: 'nowrap',
    width,
  }
}
function cStyle(align: 'left' | 'right', color: string = 'var(--brand-text)'): React.CSSProperties {
  return {
    textAlign: align,
    padding: '8px 12px',
    font: align === 'right' ? '500 13px var(--font-mono)' : '500 13px var(--font)',
    color,
  }
}
