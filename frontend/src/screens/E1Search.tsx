/**
 * E1Search — FieldSpecialist-360 entry screen: search box + best/worst leaderboard.
 *
 * 2026-05-16 Phase-2 fixture-rip:
 *   - removed SPECIALIST_LEADERBOARD initial-state + on-error fallback
 *   - live search wired to /voc-complaints/v1/search/* endpoints
 *     (case · request_id · mobile_last4 · name · emp-code · full-mobile)
 *   - useApi drives both best + worst columns; failures surface ErrorBanner
 *   - loading: skeleton rows · error: banner · empty: explicit empty state
 */
import { useState, useEffect } from 'react'
import { Icon } from '../components/Icon'
import { AppShell } from '../components/AppShell'
import { type LeaderboardRow } from '../data/specialistData'
import { apiFetch, apiDownload, AuthExpiredError } from '../api/client'
import { ErrorBanner, EmptyState, SkeletonRows } from '../components/UXStates'
import type { LeaderboardCard, LeaderboardResponse } from '../api/types'

const LB_BASE = '/specialist-360/v1/specialist/_leaderboard'
const EXPORT_BASE = '/specialist-360/v1/specialist/_export.csv'
const CITIES_URL = '/specialist-360/v1/lookups/cities'
const HUBS_URL = '/specialist-360/v1/lookups/hubs'

type Hub = { hub_id: number; hub_name: string | null }

function FilterSelect({ label, value, onChange, options }: { label: string; value: string[]; onChange: (v: string[]) => void; options: { value: string; label: string }[] }) {
  return <details><summary>{label}: {value.length ? value.length + ' selected' : 'All'}</summary>
    <fieldset><legend>{label}</legend>{options.map(o => <label key={o.value} style={{ display: 'block' }}>
      <input type="checkbox" checked={value.includes(o.value)} onChange={e => onChange(e.target.checked ? [...value, o.value] : value.filter(v => v !== o.value))} /> {o.label}
    </label>)}<button type="button" onClick={() => onChange([])}>Clear {label.toLowerCase()}</button></fieldset>
  </details>
}

function geography(cities: string[], hubs: string[]): URLSearchParams {
  const p = new URLSearchParams()
  cities.forEach(c => p.append('city_codes', c))
  hubs.forEach(h => p.append('hub_ids', h))
  return p
}

function toRow(c: LeaderboardCard, metric: string): LeaderboardRow {
  return {
    rank: c.rank, emp_id: c.emp_id ?? '', specialist_id: c.specialist_id,
    name: c.name, hub: c.hub_name ?? '', city: c.city_code ?? '',
    value: c.metric_value ?? 0, unit: metric === 'vpp_per_1000' ? '/1000' : '',
    draws: c.draws_in_window, surveys: c.surveys_in_window, tenure: c.tenure_label ?? '',
  }
}

function detectQueryType(q: string): string {
  if (!q) return '—'
  if (/^hub:/i.test(q)) return 'Hub'
  if (/^emp:/i.test(q)) return 'EMP code'
  if (/^[Ee][Mm][Pp]\d+$/i.test(q) || /^EH\d+$/i.test(q)) return 'EMP code'
  if (/^OB[A-Z]{0,4}\d{4,}$/i.test(q)) return 'Order ID'
  if (/^[A-Za-z]{2,4}\d{4,}$/.test(q) || /^[Rr][Ee][Qq]-?\d+$/i.test(q)) return 'Request ID · 2-hop'
  // E-prefix pins to FieldSpecialist ID. Bare numeric (1-5 digits) fans out across
  // FieldSpecialist ID ∪ EMP ID ∪ phone last-4 ∪ order ID — backend dedupes/merges.
  if (/^[Ee]\d{1,5}$/.test(q)) return 'FieldSpecialist ID'
  if (/^\d{10}$/.test(q)) return 'Phone'
  if (/^\d{1,5}$/.test(q)) return 'FieldSpecialist / EMP / order ID'
  if (q.length >= 2 && /[a-zA-Z]/.test(q)) return 'Name search'
  return '—'
}

function GateToggle({ label, checked, onChange }: { label: string; checked: boolean; onChange: (v: boolean) => void }) {
  return <label><input type="checkbox" checked={checked} onChange={e => onChange(e.target.checked)} /> {label}</label>
}

