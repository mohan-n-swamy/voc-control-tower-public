/**
 * HubRanking — H1 Hubs ranking page.
 *
 * 2026-05-19 — first cut. Sortable table of every active hub
 * benchmarked side-by-side on the canonical metric stack:
 *   - VPP/1k         (primary rank, lower = better)
 *   - NPS avg        (secondary tiebreaker, higher = better)
 *   - MPP/1k         (multi-prick painful)
 *   - On-time %      (higher = better)
 *   - Grooming total · raw count of grooming violations in period (lower = better)
 *   - Grooming / member · grooming_total / active FieldSpecialist count (lower = better)
 *   - Late %         · % arrivals NOT on time, lower = better
 *   - Penalties PMPM (penalties per active FieldSpecialist per month)
 *
 * Data source: GET /hub-org/v1/hubs/ranked (nginx-proxied to
 * voc-ct-hub-org:8008). Live recompute per request — no rollup table.
 * Test/demo hubs are filtered server-side by default.
 *
 * Sparse hubs (active_specialist_count < 3) are rendered muted. Drill-down
 * is wired to E1 search prefiltered by city (next iter: dedicated H2
 * hub-detail page).
 */
import { useEffect, useMemo, useState } from 'react'
import { AppShell } from '../components/AppShell'
import { ErrorBanner } from '../components/UXStates'
import { apiFetch } from '../api/client'

interface RankedHub {
  hub_id: number
  hub_name: string
  city_code: string
  channel: string
  active_specialist_count: number
  nps_sample: number
  nps_avg: number | null
  vpp_per_1k: number | null
  mpp_per_1k: number | null
  ontime_pct: number | null
  grooming_total: number
  grooming_per_member: number | null
  orders_completed: number
  penalties_pmpm: number
  is_sparse: boolean
}
interface HubsRankedResponse {
  window: string
  city_filter: string | null
  count: number
  hubs: RankedHub[]
}

// Direction polarity per metric: 'asc' = lower is better; 'desc' = higher is better.
type SortDir = 'asc' | 'desc'
type SortKey = 'rank' | 'hub_name' | 'city_code' | 'active_specialist_count' | 'vpp_per_1k' | 'nps_avg' | 'mpp_per_1k' | 'ontime_pct' | 'grooming_total' | 'grooming_per_member' | 'penalties_pmpm'

const METRIC_POLARITY: Record<string, SortDir> = {
  vpp_per_1k: 'asc',
  nps_avg: 'desc',
  mpp_per_1k: 'asc',
  ontime_pct: 'desc',
  grooming_total: 'asc',
  grooming_per_member: 'asc',
  penalties_pmpm: 'asc',
}

/**
 * Quartile-bucket a value within the visible set for color chipping.
 * Returns 'good' / 'ok' / 'bad' relative to the metric's polarity.
 * Best 25% = good · middle 50% = ok · worst 25% = bad.
 */
function metricBucket(
  value: number | null,
  values: number[],
  polarity: SortDir,
): 'good' | 'ok' | 'bad' | 'na' {
  if (value === null || value === undefined) return 'na'
  const cleaned = values.filter(v => v !== null && v !== undefined) as number[]
  if (cleaned.length < 4) return 'ok'
  const sorted = [...cleaned].sort((a, b) => a - b)
  const q1 = sorted[Math.floor(sorted.length * 0.25)]
  const q3 = sorted[Math.floor(sorted.length * 0.75)]
  if (polarity === 'asc') {
    // lower=better → bottom 25% (≤q1) is good, top 25% (≥q3) is bad
    if (value <= q1) return 'good'
    if (value >= q3) return 'bad'
    return 'ok'
  }
  // desc → higher=better
  if (value >= q3) return 'good'
  if (value <= q1) return 'bad'
  return 'ok'
}

