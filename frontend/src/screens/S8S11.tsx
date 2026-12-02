import { useState, useEffect, useRef, useMemo } from 'react'
import { Icon } from '../components/Icon'
import { AppShell } from '../components/AppShell'
import {
  METRICS, SEGMENTS,
} from '../data/vocData'
import { apiFetch } from '../api/client'
import { ErrorBanner, EmptyState, SkeletonRows } from '../components/UXStates'
import { clipSummary } from '../lib/summaryClip'
import { fmtIST } from '../lib/time'

/* ── Routing API types ── */
interface RoutingRuleRow {
  rule_id: number
  event_type: string
  voc_category: string | null
  voc_subcategory: string | null
  city: string | null
  channel: string | null
  recipient_emails: string[] | null
  cc_emails: string[] | null
  priority: number
  active: boolean
  created_by: string | null
  inserted_at: string
  notes: string | null
}
interface RoutingRulesResp { count: number; rules: RoutingRuleRow[] }

interface UnmatchedEventRow {
  unmatched_event_id: number
  event_type: string
  voc_case_id: number | null
  voc_category: string | null
  voc_subcategory: string | null
  city: string | null
  channel: string | null
  inserted_at: string
  resolved_at: string | null
}
interface UnmatchedResp { count: number; events: UnmatchedEventRow[] }

interface NotificationLogRow {
  notification_log_id: number
  voc_case_id: number | null
  rule_id: number | null
  event_type: string
  recipient_emails: string[]
  status: string
  inserted_at: string
  delivered_at: string | null
  error: string | null
}
interface NotificationsResp { count: number; notifications: NotificationLogRow[] }

/* ── Search type detection ── */
function detectQuery(q: string): { type: string; endpoint: string; display: string } | null {
  const t = q.trim()
  if (!t) return null
  if (/^[A-Z]{2,4}\d{5,10}$/.test(t))
    return { type: 'request_id', endpoint: `/voc-complaints/v1/search/by-request-id/${t}`, display: 'request_id' }
  if (/^\d{4}$/.test(t))
    return { type: 'mobile_last4', endpoint: `/voc-complaints/v1/search/by-mobile-last4?last4=${t}`, display: 'mobile last 4' }
  if (/^\d+$/.test(t) && Number(t) < 1_000_000)
    return { type: 'voc_case_id', endpoint: `/voc-complaints/v1/search/case/${t}`, display: 'VOC case ID' }
  if (t.length >= 3)
    return { type: 'customer_name', endpoint: `/voc-complaints/v1/search/by-customer-name?q=${encodeURIComponent(t)}&limit=10`, display: 'customer name' }
  return null
}

interface SearchCase {
  voc_case_id: number; source: string; request_id: string | null
  voc_category: string | null; summary: string | null; received_at: string
}
// B16: the /search/case/{id} endpoint returns `{mode, query, case: {<obj>}}`
// (singleton), while every other /search/by-* endpoint returns
// `{cases: [...], customers: [...]}`. We accept both wire shapes here and
// normalize to the plural form before rendering — single source of truth
// downstream.
interface SearchResp {
  cases?: SearchCase[]
  customers?: { customer_id: number; mobile_last4: string; customer_name: string; case_count: number }[]
  case?: SearchCase
}

/* ── Shared sub-components ── */

function SourceChip({ source }: { source: string }) {
  // Accept both DB enum and short-code keys — wire is inconsistent.
  const map: Record<string, { cls: string; label: string }> = {
    nps:              { cls: 'chip--orange', label: 'NPS' },
    nps_flagged:      { cls: 'chip--orange', label: 'NPS' },
    social:           { cls: 'chip--red',    label: 'Social' },
    fd:               { cls: 'chip--amber',  label: 'FreshDesk' },
    freshdesk_webhook:{ cls: 'chip--amber',  label: 'FreshDesk' },
    sleuth:           { cls: 'chip--outline',label: 'Sleuth' },
    webhook:          { cls: 'chip--outline',label: 'Webhook' },
    legacy_sheet:     { cls: 'chip--outline',label: 'Legacy' },
  }
  const m = map[source] ?? { cls: 'chip--outline', label: source }
  return <span className={`chip chip--dot ${m.cls}`}>{m.label}</span>
}

function TableHeader({ cols }: { cols: [string, number | null][] }) {
  return (
    <div style={{
      display: 'grid',
      gridTemplateColumns: cols.map(c => c[1] === null ? '1fr' : `${c[1]}px`).join(' '),
      gap: 12, padding: '10px 18px',
      background: 'var(--brand-bg-softer)', borderBottom: '1px solid var(--brand-border)',
      font: '600 10px/1 var(--font)', letterSpacing: '.08em', textTransform: 'uppercase', color: 'var(--brand-text-soft)',
    }}>
      {cols.map((c, i) => <span key={i}>{c[0]}</span>)}
    </div>
  )
}

/* Inline mini sparkline */
function Sparkline({ data, color = 'var(--brand-orange)' }: { data: number[]; color?: string }) {
  const max = Math.max(...data), min = Math.min(...data)
  const range = max - min || 1
  const W = 60, H = 28
  const pts = data.map((v, i) => ({
    x: (i / (data.length - 1)) * W,
    y: H - ((v - min) / range) * (H - 4) - 2,
  }))
  const path = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(' ')
  return (
    <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} style={{ display: 'block' }}>
      <path d={path} fill="none" stroke={color} strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx={pts[pts.length - 1].x} cy={pts[pts.length - 1].y} r="2.5" fill={color} />
    </svg>
  )
}