function ChipGroup<T extends string | number>({ label, value, onChange, options }: { label: string; value: T; onChange: (v: T) => void; options: { id: T; label: string }[] }) {
  return (
    <div className="hstack" style={{ gap: 8 }}>
      <span className="ty-caption" style={{ color: 'var(--brand-text-soft)' }}>{label}</span>
      <div style={{ display: 'inline-flex', padding: 3, background: 'var(--brand-bg-soft)', border: '1px solid var(--brand-border)', borderRadius: 8 }}>
        {options.map(o => (
          <button key={String(o.id)} onClick={() => onChange(o.id)} style={{ padding: '4px 10px', border: 0, borderRadius: 5, background: value === o.id ? 'var(--surface-card, #fff)' : 'transparent', color: value === o.id ? 'var(--brand-text)' : 'var(--brand-text-soft)', font: '600 12px var(--font)', boxShadow: value === o.id ? 'var(--sh-1)' : 'none', cursor: 'pointer' }}>
            {o.label}
          </button>
        ))}
      </div>
    </div>
  )
}

function LeaderboardColumn({ kind, metric, metricLabel, winLabel, rows, loading, error, onRetry, onOpen }: {
  kind: 'best' | 'worst'
  metric: string
  metricLabel: string
  winLabel: string
  rows: LeaderboardRow[]
  loading?: boolean
  error?: string | null
  onRetry?: () => void
  onOpen?: (specialistId: number) => void
}) {
  const isBest = kind === 'best'
  const accent = isBest ? 'var(--brand-green)' : 'var(--sla-red)'
  // F-021 2026-05-19: Best column header bg was --brand-green-15 (pale green).
  // The audit read this as "orange-tinted warning" — pale-warm tints are easy
  // to misread. Letting the green check + green text + green left-border carry
  // the success signal without a panel-tint reads cleaner. Worst keeps the
  // pale-red bg because red IS the alarm signal there.
  const lighter = isBest ? 'transparent' : 'var(--surface-danger-soft, #FDECEA)'
  return (
    <div className="card" style={{ padding: 0, overflow: 'hidden', borderLeft: `4px solid ${accent}` }}>
      <div style={{ padding: '14px 18px', borderBottom: '1px solid var(--brand-border-soft)', display: 'flex', alignItems: 'center', gap: 10, background: lighter }}>
        <Icon name={isBest ? 'check-circle' : 'alert-triangle'} size={16} style={{ color: accent }} />
        <div>
          <div style={{ font: '700 14px/1.2 var(--font)', color: isBest ? 'var(--brand-green-deep)' : 'var(--sla-red)' }}>
            {isBest ? 'Best' : 'Worst'} {rows.length || ''} · {winLabel} · {metricLabel}
          </div>
          <div className="ty-caption" style={{ color: 'var(--brand-text-muted)', marginTop: 2 }}>
            {isBest
              ? (metric === 'vpp_per_1000' ? 'Lowest VPP — fewest painful pricks' : 'Highest NPS — happiest customers')
              : (metric === 'vpp_per_1000' ? 'Highest VPP — most painful pricks' : 'Lowest NPS — unhappiest customers')}
          </div>
        </div>
      </div>
      <div>
        {loading ? (
          <div style={{ padding: 18 }}>
            <SkeletonRows count={5} height={48} />
          </div>
        ) : error ? (
          <div style={{ padding: 18 }}>
            <ErrorBanner
              message={`Could not load ${isBest ? 'best' : 'worst'} leaderboard`}
              detail={error}
              onRetry={onRetry}
            />
          </div>
        ) : rows.length === 0 ? (
          <div style={{ padding: 18 }}>
            <EmptyState
              icon="users"
              title={`No ${isBest ? 'best' : 'worst'} FieldSpecialist in this window`}
              hint={`No FieldSpecialist met the ≥100 completed-draws floor for ${winLabel.toLowerCase()} window. Widen the window or lower the floor.`}
              size="compact"
            />
          </div>
        ) : rows.map(r => (
          <div key={`${r.emp_id}-${r.specialist_id}`} style={{ display: 'grid', gridTemplateColumns: '32px 1fr auto', gap: 12, alignItems: 'center', padding: '12px 18px', borderTop: '1px solid var(--brand-border-soft)', cursor: 'pointer', transition: 'background .12s' }}
            onClick={() => onOpen?.(r.specialist_id)}
            onMouseEnter={e => { e.currentTarget.style.background = 'var(--brand-bg-softer)' }}
            onMouseLeave={e => { e.currentTarget.style.background = 'transparent' }}
          >
            <span style={{ width: 28, height: 28, borderRadius: 6, background: r.rank === 1 ? accent : 'var(--brand-bg-soft)', color: r.rank === 1 ? '#fff' : 'var(--brand-text-muted)', display: 'grid', placeItems: 'center', font: '700 13px var(--font-mono)', flexShrink: 0 }}>
              {r.rank}
            </span>
            <div style={{ minWidth: 0 }}>
              <div style={{ font: '700 14px/1.2 var(--font)', color: 'var(--brand-text)' }}>{r.name}</div>
              <div className="ty-caption" style={{ marginTop: 2, color: 'var(--brand-text-muted)' }}>{r.hub} · {r.city}</div>
            </div>
            <div style={{ textAlign: 'right' }}>
              <div style={{ font: '700 14px/1 var(--font-mono)', color: isBest ? 'var(--brand-green-deep)' : 'var(--sla-red)' }}>
                {metric === 'vpp_per_1000' ? `${r.value} ${r.unit}` : `${r.value}`}
              </div>
              <div className="ty-caption tnum" style={{ marginTop: 2, color: 'var(--brand-text-soft)' }}>{(r.surveys ?? 0).toLocaleString('en-IN')} surveys · {r.draws.toLocaleString('en-IN')} draws · {r.tenure}</div>
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}

/**
 * E1 is the FieldSpecialist-360 page. ALL search hits must return FieldSpecialist, not
 * customers. We hit `/specialist-360/v1/specialist/_search?q=…` which internally
 * does name-fuzzy / emp_id / mobile_last4 / mobile_full / specialist_id
 * matching and returns a unified `results` list. The `detected` header
 * chip is a pure UI hint; it no longer drives endpoint routing (B27).
 */
interface SpecialistSearchResult {
  specialist_id: number
  name: string | null
  emp_id: string | null
  hub_name: string | null
  city_code: string | null
  stripe_level: string | null
  status: string | null
  photo_url: string | null
  match_score: number | null
  // Person-link surfacing (mig 107). person_id collapses rejoin siblings;
  // rejoin_count is total siblings under the same person_id (incl this row).
  // 1 = singleton, ≥2 = rejoin history present.
  person_id: number | null
  rejoin_count: number | null
  // E1 search v3 enrichment pills (2026-05-17).
  tenure_days: number | null
  nps_p50: number | null
  vpp_per_1k_lifetime: number | null
  total_draws_lifetime: number | null
  is_hmo: boolean | null
}
interface SpecialistSearchResp {
  query: string
  matched_via: string
  count: number
  total: number
  page: number
  page_size: number
  results: SpecialistSearchResult[]
}

function SearchResultsView({ q, nonce = 0, detected, includeInactive, excludeRunners, includeTestHubs, cities, hubs }: { cities: string[]; hubs: string[]; q: string; nonce?: number; detected: string; includeInactive: boolean; excludeRunners: boolean; includeTestHubs: boolean }) {
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<number[]>([])
  const [exportError, setExportError] = useState<string | null>(null)
  const [resp, setResp] = useState<SpecialistSearchResp | null>(null)
  const [failedPhotos, setFailedPhotos] = useState<Set<string>>(() => new Set())
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const t = q.trim()
    if (!t || t.length < 2) { setResp(null); setError(null); return }
    const ctrl = new AbortController()
    setLoading(true); setError(null); setResp(null); setSelected([])
    const timer = setTimeout(() => {
      const qs = `q=${encodeURIComponent(t)}&include_inactive=${includeInactive}&exclude_runners=${excludeRunners}&include_test_hubs=${includeTestHubs}&${geography(cities, hubs)}&page=${page}&page_size=50`
      apiFetch<SpecialistSearchResp>(`/specialist-360/v1/specialist/_search?${qs}`, ctrl.signal)
        .then(r => { if (!ctrl.signal.aborted) { setResp(r); setLoading(false) } })
        .catch(e => {
          if (e.name === 'AbortError') return
          setResp(null)
          setError(String(e?.message ?? e))
          setLoading(false)
        })
    }, 280)  // debounce
    return () => { clearTimeout(timer); ctrl.abort() }
  }, [q, nonce, includeInactive, excludeRunners, includeTestHubs, cities, hubs, page])

  const results = resp?.results ?? []
  const total = resp?.total ?? 0
  const tooShort = q.trim().length < 2

  if (tooShort) {
    return (
      <EmptyState
        icon="search"
        title="Type at least 2 characters"
        hint="Try a name, FieldSpecialist ID (1-4 digit), EMP code, request ID (e.g. BLR1234567), order ID (e.g. OBLR9000001 or 9000001), hub:BLR-SouthHub, mobile last-4, or full mobile. Active FieldSpecialist only by default."
      />
    )
  }

  return (
    <div>
      <div className="hstack" style={{ marginBottom: 12, padding: '0 4px', gap: 10 }}>
        <span style={{ font: '600 14px var(--font)' }}>{loading ? 'Searching…' : `${total} FieldSpecialist for "${q}"`}</span>
        <span className="chip chip--outline">{detected}</span>
        {resp?.matched_via && !loading && (
          <span className="ty-caption" style={{ color: 'var(--brand-text-soft)' }}>via {resp.matched_via.replace(/_/g, ' ')}</span>
        )}
      </div>

      <div className="hstack">
        <button type="button" disabled={loading || !results.length} onClick={async () => {
          setExportError(null)
          const params = geography(cities, hubs)
          params.set('kind', 'all'); params.set('limit', '50')
          params.set('include_inactive', String(includeInactive)); params.set('exclude_runners', String(excludeRunners)); params.set('include_test_hubs', String(includeTestHubs))
          ;(selected.length ? selected : results.map(r => r.specialist_id)).forEach(id => params.append('specialist_ids', String(id)))
          try { await apiDownload(`${EXPORT_BASE}?${params}`, 'specialist-search.csv') } catch (e) { setExportError(String((e as Error).message)) }
        }}>CSV · {selected.length ? `${selected.length} selected` : 'current page'}</button>
        <button type="button" disabled={loading || page <= 1} onClick={() => { setResp(null); setLoading(true); setPage(p => p - 1) }}>Previous</button>
        <span>Page {page} of {Math.max(1, Math.ceil(total / 50))}</span>
        <button type="button" disabled={loading || page * 50 >= total} onClick={() => { setResp(null); setLoading(true); setPage(p => p + 1) }}>Next</button>
        {exportError && <span role="alert">{exportError}</span>}
      </div>
      {error && <ErrorBanner size="full" message="Search failed" detail={error} />}

      {loading && <SkeletonRows count={4} height={56} />}

      {!loading && !error && results.length > 0 && (
        <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
          <div style={{ padding: '10px 14px', borderBottom: '1px solid var(--brand-border-soft)', font: '600 11px var(--font-mono)', color: 'var(--brand-text-soft)', letterSpacing: '.06em', textTransform: 'uppercase' }}>FieldSpecialist · {results.length}</div>
          {results.map(r => {
            const initials = (r.name ?? '').split(' ').map(p => p[0]).filter(Boolean).slice(0, 2).join('').toUpperCase() || '?'
            const photoKey = `${r.specialist_id}:${r.photo_url}`
            const hasPhoto = !!r.photo_url && !failedPhotos.has(photoKey) && (r.photo_url.startsWith('data:') || r.photo_url.startsWith('http') || /^\/specialist-360\/v2\/identity\/photo\/file\/[0-9a-f]{32}\.(jpg|png)$/.test(r.photo_url))
            return (
              <div key={r.specialist_id}>
                <label><input type="checkbox" aria-label={`Select FieldSpecialist ${r.specialist_id}`} checked={selected.includes(r.specialist_id)} onChange={e => setSelected(ids => e.target.checked ? [...ids, r.specialist_id] : ids.filter(id => id !== r.specialist_id))} /> Select</label>
              <a
                href={`#e2:${r.specialist_id}`}
                style={{ display: 'grid', gridTemplateColumns: '40px 1fr auto auto', gap: 12, alignItems: 'center', padding: '12px 14px', borderTop: '1px solid var(--brand-border-soft)', textDecoration: 'none', color: 'inherit' }}
              >
                {hasPhoto ? (
                  <img
                    src={r.photo_url!}
                    onError={() => setFailedPhotos(previous => new Set(previous).add(photoKey))}
                    alt={r.name ?? 'FieldSpecialist'}
                    style={{ width: 36, height: 36, borderRadius: 999, objectFit: 'cover', background: 'var(--brand-bg-soft)' }}
                  />
                ) : (
                  <div className="avatar sm avatar--orange" style={{ width: 36, height: 36, fontSize: 13 }}>{initials}</div>
                )}
                <div style={{ minWidth: 0 }}>
                  <div style={{ font: '700 14px/1.2 var(--font)', color: 'var(--brand-text)', display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span>{r.name ?? '—'}</span>
                    {(r.rejoin_count ?? 1) > 1 && (
                      <span
                        className="chip chip--outline"
                        title={`Same human as ${(r.rejoin_count ?? 1) - 1} other specialist_id(s) — person_id ${r.person_id}`}
                        style={{ font: '600 10px var(--font-mono)', padding: '2px 6px', borderColor: 'var(--brand-orange)', color: 'var(--brand-orange)' }}
                      >
                        +{(r.rejoin_count ?? 1) - 1} rejoin
                      </span>
                    )}
                  </div>
                  <div className="ty-caption tnum" style={{ marginTop: 2, color: 'var(--brand-text-muted)' }}>
                    {r.emp_id ?? '—'} · E{r.specialist_id}{r.person_id != null && r.person_id !== r.specialist_id ? ` · person ${r.person_id}` : ''}{r.hub_name ? ` · ${r.hub_name}` : ''}{r.city_code ? ` · ${r.city_code}` : ''}
                  </div>
                </div>
                <div className="hstack" style={{ gap: 6, alignItems: 'center', flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                  {r.is_hmo === true && (
                    <span className="chip" title="Hub Medical Officer" style={{ background: 'var(--brand-orange)', color: '#fff', font: '600 10px var(--font)', padding: '2px 6px' }}>HMO</span>
                  )}
                  {r.is_hmo === false && (
                    <span className="chip chip--outline" title="At-home FieldSpecialist" style={{ font: '500 10px var(--font)', padding: '2px 6px', color: 'var(--brand-text-soft)' }}>FieldSpecialist</span>
                  )}
                  {typeof r.tenure_days === 'number' && r.tenure_days > 0 && (
                    <span className="chip chip--outline" title={`Days on the job: ${r.tenure_days}`} style={{ font: '500 10px var(--font-mono)', padding: '2px 6px' }}>
                      {Math.floor(r.tenure_days / 365) > 0 ? `${Math.floor(r.tenure_days / 365)}y ${Math.floor((r.tenure_days % 365) / 30)}m` : `${Math.floor(r.tenure_days / 30)}m`}
                    </span>
                  )}
                  {typeof r.vpp_per_1k_lifetime === 'number' && (
                    <span className="chip chip--outline" title="VPP per 1000 orders, lifetime" style={{ font: '500 10px var(--font-mono)', padding: '2px 6px', color: r.vpp_per_1k_lifetime > 5 ? 'var(--sla-red)' : 'var(--brand-text-muted)' }}>VPP {r.vpp_per_1k_lifetime.toFixed(1)}</span>
                  )}
                  {typeof r.nps_p50 === 'number' && (
                    <span className="chip chip--outline" title="NPS median (p50), lifetime" style={{ font: '500 10px var(--font-mono)', padding: '2px 6px', color: r.nps_p50 >= 4.5 ? 'var(--brand-green)' : 'var(--brand-text-muted)' }}>NPS {r.nps_p50.toFixed(2)}</span>
                  )}
                  {typeof r.total_draws_lifetime === 'number' && r.total_draws_lifetime > 0 && (
                    <span className="chip chip--outline" title="Lifetime draws" style={{ font: '500 10px var(--font-mono)', padding: '2px 6px', color: 'var(--brand-text-soft)' }}>{r.total_draws_lifetime.toLocaleString('en-IN')}d</span>
                  )}
                </div>
                <span className={`chip ${r.status === 'active' ? 'chip--green' : 'chip--outline'}`}>{r.status ?? '—'}</span>
                <Icon name="arrow-right" size={14} style={{ color: 'var(--brand-text-soft)' }} />
              </a></div>
            )
          })}
        </div>
      )}

      {!loading && !error && total === 0 && resp && (
        <EmptyState icon="search" title={`No FieldSpecialist match "${q}"`} hint="Try a different spelling, full EMP code, or full 10-digit mobile." size="compact" />
      )}
    </div>
  )
}


/** Query handed over by the shell topbar as `#specialist?q=…`. */
function readHashQuery(): string {
  const match = location.hash.match(/\?(?:.*&)?q=([^&]*)/)
  try {
    return match ? decodeURIComponent(match[1]) : ''
  } catch {
    return ''
  }
}

export function E1Search({
  onOpenSpecialist,
  chrome = true,
}: {
  onOpenSpecialist?: (id: number) => void
  /** false when the screen is mounted inside the V2Shell rail — the shell already
   *  supplies brand, search and identity, so rendering AppShell too stacks two
   *  navigations (observed 2026-08-31 in a rendered check). Default true keeps
   *  every existing caller unchanged. */
  chrome?: boolean
} = {}) {
  const [q, setQ] = useState(readHashQuery)
  // Explicit "search now" — re-runs the fetch (the input already searches as
  // you type; the button was a handler-less decoration before 2026-09-01).
  const [searchNonce, setSearchNonce] = useState(0)

  // The shell topbar hands its query over as `#specialist?q=…` — pick it up on
  // mount and whenever the hash changes while this screen is showing.
  useEffect(() => {
    const onHash = () => {
      const value = readHashQuery()
      if (value) setQ(value)
    }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  const [metric, setMetric] = useState<'vpp_per_1000' | 'nps_p50'>('vpp_per_1000')
  const [win, setWin] = useState<'90d' | 'lifetime'>('90d')
  const [count, setCount] = useState<10 | 5 | 20>(10)
  const [includeInactive, setIncludeInactive] = useState(false)
  const [excludeRunners, setExcludeRunners] = useState(true)
  const [includeTestHubs, setIncludeTestHubs] = useState(false)

  // City + hub filter state (Mohan 2026-05-17 — drill into city/hub leaders).
  const [cities, setCities] = useState<string[]>([])
  const [hubs, setHubs] = useState<Hub[]>([])
  const [selectedCity, setSelectedCity] = useState<string[]>([])
  const [selectedHub, setSelectedHub] = useState<string[]>([])  // hub_id as string for <select>

  const [bestRows, setBestRows] = useState<LeaderboardRow[]>([])
  const [worstRows, setWorstRows] = useState<LeaderboardRow[]>([])
  const [loading, setLoading] = useState<boolean>(true)
  const [error, setError] = useState<string | null>(null)
  const [retryToken, setRetryToken] = useState(0)
  const contextKey = JSON.stringify([metric, win, count, includeInactive, excludeRunners, includeTestHubs, selectedCity, selectedHub, retryToken])
  const [loadedKey, setLoadedKey] = useState('')
  const current = loadedKey === contextKey

  // Export exactly the visible ranking IDs. Search has its own selected/page export.
  const [downloading, setDownloading] = useState<'best' | 'worst' | null>(null)
  const [downloadError, setDownloadError] = useState<string | null>(null)

  async function handleDownload(kind: 'best' | 'worst') {
    if (!current || loading || error) return
    setDownloading(kind)
    setDownloadError(null)
    const params = new URLSearchParams({
      kind: 'all',
      metric: metric === 'nps_p50' ? 'nps_avg' : metric,
      window: win,
      limit: String(count),
      include_inactive: String(includeInactive),
      exclude_runners: String(excludeRunners),
    })
    selectedCity.forEach(c => params.append('city_codes', c))
    selectedHub.forEach(h => params.append('hub_ids', h))
    params.set('include_test_hubs', String(includeTestHubs))
    ;(kind === 'best' ? bestRows : worstRows).forEach(r => params.append('specialist_ids', String(r.specialist_id)))
    const url = `${EXPORT_BASE}?${params.toString()}`
    const cityTag = (selectedCity.join('-') || 'all').toLowerCase()
    const today = new Date().toISOString().slice(0, 10) // ist-lint-exempt: non-display
    const fallback = `specialist_${cityTag}_${kind}_${win}_${today}.csv`
    try {
      await apiDownload(url, fallback)
    } catch (e) {
      if (e instanceof AuthExpiredError) {
        setDownloadError('Session expired — sign in again, then retry.')
      } else {
        setDownloadError(String((e as Error)?.message ?? e))
      }
    } finally {
      setDownloading(null)
    }
  }

  // Load cities on mount — single shot, never reloads.
  useEffect(() => {
    const ctrl = new AbortController()
    apiFetch<{ count: number; cities: string[] }>(CITIES_URL, ctrl.signal)
      .then(d => setCities(d.cities ?? []))
      .catch(e => {
        if (e.name === 'AbortError') return
        console.error('cities lookup failed:', e)
        setCities([])
      })
    return () => ctrl.abort()
  }, [])

  // Cascade: refetch hub list whenever selected city changes.
  useEffect(() => {
    const ctrl = new AbortController()
    const urls = selectedCity.length ? selectedCity.map(c => `${HUBS_URL}?city=${encodeURIComponent(c)}`) : [HUBS_URL]
    Promise.all(urls.map(url => apiFetch<{ hubs: Hub[] }>(url, ctrl.signal)))
      .then(responses => {
        if (ctrl.signal.aborted) return
        const next = [...new Map(responses.flatMap(d => d.hubs ?? []).map(h => [h.hub_id, h])).values()]
        setHubs(next)
        setSelectedHub(ids => ids.filter(id => next.some(h => String(h.hub_id) === id)))
      }).catch(e => { if (e.name !== 'AbortError') console.error('hubs lookup failed:', e) })
    return () => ctrl.abort()
  }, [selectedCity])

  useEffect(() => {
    const ctrl = new AbortController()
    setLoading(true)
    setError(null)
    let qs = `metric=${metric}&window=${win}&limit=${count}&include_inactive=${includeInactive}&exclude_runners=${excludeRunners}&include_test_hubs=${includeTestHubs}`
    qs += `&${geography(selectedCity, selectedHub)}`
    Promise.all([
      apiFetch<LeaderboardResponse>(`${LB_BASE}?${qs}&kind=best`, ctrl.signal),
      apiFetch<LeaderboardResponse>(`${LB_BASE}?${qs}&kind=worst`, ctrl.signal),
    ])
      .then(([best, worst]) => {
        if (ctrl.signal.aborted) return
        setBestRows(best.results.map(r => toRow(r, metric)))
        setWorstRows(worst.results.map(r => toRow(r, metric)))
        setLoadedKey(contextKey)
        setLoading(false)
      })
      .catch(e => {
        if (e.name === 'AbortError') return
        // Surface the failure via ErrorBanner; do NOT show fixture data.
        setBestRows([])
        setWorstRows([])
        setError(String(e?.message ?? e))
        setLoading(false)
      })
    return () => ctrl.abort()
  }, [metric, win, count, includeInactive, excludeRunners, includeTestHubs, selectedCity, selectedHub, retryToken, contextKey])

  const retry = () => setRetryToken(t => t + 1)
  const isSearching = q.length > 0
  const detected = detectQueryType(q)
  const metricLabel = metric === 'vpp_per_1000' ? 'VPP per 1000 orders completed' : 'Avg NPS'
  const winLabel = win === '90d' ? '90d' : 'Lifetime'

  // F-018 2026-05-19: breadcrumb 'FieldSpecialist 360' dropped — active nav chip + body h1 already say it.
  const body = (
      <div style={{ padding: '24px 24px 48px', maxWidth: 1240, margin: '0 auto' }}>
        <div style={{ marginBottom: 18 }}>
          <h1 className="ty-display" style={{ fontSize: 28, margin: 0 }}>FieldSpecialist 360</h1>
          <p className="ty-caption" style={{ margin: '4px 0 0', color: 'var(--brand-text-soft)' }}>
            Search by name, FieldSpecialist ID (e.g. E592 or 592), EMP code (e.g. emp:840 or 840), request ID (BLR1007556), order ID (OBLR9000001 or 9000001), <code>hub:BLR-SouthHub</code>, full mobile, or last-4. Default scope: active FieldSpecialist only.
          </p>
        </div>

        <div className="card" style={{ padding: 16, marginBottom: 16 }}>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr auto', gap: 10, alignItems: 'center' }}>
            <div style={{ position: 'relative' }}>
              <Icon name="search" size={16} style={{ position: 'absolute', left: 12, top: 12, color: 'var(--brand-text-soft)' }} />
              <input value={q} onChange={e => setQ(e.target.value)}
                placeholder="Try: Rajesh, E1234, EMP5678, BLR1006919, 98••••3210 or last 4 digits"
                style={{ width: '100%', height: 40, padding: '0 12px 0 38px', border: '1px solid var(--brand-border)', borderRadius: 10, background: 'var(--surface-card, #fff)', font: '500 14px var(--font)', color: 'var(--brand-text)' }} />
            </div>
            <button className="btn btn--primary" onClick={() => setSearchNonce(n => n + 1)}><Icon name="search" size={14} /> Search</button>
          </div>
          <div className="hstack" style={{ marginTop: 12, gap: 14 }}>
            <GateToggle label="Include inactive"  checked={includeInactive} onChange={setIncludeInactive} />
            <GateToggle label="Exclude runners"   checked={excludeRunners}  onChange={setExcludeRunners} />
            <GateToggle label="Include test hubs" checked={includeTestHubs} onChange={setIncludeTestHubs} />
            <div className="spacer" />
            {q && <span className="chip chip--orange chip--dot">Detected: {detected}</span>}
          </div>
        </div>

        <div className="hstack" style={{ gap: 18, marginBottom: 14 }}>              <FilterSelect
                label="City"
                value={selectedCity}
                onChange={setSelectedCity}
                options={cities.map(c => ({ value: c, label: c }))}
              />
              <FilterSelect
                label="Hub"
                value={selectedHub}
                onChange={setSelectedHub}
                options={hubs.map(h => ({ value: String(h.hub_id), label: h.hub_name ?? `hub ${h.hub_id}` }))}
              />
</div>
        {isSearching ? (
          <SearchResultsView key={JSON.stringify([q, includeInactive, excludeRunners, includeTestHubs, selectedCity, selectedHub])} cities={selectedCity} hubs={selectedHub} q={q} nonce={searchNonce} detected={detected} includeInactive={includeInactive} excludeRunners={excludeRunners} includeTestHubs={includeTestHubs} />
        ) : (
          <>
            <div className="hstack" style={{ marginBottom: 14, padding: '0 4px', gap: 18, flexWrap: 'wrap' }}>
              <h2 className="ty-h1" style={{ margin: 0, fontSize: 18 }}>Best &amp; Worst FieldSpecialist</h2>
              <div className="spacer" />
              <ChipGroup<'vpp_per_1000' | 'nps_p50'> label="Metric" value={metric} onChange={setMetric} options={[{ id: 'vpp_per_1000', label: 'VPP per 1000 orders completed' }, { id: 'nps_p50', label: 'Avg NPS' }]} />
              <ChipGroup<'90d' | 'lifetime'> label="Window" value={win} onChange={setWin} options={[{ id: '90d', label: '90d' }, { id: 'lifetime', label: 'Lifetime' }]} />
              <ChipGroup<10 | 5 | 20> label="Count" value={count} onChange={setCount} options={[{ id: 20, label: '20' }, { id: 10, label: '10' }, { id: 5, label: '5' }]} />
            </div>
            {/* Export the displayed ranking page, never the full matching directory. */}
            <div className="hstack" style={{ marginBottom: 12, padding: '0 4px', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
              <Icon name="download" size={13} style={{ color: 'var(--brand-text-soft)' }} />
              <span className="ty-caption" style={{ color: 'var(--brand-text-soft)' }}>
                Download {selectedCity.length ? selectedCity.join(', ') : 'all cities'}{selectedHub.length ? ` · hubs ${selectedHub.join(', ')}` : ''} ({win}) as CSV:
              </span>
              <button
                className="btn btn--ghost"
                disabled={downloading !== null || loading || !current || !!error || !bestRows.length}
                onClick={() => handleDownload('best')}
                title={`Top ${count} ranked by ${metricLabel}`}
                style={{ font: '600 12px var(--font)', padding: '4px 10px' }}
              >
                {downloading === 'best' ? 'Building…' : 'Top current page'}
              </button>
              <button
                className="btn btn--ghost"
                disabled={downloading !== null || loading || !current || !!error || !worstRows.length}
                onClick={() => handleDownload('worst')}
                title={`Bottom ${count} ranked by ${metricLabel}`}
                style={{ font: '600 12px var(--font)', padding: '4px 10px' }}
              >
                {downloading === 'worst' ? 'Building…' : 'Bottom current page'}
              </button>
              {downloadError && (
                <span className="ty-caption" style={{ color: 'var(--sla-red)', fontSize: 11 }}>
                  Download failed: {downloadError}
                </span>
              )}
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16, alignItems: 'start' }}>
              <LeaderboardColumn
                kind="best" metric={metric} metricLabel={metricLabel} winLabel={winLabel}
                rows={bestRows}
                loading={loading || (!current && !error)} error={error} onRetry={retry}
                onOpen={onOpenSpecialist}
              />
              <LeaderboardColumn
                kind="worst" metric={metric} metricLabel={metricLabel} winLabel={winLabel}
                rows={worstRows}
                loading={loading || (!current && !error)} error={error} onRetry={retry}
                onOpen={onOpenSpecialist}
              />
            </div>
            <div className="hstack" style={{ marginTop: 12, gap: 6, color: 'var(--brand-text-disabled)' }}>
              <Icon name="info" size={11} />
              <span className="ty-caption" style={{ fontSize: 11 }}>
                Leaderboard candidacy requires ≥ 100 completed draws in {winLabel.toLowerCase()} window. Below the floor, FieldSpecialist are excluded — not shown as "—".
              </span>
            </div>
          </>
        )}
      </div>
  )
  return chrome ? <AppShell active="specialist" dense>{body}</AppShell> : body
}