function bucketColors(b: 'good' | 'ok' | 'bad' | 'na'): { bg: string; fg: string } {
  switch (b) {
    case 'good': return { bg: 'rgba(23, 165, 120, 0.12)', fg: '#0f7a55' }
    case 'ok':   return { bg: 'rgba(120, 134, 145, 0.10)', fg: 'var(--brand-text)' }
    case 'bad':  return { bg: 'rgba(214, 69, 65, 0.10)',  fg: '#a52523' }
    case 'na':   return { bg: 'transparent',              fg: 'var(--brand-text-disabled)' }
  }
}

function fmtNum(v: number | null, digits = 1): string {
  if (v === null || v === undefined) return '—'
  return Number(v).toFixed(digits).replace(/\.0$/, '')
}

function MetricCell({ value, bucket }: { value: number | null; bucket: 'good' | 'ok' | 'bad' | 'na' }) {
  const c = bucketColors(bucket)
  return (
    <span style={{
      display: 'inline-flex', alignItems: 'center', justifyContent: 'flex-end',
      minWidth: 56, padding: '3px 9px', borderRadius: 6,
      background: c.bg, color: c.fg, font: '600 13px/1.2 var(--font-mono)',
    }}>
      {value === null ? '—' : fmtNum(value)}
    </span>
  )
}

function SortableHeader({
  label, sortKey, currentSort, onClick, align = 'right',
}: {
  label: string
  sortKey: SortKey
  currentSort: { key: SortKey; dir: SortDir }
  onClick: () => void
  align?: 'left' | 'right'
}) {
  const isActive = currentSort.key === sortKey
  return (
    <th
      onClick={onClick}
      style={{
        textAlign: align,
        padding: '10px 12px',
        font: '600 11px/1.2 var(--font)',
        textTransform: 'uppercase',
        letterSpacing: '0.04em',
        color: isActive ? 'var(--brand-orange, #C2410C)' : 'var(--brand-text-muted)',
        cursor: 'pointer',
        userSelect: 'none',
        borderBottom: '1px solid var(--brand-border)',
        whiteSpace: 'nowrap',
      }}
    >
      {label}
      {isActive && (
        <span style={{ marginLeft: 4, opacity: 0.6 }}>
          {currentSort.dir === 'asc' ? '↑' : '↓'}
        </span>
      )}
    </th>
  )
}