function KpiCard({ label, value, unit, delta, sparkline, icon, color }: {
  label: string; value: number | string; unit?: string; delta: number;
  sparkline: number[]; icon: string; color: string;
}) {
  return (
    <div className="card" style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div className="hstack" style={{ gap: 8 }}>
        <Icon name={icon} size={14} style={{ color }} />
        <span className="ty-micro" style={{ color: 'var(--brand-text-soft)', fontFamily: 'var(--font-mono)' }}>{label}</span>
      </div>
      <div className="hstack" style={{ alignItems: 'baseline', gap: 6 }}>
        <span style={{ font: '700 26px/1 var(--font)', color: 'var(--brand-text)' }}>{value}{unit}</span>
        <span style={{ font: '600 11px var(--font-mono)', color: delta >= 0 ? 'var(--brand-green)' : 'var(--sla-red)', display: 'inline-flex', alignItems: 'center', gap: 2 }}>
          <Icon name={delta >= 0 ? 'trending-up' : 'trending-down'} size={10} />
          {delta >= 0 ? '+' : ''}{delta}
        </span>
        <div className="spacer" />
        <Sparkline data={sparkline} color={color} />
      </div>
    </div>
  )
}

/* ══════════════════════════════════════════════════
   S8 — Global ⌘K search overlay
══════════════════════════════════════════════════ */

function SearchGroup({ title, count, icon, children }: { title: string; count: number; icon: string; children: React.ReactNode }) {
  return (
    <div style={{ padding: '8px 0 12px', borderBottom: '1px solid var(--brand-border-soft)' }}>
      <div style={{ padding: '6px 18px', display: 'flex', gap: 8, alignItems: 'center' }}>
        <Icon name={icon} size={13} style={{ color: 'var(--brand-text-soft)' }} />
        <span className="ty-micro" style={{ color: 'var(--brand-text-soft)' }}>{title}</span>
        <span className="ty-micro tnum" style={{ color: 'var(--brand-text-disabled)' }}>{count}</span>
      </div>
      {children}
    </div>
  )
}

// Anchor variant — case rows link to #s2:{voc_case_id}. We use an <a> rather
// than onClick so middle-click / cmd-click / right-click-copy-link all work
// (and screen readers announce "link" not "generic clickable element").
function SearchRowLink({ href, children, highlight }: { href: string; children: React.ReactNode; highlight?: boolean }) {
  return (
    <a
      href={href}
      style={{
        padding: '10px 18px',
        display: 'flex',
        gap: 12,
        alignItems: 'center',
        background: highlight ? 'var(--brand-orange-15)' : 'transparent',
        textDecoration: 'none',
        color: 'inherit',
      }}
    >
      <Icon name="corner-down-right" size={12} style={{ color: 'var(--brand-text-disabled)' }} />
      {children}
    </a>
  )
}

// Static variant — used for rows that have no honest destination. Renders
// without any click affordance (cursor:default, no hover) so users aren't
// promised an action that doesn't exist. Customer rows fall into this bucket
// until #customer/{id} is a real surface.
function SearchRowStatic({ children }: { children: React.ReactNode }) {
  return (
    <div style={{ padding: '10px 18px', display: 'flex', gap: 12, alignItems: 'center', cursor: 'default' }}>
      <Icon name="user-circle" size={12} style={{ color: 'var(--brand-text-disabled)' }} />
      {children}
    </div>
  )
}

/* ── RBAC v1.1 search landing — recent closed/legacy cases card grid ── */

interface RecentCard {
  voc_case_id: number
  voc_category: string | null
  voc_subcategory: string | null
  summary: string
  pipeline_status: string
  received_at: string | null
  closed_at: string | null
  source: string
  request_id: string | null
  ticket_id: string | null
  hub_city: string | null
  richness_score: number
  nps: number | null
}
interface RecentResp { count: number; limit: number; category: string | null; cards: RecentCard[] }

// Chip values are sent to the backend as the `category` query param;
// backend resolves 'R&R' → RNR / rnr and 'Not Complaint' → 'Not A Complaint'.
const RECENT_CHIPS: { label: string; value: string | null; hint?: string }[] = [
  { label: 'All',               value: null,               hint: 'All complaints (hides "Not A Complaint" survey noise)' },
  { label: 'Sample Collection', value: 'Sample Collection' },
  { label: 'Report',            value: 'Report' },
  { label: 'Logistics',         value: 'Logistics' },
  { label: 'Customer Service',  value: 'Customer Service' },
  { label: 'R&R',               value: 'R&R',              hint: 'Reach & Resolve — routed for action without defect verdict' },
  { label: 'Not Complaint',     value: 'Not Complaint',    hint: 'NPS-flagged but customer had no issue' },
]

function fmtRelativeAge(closed: string | null, received: string | null): string {
  const iso = closed ?? received
  if (!iso) return ''
  const d = new Date(iso)
  const days = Math.floor((Date.now() - d.getTime()) / 86400000)
  if (days < 1) return 'today'
  if (days === 1) return 'yesterday'
  if (days < 7) return `${days}d ago`
  if (days < 30) return `${Math.floor(days / 7)}w ago`
  return fmtIST(iso)
}

// Map source codes (DB enum) → short label for the SourceChip pill.
// The existing SourceChip in this file maps "nps" / "social" / "fd" / etc.
// — DB source values include 'nps_flagged', 'legacy_sheet', 'freshdesk_webhook'
// so we normalise first.
function normaliseSource(s: string): string {
  if (s === 'nps_flagged') return 'nps'
  if (s === 'freshdesk_webhook') return 'fd'
  if (s === 'legacy_sheet') return 'legacy'
  return s
}

// 1-letter avatar for the source — gives the row a left-rail anchor
// matching the E1 search aesthetic.
function sourceInitial(s: string): { letter: string; color: string; bg: string } {
  const n = normaliseSource(s)
  if (n === 'nps')     return { letter: 'N', color: '#fff', bg: 'var(--brand-orange, #F7941D)' }
  if (n === 'social')  return { letter: 'S', color: '#fff', bg: 'var(--sla-red, #DC2626)' }
  if (n === 'fd')      return { letter: 'F', color: '#fff', bg: '#0EA5E9' }
  if (n === 'legacy')  return { letter: 'L', color: 'var(--brand-text)', bg: 'var(--brand-bg-soft, rgba(0,0,0,.06))' }
  return { letter: s[0]?.toUpperCase() ?? '?', color: 'var(--brand-text)', bg: 'var(--brand-bg-soft, rgba(0,0,0,.06))' }
}

function NpsChip({ score }: { score: number | null }) {
  if (score == null) {
    return (
      <span
        className="chip chip--outline"
        title="No NPS feedback recorded for this case"
        style={{ font: '500 10px var(--font-mono)', padding: '2px 6px', color: 'var(--brand-text-disabled)' }}
      >NPS —</span>
    )
  }
  const color =
    score <= 2 ? 'var(--sla-red, #DC2626)' :
    score === 3 ? 'var(--brand-amber, #B45309)' :
                  'var(--brand-green-deep, #047857)'
  const bg =
    score <= 2 ? 'rgba(220, 38, 38, .10)' :
    score === 3 ? 'rgba(180, 83, 9, .10)' :
                  'rgba(4, 120, 87, .10)'
  return (
    <span
      title={`Customer NPS: ${score}/5`}
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 4,
        padding: '2px 6px', borderRadius: 999,
        background: bg, color, font: '700 11px/1 var(--font-mono)',
      }}
    >NPS {score}</span>
  )
}