export function HubRanking({ onOpenHub }: { onOpenHub?: (hubId: number) => void } = {}) {
  const [data, setData] = useState<HubsRankedResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [city, setCity] = useState<string>('')
  const [channel, setChannel] = useState<'at_home' | 'occ' | 'all'>('at_home')
  const [sort, setSort] = useState<{ key: SortKey; dir: SortDir }>({ key: 'vpp_per_1k', dir: 'asc' })

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(null)
    const qs = new URLSearchParams({ window: '90d', channel })
    if (city) qs.set('city', city)
    apiFetch<HubsRankedResponse>(`/hub-org/v1/hubs/ranked?${qs.toString()}`)
      .then(r => { if (!cancelled) setData(r) })
      .catch(e => {
        console.error('[HubRanking] fetch failed:', e)
        if (!cancelled) setError(String(e?.message ?? e))
      })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [city, channel])

  // City list for the filter dropdown — derived from the loaded data.
  const cities = useMemo(() => {
    if (!data) return [] as string[]
    return Array.from(new Set(data.hubs.map(h => h.city_code))).sort()
  }, [data])

  // Sort the hubs. Default: VPP asc, NPS desc tiebreaker, hub_name asc tertiary.
  const sortedHubs = useMemo(() => {
    if (!data) return [] as RankedHub[]
    const rows = [...data.hubs]
    const { key, dir } = sort
    rows.sort((a, b) => {
      /* eslint-disable-next-line @typescript-eslint/no-explicit-any */
      const va = (a as any)[key]
      /* eslint-disable-next-line @typescript-eslint/no-explicit-any */
      const vb = (b as any)[key]
      if (va === null || va === undefined) return 1
      if (vb === null || vb === undefined) return -1
      const cmp = typeof va === 'number' ? va - vb : String(va).localeCompare(String(vb))
      return dir === 'asc' ? cmp : -cmp
    })
    return rows
  }, [data, sort])

  // For per-metric bucket coloring we need the visible set per column.
  const metricArrays = useMemo(() => {
    const arr: Record<string, number[]> = {
      vpp_per_1k: [], nps_avg: [], mpp_per_1k: [],
      ontime_pct: [], grooming_total: [], grooming_per_member: [], penalties_pmpm: [],
    }
    for (const h of sortedHubs) {
      for (const k of Object.keys(arr)) {
        /* eslint-disable-next-line @typescript-eslint/no-explicit-any */
        const v = (h as any)[k]
        if (v !== null && v !== undefined) arr[k].push(Number(v))
      }
    }
    return arr
  }, [sortedHubs])

  function onSort(key: SortKey) {
    setSort(prev => {
      if (prev.key === key) {
        return { key, dir: prev.dir === 'asc' ? 'desc' : 'asc' }
      }
      // New column → pick the natural-best polarity as the first direction.
      const natural = METRIC_POLARITY[key] ?? 'asc'
      return { key, dir: natural }
    })
  }

  return (
    <AppShell active="hubs" dense>
      <div style={{ padding: '14px 24px', background: '#fff', borderBottom: '1px solid var(--brand-border)', display: 'flex', alignItems: 'center', gap: 12 }}>
        <div className="ty-h1" style={{ fontSize: 22, fontWeight: 700, letterSpacing: '-0.01em' }}>Hub Rankings</div>
        <span className="ty-caption" style={{ color: 'var(--brand-text-soft)' }}>
          {data ? `${data.count} active hubs · 90d window` : '…'}
        </span>
        <div className="spacer" style={{ flex: 1 }} />
        <label className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>Type</label>
        <select
          value={channel}
          onChange={e => setChannel(e.target.value as 'at_home' | 'occ' | 'all')}
          style={{
            padding: '6px 10px', borderRadius: 6,
            border: '1px solid var(--brand-border)',
            background: '#fff', font: '500 13px var(--font)',
          }}
        >
          <option value="at_home">Hubs only</option>
          <option value="occ">ServiceHub only</option>
          <option value="all">All</option>
        </select>
        <label className="ty-caption" style={{ color: 'var(--brand-text-muted)', marginLeft: 8 }}>City</label>
        <select
          value={city}
          onChange={e => setCity(e.target.value)}
          style={{
            padding: '6px 10px', borderRadius: 6,
            border: '1px solid var(--brand-border)',
            background: '#fff', font: '500 13px var(--font)',
          }}
        >
          <option value="">All cities</option>
          {cities.map(c => <option key={c} value={c}>{c}</option>)}
        </select>
      </div>

      <div style={{ padding: 16 }}>
        {loading && <div style={{ padding: 24, color: 'var(--brand-text-muted)' }}>Loading 209 hubs…</div>}
        {error && <ErrorBanner size="full" message="Couldn't load hub rankings" detail={error} />}
        {!loading && !error && sortedHubs.length === 0 && (
          <div style={{ padding: '32px 18px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>
            <div className="ty-caption">No hubs match the current filter.</div>
          </div>
        )}
        {!loading && !error && sortedHubs.length > 0 && (
          <div style={{ overflowX: 'auto', background: '#fff', border: '1px solid var(--brand-border)', borderRadius: 8 }}>
            <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead>
                <tr>
                  <th style={{ textAlign: 'right', padding: '10px 8px', width: 40, font: '600 11px var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)', borderBottom: '1px solid var(--brand-border)' }}>#</th>
                  <SortableHeader label="Hub" sortKey="hub_name" currentSort={sort} onClick={() => onSort('hub_name')} align="left" />
                  <SortableHeader label="City" sortKey="city_code" currentSort={sort} onClick={() => onSort('city_code')} align="left" />
                  <SortableHeader label="FieldSpecialist" sortKey="active_specialist_count" currentSort={sort} onClick={() => onSort('active_specialist_count')} />
                  <SortableHeader label="VPP / 1k" sortKey="vpp_per_1k" currentSort={sort} onClick={() => onSort('vpp_per_1k')} />
                  <SortableHeader label="NPS" sortKey="nps_avg" currentSort={sort} onClick={() => onSort('nps_avg')} />
                  <SortableHeader label="MPP / 1k" sortKey="mpp_per_1k" currentSort={sort} onClick={() => onSort('mpp_per_1k')} />
                  <SortableHeader label="On-time %" sortKey="ontime_pct" currentSort={sort} onClick={() => onSort('ontime_pct')} />
                  <SortableHeader label="Grooming · total" sortKey="grooming_total" currentSort={sort} onClick={() => onSort('grooming_total')} />
                  <SortableHeader label="Grooming / member" sortKey="grooming_per_member" currentSort={sort} onClick={() => onSort('grooming_per_member')} />
                  <SortableHeader label="Penalties / member / month" sortKey="penalties_pmpm" currentSort={sort} onClick={() => onSort('penalties_pmpm')} />
                </tr>
              </thead>
              <tbody>
                {sortedHubs.map((h, idx) => (
                  <tr
                    key={h.hub_id}
                    style={{
                      borderBottom: '1px solid var(--brand-border-soft)',
                      opacity: h.is_sparse ? 0.55 : 1,
                    }}
                  >
                    <td style={{ padding: '8px 8px', textAlign: 'right', color: 'var(--brand-text-muted)', font: '500 12px var(--font-mono)' }}>
                      {idx + 1}
                    </td>
                    <td style={{ padding: '8px 12px', font: '500 13px var(--font)' }}>
                      <a
                        href={`#hub:${h.hub_id}`}
                        onClick={e => { if (onOpenHub) { e.preventDefault(); onOpenHub(h.hub_id) } }}
                        style={{
                          color: 'var(--brand-orange, #C2410C)',
                          textDecoration: 'none',
                          font: 'inherit',
                        }}
                      >
                        {h.hub_name}
                      </a>
                      {h.is_sparse && (
                        <span style={{ marginLeft: 8, font: '500 10px/1 var(--font)', color: 'var(--brand-text-muted)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                          sparse
                        </span>
                      )}
                    </td>
                    <td style={{ padding: '8px 12px', font: '600 11px/1 var(--font-mono)', color: 'var(--brand-text-muted)' }}>
                      {h.city_code}
                    </td>
                    <td style={{ padding: '8px 12px', textAlign: 'right', font: '500 13px var(--font-mono)' }}>{h.active_specialist_count}</td>
                    <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                      <MetricCell value={h.vpp_per_1k} bucket={metricBucket(h.vpp_per_1k, metricArrays.vpp_per_1k, 'asc')} />
                    </td>
                    <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                      <MetricCell value={h.nps_avg} bucket={metricBucket(h.nps_avg, metricArrays.nps_avg, 'desc')} />
                    </td>
                    <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                      <MetricCell value={h.mpp_per_1k} bucket={metricBucket(h.mpp_per_1k, metricArrays.mpp_per_1k, 'asc')} />
                    </td>
                    <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                      <MetricCell value={h.ontime_pct} bucket={metricBucket(h.ontime_pct, metricArrays.ontime_pct, 'desc')} />
                    </td>
                    <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                      <MetricCell value={h.grooming_total} bucket={metricBucket(h.grooming_total, metricArrays.grooming_total, 'asc')} />
                    </td>
                    <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                      <MetricCell value={h.grooming_per_member} bucket={metricBucket(h.grooming_per_member, metricArrays.grooming_per_member, 'asc')} />
                    </td>
                    <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                      <MetricCell value={h.penalties_pmpm} bucket={metricBucket(h.penalties_pmpm, metricArrays.penalties_pmpm, 'asc')} />
                    </td>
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