function RecentCardsLanding() {
  const [category, setCategory] = useState<string | null>(null)
  const [data, setData] = useState<RecentResp | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(null)
    const url = category
      ? `/voc-complaints/v1/cases/recent?limit=20&category=${encodeURIComponent(category)}`
      : '/voc-complaints/v1/cases/recent?limit=20'
    apiFetch<RecentResp>(url)
      .then(r => { if (!cancelled) setData(r) })
      .catch(e => {
        console.error('[S8 landing] fetch failed:', e)
        if (!cancelled) setError(String(e?.message ?? e))
      })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [category])

  const total = data?.cards.length ?? 0

  return (
    <div>
      {/* Chip row + count header — mirrors E1Search "N FieldSpecialist for ‘q’ ·
          chip · matched via …" pattern. */}
      <div style={{ padding: '12px 18px 8px', display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
        <span style={{ font: '600 12px/1 var(--font)', color: 'var(--brand-text-muted)', marginRight: 6 }}>
          Browse recent
        </span>
        {RECENT_CHIPS.map(c => {
          const active = (category ?? null) === c.value
          return (
            <button
              key={c.label}
              type="button"
              title={c.hint}
              onClick={() => setCategory(c.value)}
              style={{
                padding: '4px 10px', borderRadius: 999,
                border: '1px solid ' + (active ? 'var(--brand-orange, #F7941D)' : 'var(--brand-border, rgba(0,0,0,.12))'),
                background: active ? 'var(--brand-orange, #F7941D)' : 'transparent',
                color: active ? '#fff' : 'var(--brand-text, #0b0d10)',
                font: '600 11px/1 var(--font)', cursor: 'pointer',
              }}
            >{c.label}</button>
          )
        })}
      </div>

      {loading && (
        <div style={{ padding: '0 14px 14px' }}>
          <SkeletonRows count={5} height={64} />
        </div>
      )}
      {error && (
        <div style={{ padding: 14 }}>
          <ErrorBanner size="full" message="Couldn't load recent cases" detail={error} />
        </div>
      )}
      {!loading && !error && total === 0 && (
        <div style={{ padding: '32px 18px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>
          <div className="ty-caption">No closed or legacy cases for this filter.</div>
        </div>
      )}

      {/* E1-style list-row card: header strip + N rows */}
      {!loading && total > 0 && (
        <div className="card" style={{ margin: '0 14px 14px', padding: 0, overflow: 'hidden' }}>
          <div style={{
            padding: '10px 14px', borderBottom: '1px solid var(--brand-border-soft)',
            font: '600 11px var(--font-mono)', color: 'var(--brand-text-soft)',
            letterSpacing: '.06em', textTransform: 'uppercase',
            display: 'flex', alignItems: 'center', gap: 8,
          }}>
            {/* F-016 2026-05-19: header "click a row to open" hint dropped — same hint lives in modal footer. */}
            <span>Cases · {total}</span>
          </div>
          {data!.cards.map(c => {
            const av = sourceInitial(c.source)
            return (
              <a
                key={c.voc_case_id}
                href={`#case:${c.voc_case_id}`}
                style={{
                  display: 'grid',
                  gridTemplateColumns: '40px 1fr auto auto auto',
                  gap: 12, alignItems: 'center',
                  padding: '12px 14px',
                  borderTop: '1px solid var(--brand-border-soft)',
                  textDecoration: 'none', color: 'inherit',
                }}
              >
                {/* Source-typed initial avatar */}
                <div
                  aria-hidden="true"
                  title={`Source: ${c.source}`}
                  style={{
                    width: 36, height: 36, borderRadius: 999,
                    display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
                    background: av.bg, color: av.color,
                    font: '700 13px/1 var(--font)',
                  }}
                >{av.letter}</div>

                {/* Main column — VOC id + summary clip */}
                <div style={{ minWidth: 0 }}>
                  <div style={{ font: '700 14px/1.2 var(--font)', color: 'var(--brand-text)', display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span className="ty-mono" style={{ font: '600 12px var(--font-mono)', color: 'var(--brand-text-muted)' }}>
                      VOC-{c.voc_case_id}
                    </span>
                    {c.voc_category && (
                      <span style={{
                        padding: '2px 8px', borderRadius: 999,
                        background: 'var(--brand-orange-soft, #FEF3E2)',
                        color: 'var(--brand-orange, #C2410C)',
                        font: '600 11px/1.4 var(--font)',
                      }}>{c.voc_category}</span>
                    )}
                    {c.voc_subcategory && (
                      <span style={{
                        padding: '2px 8px', borderRadius: 999,
                        background: 'var(--brand-bg-soft, rgba(0,0,0,.04))',
                        color: 'var(--brand-text-muted, rgba(0,0,0,.65))',
                        font: '500 11px/1.4 var(--font)',
                      }}>{c.voc_subcategory}</span>
                    )}
                  </div>
                  <div className="ty-caption" style={{
                    marginTop: 4, color: 'var(--brand-text-muted)',
                    font: '500 13px/1.4 var(--font)',
                    display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical',
                    overflow: 'hidden',
                  }}>
                    {c.summary ? clipSummary(c.summary) : <em style={{ color: 'var(--brand-text-disabled)' }}>No summary</em>}
                  </div>
                </div>

                {/* NPS chip column */}
                <NpsChip score={c.nps} />

                {/* Hub city chip column */}
                {c.hub_city ? (
                  <span
                    className="chip chip--outline"
                    title={`Hub city ${c.hub_city}`}
                    style={{ font: '500 10px var(--font-mono)', padding: '2px 6px', color: 'var(--brand-text-muted)' }}
                  >{c.hub_city}</span>
                ) : <span />}

                {/* Age chip column */}
                <span style={{
                  font: '500 11px/1 var(--font-mono)', color: 'var(--brand-text-disabled)',
                  whiteSpace: 'nowrap',
                }}>{fmtRelativeAge(c.closed_at, c.received_at)}</span>
              </a>
            )
          })}
        </div>
      )}
    </div>
  )
}

export function S8Search() {
  const [q, setQ] = useState('')
  const [resp, setResp] = useState<SearchResp | null>(null)
  const [loading, setLoading] = useState(false)
  const [latencyMs, setLatencyMs] = useState<number | null>(null)
  // Surface API failures honestly per feedback_silent_catch_keeps_fake_data.
  // Previously `catch(() => setResp(null))` left users staring at an empty
  // results pane with no indication the network died.
  const [error, setError] = useState<string | null>(null)
  // Retry trigger — bumping forces the effect to re-fire with the same query.
  const [retryToken, setRetryToken] = useState(0)
  const debounce = useRef<ReturnType<typeof setTimeout> | null>(null)

  // Memoize so identity is stable across renders unless `q` actually changes.
  // Without this, `detected` is a fresh object every render and listing it
  // in the effect's deps would re-fire the network call on every keystroke.
  const detected = useMemo(() => detectQuery(q), [q])

  useEffect(() => {
    if (debounce.current) clearTimeout(debounce.current)
    if (!detected) { setResp(null); setError(null); return }
    debounce.current = setTimeout(() => {
      setLoading(true)
      setError(null)
      const t0 = Date.now()
      apiFetch<SearchResp>(detected.endpoint)
        .then(r => {
          // B16: /search/case/{id} returns `{mode, query, case: {<obj>}}` —
          // a singleton, not an array. Normalize it into the plural shape
          // every render path expects, otherwise `resp.cases ?? []` is
          // always empty and the user sees "0 results" for a real hit.
          const normalized: SearchResp = r.case && !r.cases
            ? { cases: [r.case], customers: [] }
            : r
          setResp(normalized)
          setLatencyMs(Date.now() - t0)
        })
        .catch(e => {
          // Don't keep fixture/stale data — clear resp AND surface the error.
          console.error('[S8Search] search failed:', e)
          setResp(null)
          setError(String(e?.message ?? e))
        })
        .finally(() => setLoading(false))
    }, 300)
    return () => { if (debounce.current) clearTimeout(debounce.current) }
  }, [detected, retryToken])

  const cases: SearchCase[] = resp?.cases ?? []
  const customers = resp?.customers ?? []

  return (
    <div style={{ background: '#0B0D10AA', width: '100%', minHeight: '100vh', position: 'relative' }}>
      {/* nav-uniformity fix 2026-05-17: S8 is its own primary nav item ('search'),
          not a subscreen of Kanban. Highlighting 'kanban' on S8 was misleading. */}
      <AppShell active="search" dense>
        <div style={{ padding: 24 }}>
          <div className="card" style={{ height: 280, opacity: 0.45 }} />
          <div className="card" style={{ height: 280, opacity: 0.35, marginTop: 12 }} />
        </div>
      </AppShell>

      <div style={{ position: 'absolute', top: 64, left: '50%', transform: 'translateX(-50%)', width: 'min(720px, calc(100% - 48px))', background: '#fff', borderRadius: 14, border: '1px solid var(--brand-border)', boxShadow: '0 24px 60px rgba(0,0,0,.18)', overflow: 'hidden' }}>
        {/* Input */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '14px 18px', borderBottom: '1px solid var(--brand-border)' }}>
          <Icon name="search" size={18} style={{ color: loading ? 'var(--brand-orange)' : 'var(--brand-text-muted)' }} />
          <input autoFocus value={q} onChange={e => setQ(e.target.value)}
            placeholder="Type request_id, mobile last 4, VOC-id, customer name…"
            style={{ flex: 1, height: 30, border: 0, background: 'transparent', outline: 0, font: '500 16px var(--font)', color: 'var(--brand-text)' }} />
          <kbd style={{ font: '500 11px var(--font-mono)', color: 'var(--brand-text-soft)', padding: '3px 8px', background: 'var(--brand-bg-soft)', borderRadius: 6, border: '1px solid var(--brand-border)' }}>esc</kbd>
        </div>

        {/* Detected type */}
        {detected && (
          <div style={{ padding: '10px 18px', background: 'var(--brand-bg-softer)', borderBottom: '1px solid var(--brand-border-soft)', display: 'flex', gap: 10, alignItems: 'center' }}>
            <Icon name="sparkles" size={13} style={{ color: 'var(--brand-orange)' }} />
            <span className="ty-caption" style={{ color: 'var(--brand-text)' }}>
              Detected <strong>{detected.display}</strong> · <code>{detected.endpoint.split('?')[0]}</code>
            </span>
            <div className="spacer" />
            {latencyMs != null && (
              <span className="ty-caption tnum" style={{ color: 'var(--brand-text-soft)' }}>
                {cases.length + customers.length} matches · {latencyMs}ms · live
              </span>
            )}
          </div>
        )}

        {/* Results */}
        <div style={{ maxHeight: 440, overflowY: 'auto' }}>
          {error && (
            <div style={{ padding: '12px 18px' }}>
              <ErrorBanner
                size="full"
                message="Search failed"
                detail={error}
                onRetry={() => setRetryToken(t => t + 1)}
              />
            </div>
          )}
          {cases.length > 0 && (
            <SearchGroup title="Cases" count={cases.length} icon="layout-grid">
              {cases.map((r, i) => (
                <SearchRowLink key={r.voc_case_id} href={`#s2:${r.voc_case_id}`} highlight={i === 0}>
                  <span className="ty-mono" style={{ font: '600 12px var(--font-mono)' }}>VOC-{r.voc_case_id}</span>
                  <SourceChip source={r.source} />
                  {r.request_id && <span className="ty-caption tnum">{r.request_id}</span>}
                  {/* B19: case.summary contains the full Sonnet 5-paragraph
                      narrative (## Context / ## What Happened / …, ~1500 chars).
                      That's too noisy for a single search-row line — clip to a
                      160-char BLUF. Falls back to voc_category, then '—'. */}
                  <span className="ty-body" style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {r.summary ? clipSummary(r.summary) : (r.voc_category ?? '—')}
                  </span>
                  <span className="ty-caption tnum">{fmtIST(r.received_at)}</span>
                </SearchRowLink>
              ))}
            </SearchGroup>
          )}
          {customers.length > 0 && (
            <SearchGroup title="Customers" count={customers.length} icon="user">
              {/* Customer rows have no honest destination yet — there is no
                  #customer/{id} surface. Render as static (no cursor:pointer,
                  no click handler) until that wiring lands. Showing case_count
                  here is the value the user gets right now. */}
              {customers.map(c => (
                <SearchRowStatic key={c.customer_id}>
                  <span className="ty-body" style={{ fontWeight: 600 }}>{c.customer_name}</span>
                  <span className="ty-caption">••• {c.mobile_last4}</span>
                  <div className="spacer" />
                  <span className="ty-caption tnum">{c.case_count} cases</span>
                </SearchRowStatic>
              ))}
            </SearchGroup>
          )}
          {!error && !loading && detected && cases.length === 0 && customers.length === 0 && resp && (
            <div style={{ padding: '32px 18px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>
              <Icon name="search" size={24} style={{ opacity: 0.3, marginBottom: 8 }} />
              <div className="ty-caption">No results for <strong>{q}</strong></div>
            </div>
          )}
          {!q && <RecentCardsLanding />}
        </div>

        {/* Footer — keyboard-nav copy stripped. Click rows directly to open.
            F-017 2026-05-19: dropped "live · tier-aware · agent sees full PII" operator-debug text. */}
        <div style={{ padding: '10px 18px', borderTop: '1px solid var(--brand-border)', display: 'flex', gap: 16, font: '500 11px var(--font)', color: 'var(--brand-text-soft)' }}>
          <span>click a case to open</span>
        </div>
      </div>
    </div>
  )
}

/* ══════════════════════════════════════════════════
   S10 — Admin: routing rules
══════════════════════════════════════════════════ */

function AdminTab({ id, cur, setCur, label, count, tone }: { id: string; cur: string; setCur: (v: string) => void; label: string; count: number; tone?: string }) {
  const active = cur === id
  return (
    <button onClick={() => setCur(id)} style={{ padding: '8px 14px', border: 0, borderRadius: 7, background: active ? 'var(--brand-bg-soft)' : 'transparent', font: '600 13px/1 var(--font)', color: active ? 'var(--brand-text)' : 'var(--brand-text-soft)', display: 'flex', gap: 8, alignItems: 'center' }}>
      {label}
      <span className={`chip ${tone === 'red' ? 'chip--red' : 'chip--outline'}`} style={{ height: 18, fontSize: 10, padding: '0 6px' }}>{count}</span>
    </button>
  )
}

function fmtAt(iso: string): string {
  return fmtIST(iso)
}

function scopeBadge(r: RoutingRuleRow): string {
  const parts: string[] = []
  if (r.voc_subcategory) parts.push(r.voc_subcategory)
  if (r.city) parts.push(r.city)
  if (r.channel) parts.push(r.channel)
  return parts.length ? parts.join(' · ') : 'global'
}

export function S10Admin({ initialTab }: { initialTab?: 'rules' | 'unmatched' | 'notifications' } = {}) {
  // Initial tab honors the deep-link suffix (#s10:notifications from the bell)
  // when present; defaults to 'rules' otherwise.
  const [tab, setTab] = useState<string>(initialTab ?? 'rules')
  // If the deep-link changes while S10Admin is already mounted (user is on
  // #s10 then clicks the bell → #s10:notifications), the parent re-renders
  // with a new initialTab prop but useState only honors mount-time values.
  // This effect catches that case. Hashchange-from-undefined → null is
  // ignored so manual tab clicks aren't fought.
  useEffect(() => {
    if (initialTab) setTab(initialTab)
  }, [initialTab])
  const [rules, setRules] = useState<RoutingRuleRow[] | null>(null)
  const [unmatched, setUnmatched] = useState<UnmatchedEventRow[] | null>(null)
  const [notifications, setNotifications] = useState<NotificationLogRow[] | null>(null)
  const [loading, setLoading] = useState({ rules: true, unmatched: true, notifications: true })
  const [errors, setErrors] = useState<{ rules: string | null; unmatched: string | null; notifications: string | null }>({ rules: null, unmatched: null, notifications: null })
  const [retryToken, setRetryToken] = useState(0)

  useEffect(() => {
    const ctrl = new AbortController()
    setLoading({ rules: true, unmatched: true, notifications: true })
    setErrors({ rules: null, unmatched: null, notifications: null })

    apiFetch<RoutingRulesResp>('/voc-complaints/v1/routing/rules?active=true', ctrl.signal)
      .then(r => setRules(r.rules))
      .catch(e => { if (e.name !== 'AbortError') { setRules(null); setErrors(prev => ({ ...prev, rules: String(e?.message ?? e) })) } })
      .finally(() => setLoading(prev => ({ ...prev, rules: false })))

    apiFetch<UnmatchedResp>('/voc-complaints/v1/routing/unmatched', ctrl.signal)
      .then(r => setUnmatched(r.events))
      .catch(e => { if (e.name !== 'AbortError') { setUnmatched(null); setErrors(prev => ({ ...prev, unmatched: String(e?.message ?? e) })) } })
      .finally(() => setLoading(prev => ({ ...prev, unmatched: false })))

    apiFetch<NotificationsResp>('/voc-complaints/v1/routing/notifications', ctrl.signal)
      .then(r => setNotifications(r.notifications))
      .catch(e => { if (e.name !== 'AbortError') { setNotifications(null); setErrors(prev => ({ ...prev, notifications: String(e?.message ?? e) })) } })
      .finally(() => setLoading(prev => ({ ...prev, notifications: false })))

    return () => ctrl.abort()
  }, [retryToken])

  const retry = () => setRetryToken(t => t + 1)

  return (
    <AppShell active="admin" dense>
      <div style={{ padding: '20px 24px 40px' }}>
        <div className="hstack" style={{ marginBottom: 16, gap: 10 }}>
          <h1 className="ty-display" style={{ fontSize: 24, margin: 0 }}>Admin · routing</h1>
          <span className="ty-caption">M20 stakeholder routing</span>
          <div className="spacer" />
          <button className="btn btn--ghost btn--sm" onClick={retry}><Icon name="refresh-cw" size={13} /> Refresh</button>
        </div>

        <div style={{ display: 'flex', gap: 4, padding: 4, background: '#fff', border: '1px solid var(--brand-border)', borderRadius: 10, marginBottom: 16, width: 'fit-content' }}>
          <AdminTab id="rules"         cur={tab} setCur={setTab} label="Rules"         count={rules?.length ?? 0} />
          <AdminTab id="unmatched"     cur={tab} setCur={setTab} label="Unmatched"     count={unmatched?.length ?? 0} tone="red" />
          <AdminTab id="notifications" cur={tab} setCur={setTab} label="Notifications" count={notifications?.length ?? 0} />
        </div>

        {tab === 'rules' && (
          <div>
            {errors.rules && (
              <div style={{ marginBottom: 12 }}>
                <ErrorBanner size="full" message="Could not load routing rules" detail={errors.rules} onRetry={retry} />
              </div>
            )}
            <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
              <TableHeader cols={[['Rule', 80], ['Event', 140], ['Category', 180], ['Scope', null], ['Recipients', 240], ['Priority', 80], ['Active since', 140]]} />
              {loading.rules ? (
                <div style={{ padding: 18 }}><SkeletonRows count={5} height={48} /></div>
              ) : rules && rules.length > 0 ? rules.map(r => (
                <div key={r.rule_id} style={{ display: 'grid', gridTemplateColumns: '80px 140px 180px 1fr 240px 80px 140px', gap: 12, alignItems: 'center', padding: '12px 18px', borderTop: '1px solid var(--brand-border-soft)' }}>
                  <span className="ty-mono tnum" style={{ font: '600 12px var(--font-mono)' }}>R-{r.rule_id}</span>
                  <span className="ty-caption">{r.event_type}</span>
                  <span className="ty-body">{r.voc_category ?? <em style={{ color: 'var(--brand-text-disabled)' }}>any</em>}</span>
                  <span className="chip chip--outline">{scopeBadge(r)}</span>
                  <span className="ty-caption" style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {(r.recipient_emails ?? []).join(', ') || '—'}
                  </span>
                  <span className="ty-caption tnum">P{r.priority}</span>
                  <span className="ty-caption tnum">{fmtAt(r.inserted_at)}</span>
                </div>
              )) : !errors.rules && (
                <div style={{ padding: 32 }}>
                  <EmptyState icon="settings" title="No active routing rules" hint="Create rules so M20 can route events to the right stakeholders." size="compact" />
                </div>
              )}
            </div>
          </div>
        )}

        {tab === 'unmatched' && (
          <div>
            {errors.unmatched && (
              <div style={{ marginBottom: 12 }}>
                <ErrorBanner size="full" message="Could not load unmatched events" detail={errors.unmatched} onRetry={retry} />
              </div>
            )}
            <div style={{ padding: '10px 14px', background: 'var(--brand-orange-15)', borderRadius: 8, display: 'flex', gap: 8, alignItems: 'center', marginBottom: 12 }}>
              <Icon name="alert-triangle" size={14} style={{ color: 'var(--brand-orange)' }} />
              <span className="ty-caption">These events landed without a matching routing rule. Add a rule to cover the gap.</span>
            </div>
            <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
              <TableHeader cols={[['ID', 80], ['When', 130], ['Case', 100], ['Event', 140], ['Category', 180], ['Scope', null]]} />
              {loading.unmatched ? (
                <div style={{ padding: 18 }}><SkeletonRows count={4} height={48} /></div>
              ) : unmatched && unmatched.length > 0 ? unmatched.map(u => (
                <div key={u.unmatched_event_id} style={{ display: 'grid', gridTemplateColumns: '80px 130px 100px 140px 180px 1fr', gap: 12, alignItems: 'center', padding: '12px 18px', borderTop: '1px solid var(--brand-border-soft)' }}>
                  <span className="ty-mono tnum" style={{ font: '600 12px var(--font-mono)' }}>U-{u.unmatched_event_id}</span>
                  <span className="ty-caption tnum">{fmtAt(u.inserted_at)}</span>
                  <span className="ty-mono tnum" style={{ font: '600 12px var(--font-mono)' }}>{u.voc_case_id ? `#${u.voc_case_id}` : '—'}</span>
                  <span className="ty-caption">{u.event_type}</span>
                  <span className="ty-body">{u.voc_category ?? <em style={{ color: 'var(--brand-text-disabled)' }}>—</em>}</span>
                  <span className="chip chip--outline">{[u.voc_subcategory, u.city, u.channel].filter(Boolean).join(' · ') || 'global'}</span>
                </div>
              )) : !errors.unmatched && (
                <div style={{ padding: 32 }}>
                  <EmptyState icon="check-circle" title="No unmatched events" hint="Every event in scope is matching a routing rule right now." size="compact" />
                </div>
              )}
            </div>
          </div>
        )}

        {tab === 'notifications' && (
          <div>
            {errors.notifications && (
              <div style={{ marginBottom: 12 }}>
                <ErrorBanner size="full" message="Could not load notifications" detail={errors.notifications} onRetry={retry} />
              </div>
            )}
            <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
              <TableHeader cols={[['When', 130], ['Case', 100], ['Event', 140], ['Recipients', null], ['Status', 110]]} />
              {loading.notifications ? (
                <div style={{ padding: 18 }}><SkeletonRows count={6} height={48} /></div>
              ) : notifications && notifications.length > 0 ? notifications.map((n, i) => (
                <div key={n.notification_log_id} style={{ display: 'grid', gridTemplateColumns: '130px 100px 140px 1fr 110px', gap: 12, alignItems: 'center', padding: '12px 18px', borderTop: i ? '1px solid var(--brand-border-soft)' : 'none' }}>
                  <span className="ty-caption tnum">{fmtAt(n.inserted_at)}</span>
                  <span className="ty-mono tnum" style={{ font: '600 12px var(--font-mono)' }}>{n.voc_case_id ? `#${n.voc_case_id}` : '—'}</span>
                  <span className="ty-caption">{n.event_type}</span>
                  <span className="ty-body" style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{(n.recipient_emails ?? []).join(', ')}</span>
                  <span className={`chip ${n.status === 'delivered' ? 'chip--green' : n.status === 'failed' ? 'chip--red' : 'chip--amber'}`} style={{ justifySelf: 'end' }}>{n.status}</span>
                </div>
              )) : !errors.notifications && (
                <div style={{ padding: 32 }}>
                  <EmptyState icon="bell" title="No notifications dispatched" size="compact" />
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </AppShell>
  )
}

/* ══════════════════════════════════════════════════
   S9 Metrics (inline — lighter than S9Dashboard)
══════════════════════════════════════════════════ */

function SegmentTable({ title, subtitle, data, icon }: { title: string; subtitle: string; data: typeof SEGMENTS.hub; icon: string }) {
  const max = Math.max(...data.map(d => d.value))
  return (
    <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
      <div style={{ padding: '14px 18px', display: 'flex', alignItems: 'center', gap: 8, borderBottom: '1px solid var(--brand-border-soft)' }}>
        <Icon name={icon} size={15} style={{ color: 'var(--brand-text-muted)' }} />
        <div><h3 className="ty-h3">{title}</h3><div className="ty-caption">{subtitle}</div></div>
      </div>
      {data.map((d, i) => (
        <div key={i} style={{ padding: '12px 18px', display: 'grid', gridTemplateColumns: '160px 1fr 60px 50px', gap: 12, alignItems: 'center', borderTop: i ? '1px solid var(--brand-border-soft)' : 'none' }}>
          <span className="ty-body" style={{ fontWeight: 500 }}>{d.label}</span>
          <div style={{ height: 8, background: 'var(--brand-bg-soft)', borderRadius: 999, overflow: 'hidden' }}>
            <div style={{ height: '100%', width: `${(d.value / max) * 100}%`, background: 'var(--brand-orange)', borderRadius: 999 }} />
          </div>
          <span className="ty-mono tnum" style={{ font: '600 13px var(--font-mono)', textAlign: 'right' }}>{d.value}</span>
          <span className="ty-caption tnum" style={{ textAlign: 'right' }}>{d.pct}%</span>
        </div>
      ))}
    </div>
  )
}

export function S9Metrics() {
  const [win, setWin] = useState('daily')
  return (
    <AppShell active="metrics" dense>
      <div style={{ padding: '20px 24px 40px' }}>
        <div className="hstack" style={{ marginBottom: 16, gap: 10 }}>
          <h1 className="ty-display" style={{ fontSize: 24, margin: 0 }}>Metrics</h1>
          <span className="ty-caption">last refresh 3 min ago · M28 rollups</span>
          <div className="spacer" />
          <div style={{ display: 'flex', gap: 2, padding: 3, background: 'var(--brand-bg)', border: '1px solid var(--brand-border)', borderRadius: 8 }}>
            {[{ id: 'daily', l: 'Daily' }, { id: 'weekly', l: 'Weekly' }, { id: 'monthly', l: 'Monthly' }].map(o => (
              <button key={o.id} onClick={() => setWin(o.id)} style={{ padding: '5px 12px', border: 0, borderRadius: 5, background: win === o.id ? 'var(--brand-orange-15)' : 'transparent', color: win === o.id ? 'var(--brand-orange-deep)' : 'var(--brand-text-soft)', font: '600 12px var(--font)' }}>{o.l}</button>
            ))}
          </div>
          <button className="btn btn--ghost btn--sm"><Icon name="map-pin" size={13} /> Hub · all</button>
          <button className="btn btn--ghost btn--sm"><Icon name="filter" size={13} /> Category</button>
          <button className="btn btn--ghost btn--sm"><Icon name="download" size={13} /> Export CSV</button>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 12, marginBottom: 18 }}>
          <KpiCard label="Volume · 30d"      value={METRICS.volume.value.toLocaleString()} delta={METRICS.volume.delta} sparkline={METRICS.volume.sparkline} icon="bar-chart-3"  color="var(--brand-orange)" />
          <KpiCard label="Avg NPS · 30d"     value={METRICS.nps.value}                     delta={METRICS.nps.delta}    sparkline={METRICS.nps.sparkline}    icon="line-chart"   color="var(--brand-green)" />
          <KpiCard label="CAPA closure · 30d" value={METRICS.capa.value} unit="%"          delta={METRICS.capa.delta}   sparkline={METRICS.capa.sparkline}   icon="check-circle" color="var(--brand-green)" />
          <KpiCard label="DPMO numerator"    value={METRICS.dpmo.value}                     delta={METRICS.dpmo.delta}   sparkline={METRICS.dpmo.sparkline}   icon="activity"     color="var(--sla-red)" />
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <SegmentTable title="By hub"      subtitle="cases per hub · 30d"          data={SEGMENTS.hub}      icon="map-pin" />
          <SegmentTable title="By category" subtitle="cases per VoC category · 30d" data={SEGMENTS.category} icon="layers" />
        </div>
      </div>
    </AppShell>
  )
}

/* ══════════════════════════════════════════════════
   S11 — Similar cases cluster
══════════════════════════════════════════════════ */

export function S11Similar() {
  // M23 similar-cases is K-NN anchored on a specific case (not a freestanding
  // cluster page). Real surface: open a case → §11 "Similar cases" panel
  // calls /v1/intel/similar-cases/{voc_case_id}. Standalone cluster index
  // ships with M23 v1.1. Until then, render empty-state instead of fixture.
  return (
    <AppShell active="intel" dense>
      <div style={{ padding: '20px 24px 40px', maxWidth: 960, margin: '0 auto' }}>
        <div className="hstack" style={{ marginBottom: 18, gap: 10 }}>
          <Icon name="layers" size={18} style={{ color: 'var(--brand-text-muted)' }} />
          <h1 className="ty-display" style={{ fontSize: 24, margin: 0 }}>Similar cases</h1>
          <span className="chip chip--outline">M23</span>
        </div>
        <EmptyState
          icon="layers"
          title="Open a case to see its similar cases"
          hint="M23 incident-intelligence is K-NN anchored on a specific case (pgvector cosine over case_embedding). Open any case from the kanban → the §similar panel will list the 5 nearest cases. The standalone cluster index ships in M23 v1.1."
        />
      </div>
    </AppShell>
  )
}
