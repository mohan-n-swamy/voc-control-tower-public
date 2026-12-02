import { useState, useMemo, useEffect } from 'react'
import { Icon } from '../components/Icon'
import { AppShell } from '../components/AppShell'
import {
  WBR_MONTHS, computeCurrentISOWeek, buildWBRWeekLabels,
  type WBRMetric, type SummaryKpi,
  type DpmoMatrixShape, type HeatmapShape,
  type MbrChannelDpmoRow, type MbrTopSubcatRow, type MbrTopByCityRow,
  type MbrDonutSlice, type MbrKpiRow,
} from '../data/dashboardData'
import { apiFetch } from '../api/client'
import { ErrorBanner, EmptyState, Skeleton } from '../components/UXStates'
import type {
  TopCatsResponse, TopSubsResponse, CatChannelMatrixResponse, SubcatWeekHeatmapResponse,
  MbrKpiRowResponse, MbrDashboardResponse, TatResponse, WBRGridResponse,
  TrainingWBRResponse,
} from '../api/types'

const VOC_BASE = '/voc-complaints/v1/metrics'

interface S9LiveData {
  summaryKpis: SummaryKpi[]
  dpmoMatrix:  DpmoMatrixShape | null
  subcatHeatmap: HeatmapShape | null
  wbrGrid: WBRMetric[]
  loading: boolean
  error: string | null
  retry: () => void
}

/* ── Data transforms ── */

function fmtWeekLabel(iso: string): string {
  // "2026-03-30" → "30Mar"
  const dt = new Date(iso + 'T00:00:00')
  const day = dt.getUTCDate().toString().padStart(2, '0')
  const mon = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][dt.getUTCMonth()]
  return `${day}${mon}`
}

function transformMatrix(resp: CatChannelMatrixResponse): DpmoMatrixShape {
  const byChanCat = resp.matrix ?? {}
  const rows = resp.channels.map(ch => {
    const catVals = resp.categories.map(cat => {
      const cell = byChanCat[ch]?.[cat]
      return cell?.ratio != null ? cell.ratio * 1_000_000 : 0
    })
    const overallVal = catVals.reduce((s, v) => s + v, 0)
    return { channel: ch, vals: [...catVals, overallVal], overall: ch.toLowerCase() === 'overall' }
  })
  return { categories: resp.categories, rows }
}

function transformHeatmap(resp: SubcatWeekHeatmapResponse): HeatmapShape {
  const weekSet = [...new Set(resp.cells.map(c => c.week_start_ist))].sort()
  const weeks = weekSet.map(fmtWeekLabel)
  const rows = resp.subcategories.map(subcat => ({
    subcat,
    vals: weekSet.map(w => {
      const cell = resp.cells.find(c => c.voc_subcategory === subcat && c.week_start_ist === w)
      return cell?.ratio != null ? cell.ratio * 1_000_000 : 0
    }),
  }))
  return { weeks, rows }
}

function _lastNonNull(arr: (number | null)[] | undefined): number | null {
  if (!arr || !arr.length) return null
  for (let i = arr.length - 1; i >= 0; i--) {
    const v = arr[i]
    if (v != null && !Number.isNaN(v)) return v
  }
  return null
}

function buildSummaryKpis(
  topCats: TopCatsResponse | null,
  topSubs: TopSubsResponse | null,
  grid: WBRGridResponse | null,
): SummaryKpi[] {
  // Pull NPS Weekly + DPMO This Week from the wbr-grid metrics[] array.
  // Match by metric.name — backend canon: 'NPS' + 'Company Overall DPMO'.
  // weeks[last] = most recent week (IST-anchored trailing window).
  const npsMetric = grid?.metrics.find(m => m.name === 'NPS') ?? null
  const dpmoMetric = grid?.metrics.find(m => m.name === 'Company Overall DPMO') ?? null

  const npsLast = _lastNonNull(npsMetric?.weeks)
  const dpmoLast = _lastNonNull(dpmoMetric?.weeks)

  return [
    {
      label: 'NPS Weekly',
      value: npsLast != null ? npsLast.toFixed(1) : null,
    },
    {
      label: 'DPMO This Week',
      value: dpmoLast != null ? Math.round(dpmoLast).toLocaleString() : null,
    },
    {
      label: 'Top 3 Categories',
      value: null,
      items: topCats?.rows.length
        ? topCats.rows.slice(0, 3).map(r => `${r.voc_category} · ${r.complaint_count.toLocaleString()} cases`)
        : undefined,
    },
    {
      label: 'Top 3 Sub-categories',
      value: null,
      items: topSubs?.rows.length
        ? topSubs.rows.slice(0, 3).map(r => `${r.voc_subcategory} · ${r.complaint_count.toLocaleString()} cases`)
        : undefined,
    },
  ]
}

/* ── Hook: fetch S9 WBR live data ── */

function buildGridFromTat(tat: TatResponse | null): WBRMetric[] {
  if (!tat?.rows.length) return []
  const tatWeeks = tat.rows.slice(0, 6).map(r => r.p50_hours ?? 0)
  return [
    {
      name: 'TAT (avg hours)', owner: 'Ops', target: '<6',
      rag_dir: 'low', green: 6, amber: 8,
      weeks: tatWeeks, months: [],
    },
  ]
}

function buildWBRGrid(grid: WBRGridResponse | null, tatFallback: TatResponse | null): WBRMetric[] {
  if (!grid?.metrics.length) return buildGridFromTat(tatFallback)
  // B21 frontend defense: TAT row in wbr-grid is currently all-zero even when
  // /metrics/tat returns real numbers (backend join gap). Pre-compute the
  // tat-from-standalone slice; merge at-index when the grid's TAT metric is
  // all-zero. weeks[0] = oldest, weeks[-1] = newest in both surfaces — verified
  // 2026-05-17 against /v1/metrics/tat?weeks=6 + /v1/metrics/wbr-grid.
  // TODO: remove once backend wbr-grid joins TAT correctly.
  const tatWeeksMerge: number[] = tatFallback?.rows?.length
    ? tatFallback.rows.slice(0, 6).map(r => r.p50_hours ?? 0)
    : []

  return grid.metrics
    .filter(m => m.live && (m.weeks.some(v => v != null) || m.months.some(v => v != null)))
    .map(m => {
      const weeks = m.weeks.map(v => v ?? 0)
      const isTat = m.name === 'TAT (avg hours)' || m.name.toLowerCase().startsWith('tat')
      const allZero = weeks.every(v => v === 0)
      const finalWeeks =
        isTat && allZero && tatWeeksMerge.length
          // merge AT INDEX — tatWeeksMerge length may be < weeks.length; pad
          // remaining slots with the existing 0 so we never lose column count.
          ? weeks.map((v, i) => (i < tatWeeksMerge.length ? tatWeeksMerge[i] : v))
          : weeks
      return {
        name: m.name,
        owner: m.owner,
        target: m.target,
        rag_dir: m.rag_dir,
        green: m.green ?? 0,
        amber: m.amber ?? 0,
        weeks: finalWeeks,
        months: m.months.map(v => v ?? 0),
      }
    })
}

function useS9WBRData(weekOffset: number): S9LiveData {
  const [summaryKpis, setSummaryKpis] = useState<SummaryKpi[]>([])
  const [dpmoMatrix, setDpmoMatrix] = useState<DpmoMatrixShape | null>(null)
  const [subcatHeatmap, setSubcatHeatmap] = useState<HeatmapShape | null>(null)
  const [wbrGrid, setWbrGrid] = useState<WBRMetric[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [retryToken, setRetryToken] = useState(0)

  useEffect(() => {
    const ctrl = new AbortController()
    setLoading(true)
    setError(null)
    // wbr-summary-top-* endpoints accept week_offset (IST-anchored, ≤0).
    // dpmo / tat / wbr-grid endpoints don't yet accept week_offset — they
    // serve their natural trailing window. Passing it where supported
    // makes the stepper drive what it can; v1.1 widens backend support.
    const wo = Math.min(0, weekOffset)
    Promise.all([
      // 2026-05-17 — pass weeks=6 so Summary KPI cards aggregate over the
      // same trailing window the rest of the dashboard visualises. Fresh
      // weeks often have zero classified categories yet (M16 just shipped),
      // which made these cards look broken instead of honest.
      apiFetch<TopCatsResponse>(`${VOC_BASE}/wbr-summary-top-cats?week_offset=${wo}&weeks=6`, ctrl.signal),
      apiFetch<TopSubsResponse>(`${VOC_BASE}/wbr-summary-top-subs?week_offset=${wo}&weeks=6`, ctrl.signal),
      apiFetch<CatChannelMatrixResponse>(`${VOC_BASE}/dpmo-cat-channel-matrix`, ctrl.signal),
      apiFetch<SubcatWeekHeatmapResponse>(`${VOC_BASE}/dpmo-subcat-week-heatmap`, ctrl.signal),
      apiFetch<TatResponse>(`${VOC_BASE}/tat?weeks=6`, ctrl.signal),
      apiFetch<WBRGridResponse>(`${VOC_BASE}/wbr-grid?weeks=6&months=12`, ctrl.signal),
    ])
      .then(([cats, subs, matrix, heatmap, tat, grid]) => {
        setSummaryKpis(buildSummaryKpis(cats, subs, grid))
        setDpmoMatrix(transformMatrix(matrix))
        setSubcatHeatmap(transformHeatmap(heatmap))
        setWbrGrid(buildWBRGrid(grid, tat))
        setLoading(false)
      })
      .catch(e => {
        if (e.name === 'AbortError') return
        // Surface failure via banner; do NOT fall back to fixture.
        setSummaryKpis([])
        setDpmoMatrix(null)
        setSubcatHeatmap(null)
        setWbrGrid([])
        setError(String(e?.message ?? e))
        setLoading(false)
      })
    return () => ctrl.abort()
  }, [retryToken, weekOffset])

  return {
    summaryKpis, dpmoMatrix, subcatHeatmap, wbrGrid,
    loading, error,
    retry: () => setRetryToken(t => t + 1),
  }
}

/* ── MBR hook ── */

interface MbrLiveData {
  kpis: MbrKpiRow[]
  channelDpmo: MbrChannelDpmoRow[]
  top10: MbrTopSubcatRow[]
  topByCity: MbrTopByCityRow[]
  donut: MbrDonutSlice[]
  channelDist: { ch: string; count: number }[]
  loading: boolean
  error: string | null
  retry: () => void
}

interface MbrFilters {
  date_from?: string  // ISO date 'YYYY-MM-DD'
  date_to?: string
  channel?: string
  city?: string
  voc_category?: string
}

function useMbrData(filters: MbrFilters): MbrLiveData {
  const [kpis, setKpis] = useState<MbrKpiRow[]>([])
  const [channelDpmo, setChannelDpmo] = useState<MbrChannelDpmoRow[]>([])
  const [top10, setTop10] = useState<MbrTopSubcatRow[]>([])
  const [topByCity, setTopByCity] = useState<MbrTopByCityRow[]>([])
  const [donut, setDonut] = useState<MbrDonutSlice[]>([])
  const [channelDist, setChannelDist] = useState<{ ch: string; count: number }[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [retryToken, setRetryToken] = useState(0)

  // Build query string from filters — empty filters omitted so the backend
  // falls back to month_offset=0 (current IST month) when nothing's set.
  const params = new URLSearchParams()
  if (filters.date_from && filters.date_to) {
    params.set('from', filters.date_from)
    params.set('to', filters.date_to)
  }
  if (filters.channel) params.set('channel', filters.channel)
  if (filters.city) params.set('city', filters.city)
  if (filters.voc_category) params.set('category', filters.voc_category)
  const qs = params.toString()
  const suffix = qs ? `?${qs}` : ''

  useEffect(() => {
    const ctrl = new AbortController()
    setLoading(true)
    setError(null)
    const base = '/voc-complaints/v1/metrics'
    Promise.all([
      apiFetch<MbrKpiRowResponse>(`${base}/mbr/kpi-row${suffix}`, ctrl.signal),
      apiFetch<MbrDashboardResponse>(`${base}/mbr/dashboard${suffix}`, ctrl.signal),
    ])
      .then(([kpi, dash]) => {
        const kpiRows: MbrKpiRow[] = [
          { label: 'Total complaints',  value: kpi.total_complaints.toLocaleString(),       delta: 0 },
          { label: 'Avg DPMO',          value: kpi.overall_dpmo != null ? +kpi.overall_dpmo.toFixed(1) : '—', delta: 0 },
          { label: 'CAPA closure',      value: '—',                                          delta: 0 },
          { label: 'Avg NPS',           value: kpi.avg_nps != null ? +kpi.avg_nps.toFixed(1) : '—',            delta: 0 },
          { label: 'Painful prick /1K', value: '—',                                          delta: 0 },
        ]

        const DPMO_COLORS: Record<string, string> = {
          'Sample Collection': 'var(--brand-orange)', 'Lab Excellence': 'var(--brand-orange-130)',
          'Customer Support': 'var(--brand-orange-50)', 'Logistics': 'var(--brand-green)',
          'Booking': 'var(--brand-green-130)', 'Medical': 'var(--brand-grey-50)',
        }
        const chDpmo: MbrChannelDpmoRow[] = dash.dpmo_by_category
          ? Object.entries(dash.dpmo_by_category)
              .filter(([, v]) => v != null)
              .slice(0, 6)
              .map(([cat, dpmo]) => ({
                ch: cat,
                val: +(dpmo! * 1_000_000).toFixed(1),
                color: DPMO_COLORS[cat] ?? 'var(--brand-text)',
              }))
          : []

        const t10: MbrTopSubcatRow[] = dash.top10_subcats
          ? dash.top10_subcats.slice(0, 10).map(r => ({
              name: r.name, count: r.count,
              mom: r.mom_pct ?? 0, share: r.share ?? 0,
            }))
          : []

        const tCity: MbrTopByCityRow[] = dash.top_issue_by_city
          ? Object.entries(dash.top_issue_by_city).slice(0, 5).map(([city, v]) => ({
              city, subcat: v.subcat, count: v.count,
            }))
          : []

        const donutColors = ['var(--brand-orange)', 'var(--brand-orange-130)', 'var(--brand-orange-50)', 'var(--brand-green)', 'var(--brand-green-130)', 'var(--brand-grey-50)', 'var(--brand-grey)', 'var(--brand-border)']
        const dSlices: MbrDonutSlice[] = dash.by_category
          ? Object.entries(dash.by_category).map(([name, count], i) => ({
              name, count, color: donutColors[i % donutColors.length],
            }))
          : []

        const chDist = dash.by_channel
          ? Object.entries(dash.by_channel)
              .sort(([, a], [, b]) => b - a)
              .map(([ch, count]) => ({ ch, count }))
          : []

        setKpis(kpiRows)
        setChannelDpmo(chDpmo)
        setTop10(t10)
        setTopByCity(tCity)
        setDonut(dSlices)
        setChannelDist(chDist)
        setLoading(false)
      })
      .catch(e => {
        if (e.name === 'AbortError') return
        setKpis([]); setChannelDpmo([]); setTop10([]); setTopByCity([]); setDonut([]); setChannelDist([])
        setError(String(e?.message ?? e))
        setLoading(false)
      })
    return () => ctrl.abort()
  }, [retryToken, suffix])

  return {
    kpis, channelDpmo, top10, topByCity, donut, channelDist,
    loading, error,
    retry: () => setRetryToken(t => t + 1),
  }
}

/* ── Helpers ── */

function ragColor(value: number, green: number, amber: number, dir: 'low' | 'high' = 'low'): string {
  if (dir === 'low') {
    if (value <= green) return 'var(--brand-green)'
    if (value <= amber) return 'var(--brand-orange)'
    return 'var(--sla-red)'
  } else {
    if (value >= green) return 'var(--brand-green)'
    if (value >= amber) return 'var(--brand-orange)'
    return 'var(--sla-red)'
  }
}

function fmtNum(v: number | string): string {
  if (typeof v !== 'number') return String(v)
  if (v >= 1000) return v.toLocaleString()
  if (Number.isInteger(v)) return String(v)
  return v.toFixed(1)
}

/* ── Line chart ── */

interface BarGroupProps {
  data: number[]
  labels: string[]
  target?: number | null
  rag_dir?: 'low' | 'high'
  green?: number
  amber?: number
  height?: number
  accent?: string
}

function BarGroup({ data, labels, target, rag_dir = 'low', green, amber, height = 140, accent }: BarGroupProps) {
  const max = Math.max(...data, target ?? 0) * 1.15
  const min = Math.min(...data, target ?? Infinity) * 0.88
  const yMin = Math.max(0, min)
  const range = max - yMin || 1

  const W = 100
  const stepX = data.length > 1 ? W / (data.length - 1) : 0
  const points = data.map((v, i) => ({ x: i * stepX, y: ((max - v) / range) * 100, v }))

  const linePath = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x.toFixed(2)} ${p.y.toFixed(2)}`).join(' ')
  const areaPath = `${linePath} L${points[points.length - 1].x.toFixed(2)} 100 L0 100 Z`

  const last = data[data.length - 1]
  const color = (green != null && amber != null)
    ? ragColor(last, green, amber, rag_dir)
    : (accent ?? 'var(--brand-orange)')

  const targetY = target != null ? ((max - target) / range) * 100 : null
  const gid = useMemo(() => 'g' + Math.random().toString(36).slice(2, 9), [])

  const skip = data.length <= 6 ? 1 : data.length <= 9 ? 2 : 3
  const showLabel = (i: number) => i === 0 || i === points.length - 1 || i % skip === 0
  const showXLabel = (i: number) => i === 0 || i === labels.length - 1 || i % skip === 0

  const topBand = 18
  const bottomBand = 16
  const chartH = height - topBand - bottomBand

  return (
    <div style={{ position: 'relative', height, width: '100%' }}>
      <div style={{ position: 'absolute', top: topBand, left: 0, right: 0, height: chartH }}>
        <svg viewBox={`0 0 ${W} 100`} preserveAspectRatio="none" width="100%" height="100%"
          style={{ display: 'block', overflow: 'visible', position: 'absolute', inset: 0 }}>
          <defs>
            <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={color} stopOpacity="0.18" />
              <stop offset="100%" stopColor={color} stopOpacity="0" />
            </linearGradient>
          </defs>
          {targetY != null && (
            <line x1="0" y1={targetY} x2={W} y2={targetY}
              stroke="var(--brand-orange)" strokeWidth="0.4" strokeDasharray="1.5 1.5" vectorEffect="non-scaling-stroke" />
          )}
          <path d={areaPath} fill={`url(#${gid})`} />
          <path d={linePath} fill="none" stroke={color} strokeWidth="1.6"
            strokeLinecap="round" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
          {points.map((p, i) => {
            const isLast = i === points.length - 1
            return (
              <circle key={i} cx={p.x} cy={p.y} r={isLast ? 2.4 : 1.6}
                fill={isLast ? color : '#fff'} stroke={color}
                strokeWidth={isLast ? 0 : 1.2} vectorEffect="non-scaling-stroke" />
            )
          })}
        </svg>
        {points.map((p, i) => {
          if (!showLabel(i)) return null
          const isLast = i === points.length - 1
          let xAnchor = 'translate(-50%, -100%)'
          if (i === 0) xAnchor = 'translate(0, -100%)'
          else if (i === points.length - 1) xAnchor = 'translate(-100%, -100%)'
          return (
            <div key={`lbl${i}`} style={{
              position: 'absolute', left: `${p.x}%`, top: `${p.y}%`,
              transform: `${xAnchor} translateY(-7px)`,
              font: isLast ? '700 11px var(--font-mono)' : '600 10px var(--font-mono)',
              color: isLast ? color : 'var(--brand-text-muted)',
              background: '#fff', padding: '1px 4px', borderRadius: 3,
              whiteSpace: 'nowrap', pointerEvents: 'none', lineHeight: 1,
            }}>
              {fmtNum(p.v)}
            </div>
          )
        })}
        {target != null && targetY != null && (
          <div style={{
            position: 'absolute', right: 0, top: `${targetY}%`, transform: 'translateY(-50%)',
            font: '600 9px/1 var(--font-mono)', color: 'var(--brand-orange-deep)',
            background: '#fff', padding: '1px 4px', borderRadius: 3,
            pointerEvents: 'none', border: '1px solid var(--brand-orange-30)',
          }}>
            target {target}
          </div>
        )}
      </div>
      <div style={{ position: 'absolute', left: 0, right: 0, bottom: 0, display: 'flex', height: 14 }}>
        {labels.map((l, i) => (
          <div key={i} style={{
            flex: 1, textAlign: 'center',
            font: '500 9px var(--font-mono)',
            color: i === labels.length - 1 ? 'var(--brand-text-muted)' : 'var(--brand-text-disabled)',
            fontWeight: i === labels.length - 1 ? 700 : 500,
            whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis',
          }}>
            {showXLabel(i) ? l : ''}
          </div>
        ))}
      </div>
    </div>
  )
}

/* ── WBR card ── */

function WBRCard({ metric, weekLabels }: { metric: WBRMetric; weekLabels: string[] }) {
  const targetNum = (() => {
    const m = String(metric.target).match(/[\d.]+/)
    return m ? parseFloat(m[0]) : null
  })()
  const lastWeek = metric.weeks[metric.weeks.length - 1]
  const isOnTarget = targetNum
    ? (metric.rag_dir === 'low' ? lastWeek <= targetNum : lastWeek >= targetNum)
    : null

  return (
    <div className="card" style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div className="hstack" style={{ gap: 8 }}>
        <h4 style={{ margin: 0, font: '600 13px/1.3 var(--font)', color: 'var(--brand-text)' }}>{metric.name}</h4>
        {metric.target !== '—' && (
          <span className="chip chip--outline" style={{ height: 18, fontSize: 9, padding: '0 6px' }}>
            target {metric.target}
          </span>
        )}
        <div className="spacer" />
        {isOnTarget != null && (
          <Icon name={isOnTarget ? 'check-circle' : 'alert-octagon'} size={13}
            style={{ color: isOnTarget ? 'var(--brand-green)' : 'var(--sla-red)' }} />
        )}
        <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>{metric.owner}</span>
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14, alignItems: 'stretch' }}>
        <div>
          <div style={{ font: '500 10px var(--font-mono)', color: 'var(--brand-text-soft)', letterSpacing: '.04em', textTransform: 'uppercase', marginBottom: 6 }}>
            Trailing 6 weeks
          </div>
          <BarGroup data={metric.weeks} labels={weekLabels} target={targetNum}
            rag_dir={metric.rag_dir} green={metric.green} amber={metric.amber} height={150} />
        </div>
        <div>
          <div style={{ font: '500 10px var(--font-mono)', color: 'var(--brand-text-soft)', letterSpacing: '.04em', textTransform: 'uppercase', marginBottom: 6 }}>
            Trailing 12 months
          </div>
          <BarGroup data={metric.months} labels={WBR_MONTHS.map(m => m.split("'")[0])}
            target={targetNum} rag_dir={metric.rag_dir} green={metric.green} amber={metric.amber} height={150} />
        </div>
      </div>
    </div>
  )
}

/* ── Summary KPI cards ── */

function SummaryKpiCard({ kpi }: { kpi: SummaryKpi }) {
  return (
    <div className="card" style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div className="ty-micro" style={{ color: 'var(--brand-text-soft)', fontFamily: 'var(--font-mono)', letterSpacing: '.06em' }}>{kpi.label}</div>
      {kpi.value != null ? (
        <div className="hstack" style={{ alignItems: 'baseline', gap: 6 }}>
          <span style={{
            font: '700 26px/1 var(--font)',
            color: kpi.tone === 'green' ? 'var(--brand-green)' : kpi.tone === 'red' ? 'var(--sla-red)' : kpi.tone === 'amber' ? 'var(--brand-orange-deep)' : 'var(--brand-text)',
          }}>{kpi.value}{kpi.unit}</span>
          {kpi.delta != null && (
            <span style={{ font: '600 11px var(--font-mono)', color: kpi.delta > 0 ? 'var(--brand-green)' : 'var(--sla-red)', display: 'inline-flex', alignItems: 'center', gap: 2 }}>
              <Icon name={kpi.delta > 0 ? 'trending-up' : 'trending-down'} size={11} />
              {kpi.delta > 0 ? '+' : ''}{kpi.delta}
            </span>
          )}
          {kpi.target && (
            <span className="ty-caption" style={{ marginLeft: 'auto', color: 'var(--brand-text-disabled)' }}>vs {kpi.target}</span>
          )}
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          {kpi.items?.map((it, i) => (
            <div key={i} className="hstack" style={{ gap: 8 }}>
              <span style={{
                width: 18, height: 18, borderRadius: 4,
                background: i === 0 ? 'var(--brand-orange)' : i === 1 ? 'var(--brand-orange-50)' : 'var(--brand-orange-15)',
                color: i < 2 ? '#fff' : 'var(--brand-orange-deep)',
                display: 'grid', placeItems: 'center',
                font: '700 10px/1 var(--font-mono)',
              }}>{i + 1}</span>
              <span className="ty-body" style={{ fontWeight: 500, fontSize: 12 }}>{it}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

/* ── Dashboard topbar ── */

function DashboardTopbar() {
  const base = import.meta.env.BASE_URL
  return (
    <div style={{
      height: 60, padding: '0 22px', background: '#0A0A0F', color: '#E8ECF1',
      display: 'flex', alignItems: 'center', gap: 16,
      borderBottom: '1px solid #1F2128',
    }}>
      <div className="hstack" style={{ gap: 10 }}>
        <img src={`${base}assets/emblem-brand.png`} alt="NorthstarOps" style={{ width: 28, height: 28 }} />
        <div>
          <div style={{ font: '700 14px/1 var(--font)' }}>
            <span style={{ color: '#F7941D' }}>Company</span>
            <span style={{ color: '#17A578' }}> Health</span>
            <span style={{ color: '#E8ECF1' }}> — VOC Dashboard</span>
          </div>
          <div style={{ font: '500 10px/1.4 var(--font-mono)', color: '#9AA3AE', marginTop: 3, letterSpacing: '.04em' }}>
            Voice of Customer Analytics · Live DPMO Tracking
          </div>
        </div>
      </div>
      <div className="spacer" />
      <div style={{ font: '500 11px/1 var(--font-mono)', color: '#9AA3AE', textAlign: 'right' }}>
        <div><span style={{ color: '#E8ECF1', fontWeight: 600 }}>13,611</span> records</div>
        <div style={{ marginTop: 3 }}>generated 14-May-26 · 06:00 IST</div>
      </div>
    </div>
  )
}

/* ── Tab nav ── */

const TABS = [
  { id: 'voc', label: 'VOC WBR', icon: 'bar-chart-3' },
  { id: 'training', label: 'Training WBR', icon: 'user' },
  { id: 'mbr', label: 'MBR', icon: 'calendar-clock' },
  { id: 'capa', label: 'CAPA', icon: 'list-checks' },
  { id: 'vpp', label: 'VPP Breakdown', icon: 'activity' },
]

function TabNav({ active, setActive }: { active: string; setActive: (t: string) => void }) {
  return (
    <div style={{ display: 'flex', padding: '0 22px', background: '#fff', borderBottom: '1px solid var(--brand-border)', height: 48 }}>
      {TABS.map((t) => {
        const on = active === t.id
        return (
          <button key={t.id} onClick={() => setActive(t.id)} style={{
            height: 48, padding: '0 16px', border: 0, background: 'transparent',
            color: on ? 'var(--brand-text)' : 'var(--brand-text-soft)',
            font: '600 13px/1 var(--font)',
            display: 'inline-flex', alignItems: 'center', gap: 8,
            position: 'relative', cursor: 'pointer',
          }}>
            <Icon name={t.icon} size={14} />
            {t.label}
            {on && <span style={{ position: 'absolute', left: 12, right: 12, bottom: 0, height: 2, background: 'var(--brand-orange)', borderRadius: 1 }} />}
          </button>
        )
      })}
      <div className="spacer" />
      <button className="btn btn--ghost btn--sm" style={{ alignSelf: 'center' }}>
        <Icon name="download" size={13} /> Export CSV
      </button>
    </div>
  )
}

/* ── Week stepper ── */

function WeekStepper({ week, setWeek, max }: { week: number; setWeek: (w: number) => void; max: number }) {
  return (
    <div style={{ height: 44, padding: '0 22px', background: '#fff', borderBottom: '1px solid var(--brand-border-soft)', display: 'flex', alignItems: 'center', gap: 12 }}>
      <Icon name="calendar-clock" size={14} style={{ color: 'var(--brand-text-soft)' }} />
      <span className="ty-caption" style={{ color: 'var(--brand-text-soft)' }}>Week reference</span>
      <div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
        <button onClick={() => setWeek(Math.max(1, week - 1))} className="btn btn--ghost btn--sm" style={{ width: 28, padding: 0, justifyContent: 'center' }}>
          <Icon name="chevron-left" size={13} />
        </button>
        <button onClick={() => setWeek(max)} className="btn btn--ghost btn--sm" style={{ width: 28, padding: 0, justifyContent: 'center' }}>
          <Icon name="rotate-ccw" size={13} />
        </button>
        <button onClick={() => setWeek(Math.min(max, week + 1))} className="btn btn--ghost btn--sm" style={{ width: 28, padding: 0, justifyContent: 'center' }} disabled={week === max}>
          <Icon name="chevron-right" size={13} />
        </button>
      </div>
      <span className="ty-mono" style={{ font: '600 13px var(--font-mono)' }}>
        Week {week} of 2026 · trailing 6 weeks ending {buildWBRWeekLabels(6, week - max)[5]}'26
      </span>
      <div className="spacer" />
      <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>last sync · 06:00 IST · static · refreshes nightly</span>
    </div>
  )
}

/* ── Section divider ── */

function SectionDivider({ title, subtitle }: { title: string; subtitle?: string }) {
  return (
    <div style={{ margin: '8px 0 14px', paddingBottom: 8, borderBottom: '2px solid var(--brand-border)' }}>
      <h2 className="ty-h2" style={{ margin: 0 }}>{title}</h2>
      {subtitle && <div className="ty-caption" style={{ marginTop: 2 }}>{subtitle}</div>}
    </div>
  )
}

/* ── Category × Channel DPMO matrix ── */

function CategoryChannelMatrix({ data }: { data: DpmoMatrixShape }) {
  const { categories, rows } = data
  return (
    <div className="card" style={{ padding: 0, marginBottom: 24, overflow: 'hidden' }}>
      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', font: '500 12px var(--font-mono)' }}>
          <thead>
            <tr>
              <th style={{ padding: '10px 14px', textAlign: 'left', background: 'var(--brand-bg-softer)', borderBottom: '1px solid var(--brand-border)', font: '600 10px/1 var(--font)', color: 'var(--brand-text-soft)', letterSpacing: '.08em', textTransform: 'uppercase' }}>Channel</th>
              {categories.map(c => (
                <th key={c} style={{ padding: '10px 12px', textAlign: 'right', background: 'var(--brand-bg-softer)', borderBottom: '1px solid var(--brand-border)', font: '600 10px/1.2 var(--font)', color: 'var(--brand-text-soft)', letterSpacing: '.04em', whiteSpace: 'nowrap' }}>{c}</th>
              ))}
              <th style={{ padding: '10px 12px', textAlign: 'right', background: 'var(--brand-text)', color: '#fff', borderBottom: '1px solid var(--brand-border)', font: '600 10px/1 var(--font)', letterSpacing: '.08em' }}>OVERALL</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(r => (
              <tr key={r.channel} style={{ background: r.overall ? 'var(--brand-bg-softer)' : 'transparent' }}>
                <td style={{ padding: '10px 14px', font: '700 12px/1 var(--font)', borderTop: '1px solid var(--brand-border-soft)', ...(r.overall ? { background: 'var(--brand-text)', color: '#fff' } : {}) }}>
                  {r.channel}
                </td>
                {r.vals.slice(0, -1).map((v, i) => {
                  const c = ragColor(v, 8, 18, 'low')
                  const bg = v <= 8 ? 'rgba(23,165,120,.10)' : v <= 18 ? 'rgba(247,148,29,.10)' : 'rgba(192,57,43,.10)'
                  return (
                    <td key={i} style={{ padding: '10px 12px', textAlign: 'right', borderTop: '1px solid var(--brand-border-soft)', background: bg, color: c, fontWeight: 600 }}>
                      {v.toFixed(1)}
                    </td>
                  )
                })}
                <td style={{ padding: '10px 12px', textAlign: 'right', background: 'var(--brand-text)', color: '#fff', fontWeight: 700, borderTop: '1px solid var(--brand-border-soft)' }}>
                  {r.vals[r.vals.length - 1].toFixed(1)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

/* ── Subcategory × Week heatmap ── */

function SubcatHeatmap({ data }: { data: HeatmapShape | null }) {
  if (!data || data.rows.length === 0) {
    return (
      <div className="card" style={{ padding: 24, marginBottom: 24 }}>
        <EmptyState icon="grid" title="Subcategory heatmap not collected yet" size="compact" />
      </div>
    )
  }
  const { weeks, rows } = data
  const max = Math.max(...rows.flatMap(r => r.vals))
  return (
    <div className="card" style={{ padding: 0, marginBottom: 24, overflow: 'hidden' }}>
      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', font: '500 12px var(--font-mono)' }}>
          <thead>
            <tr>
              <th style={{ padding: '10px 14px', textAlign: 'left', background: 'var(--brand-bg-softer)', borderBottom: '1px solid var(--brand-border)', font: '600 10px/1 var(--font)', color: 'var(--brand-text-soft)', letterSpacing: '.08em', textTransform: 'uppercase', minWidth: 200 }}>Subcategory</th>
              {weeks.map(w => (
                <th key={w} style={{ padding: '10px 12px', textAlign: 'center', background: 'var(--brand-bg-softer)', borderBottom: '1px solid var(--brand-border)', font: '600 10px/1 var(--font)', color: 'var(--brand-text-soft)', letterSpacing: '.04em' }}>{w}'26</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map(r => (
              <tr key={r.subcat}>
                <td style={{ padding: '10px 14px', borderTop: '1px solid var(--brand-border-soft)', font: '500 12px var(--font)', color: 'var(--brand-text)' }}>{r.subcat}</td>
                {r.vals.map((v, i) => {
                  const intensity = v / max
                  const bg = `rgba(232,67,10,${0.06 + intensity * 0.65})`
                  const fg = intensity > 0.55 ? '#fff' : 'var(--brand-text)'
                  return (
                    <td key={i} style={{ padding: '10px 12px', textAlign: 'center', background: bg, color: fg, borderTop: '1px solid var(--brand-border-soft)', font: '600 12px var(--font-mono)' }}>
                      {v.toFixed(1)}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

/* ── Appendix ── */

function Appendix() {
  // Each row mirrors the actual SQL in src/services/voc_complaints_api/
  // routes_mbr.py + routes_wbr_grid.py — NOT canonical industry formulas.
  // Update both backend AND this table together when units change.
  const rows = [
    { metric: 'DPMO', unit: 'defects per million order-opportunities', aggregation: '(complaint_numerator × 1,000,000) / (orders × 86 opportunities)', source: 'voc_complaints.case + voc_metrics.daily_rollup(orders_count)', notes: '86 = DPMO_OPPORTUNITIES constant. Excludes voc_category in DPMO_EXCLUDE. Window = Mon-Sun.' },
    { metric: 'Avg NPS', unit: '0-5 score', aggregation: 'AVG(nps.response.nps)', source: 'nps.response', notes: 'NPS is on a 0-5 scale (NOT the classic 0-10/promoter-detractor). Green ≥4.0 · Amber ≥3.5.' },
    { metric: 'Painful Prick Rate /1K', unit: 'painful pricks per 1,000 completed orders', aggregation: '(painful_pricks / orders) × 1,000', source: 'nps.response.is_painful + voc_metrics(orders_count)', notes: 'Numerator: nps.response WHERE is_painful=TRUE. Target <2.' },
    { metric: 'Google Ratings > 3 /1K', unit: 'reviews per 1,000 completed orders (NOT a %)', aggregation: '(google_reviews_with_stars>3 / orders) × 1,000', source: 'social.post(media_type=Google Business Reviews) + voc_metrics(orders_count)', notes: 'Per-1K-orders rate, not a percentage. Target ≥15 /1K.' },
    { metric: 'Negative Ratings ≤3 /1K', unit: 'reviews per 1,000 completed orders', aggregation: '(google_reviews_with_stars≤3 / orders) × 1,000', source: 'social.post(media_type=Google Business Reviews) + voc_metrics(orders_count)', notes: 'Per-1K-orders rate. Target <0.5 /1K.' },
    { metric: 'Social Media mentions', unit: 'count per week', aggregation: 'COUNT(social.post) — LinkedIn + Twitter only', source: 'social.post (M14 Konnect ingest)', notes: 'Mentions only; excludes Google/Mobile/iOS store reviews (those are reviews not mentions).' },
    { metric: 'TAT P90', unit: 'hours', aggregation: 'percentile_cont(0.90) over voc_complaints.case_tat_v.tat_total_lifecycle_h', source: 'voc_complaints.case_tat_v', notes: 'Only closed cases. Target <6h. Green ≤6, Amber ≤8.' },
    { metric: 'CAPA closure', unit: 'percent of cases with closed CAPA', aggregation: 'closed / (closed + open) × 100 — M22 (deferred)', source: 'workbench.capa_ticket (not yet shipped)', notes: 'PLACEHOLDER — M22 not live; dashboard shows "—" until M22 ships.' },
  ]
  return (
    <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', font: '400 12px var(--font)' }}>
        <thead>
          <tr>
            {['Metric', 'Unit', 'Aggregation', 'Source', 'Notes'].map(c => (
              <th key={c} style={{ padding: '10px 14px', textAlign: 'left', background: 'var(--brand-bg-softer)', borderBottom: '1px solid var(--brand-border)', font: '600 10px/1 var(--font)', color: 'var(--brand-text-soft)', letterSpacing: '.08em', textTransform: 'uppercase' }}>{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map(r => (
            <tr key={r.metric}>
              <td style={{ padding: '10px 14px', borderTop: '1px solid var(--brand-border-soft)', fontWeight: 600 }}>{r.metric}</td>
              <td style={{ padding: '10px 14px', borderTop: '1px solid var(--brand-border-soft)', fontSize: 11, color: 'var(--brand-text)' }}>{r.unit}</td>
              <td style={{ padding: '10px 14px', borderTop: '1px solid var(--brand-border-soft)', fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--brand-text-muted)' }}>{r.aggregation}</td>
              <td style={{ padding: '10px 14px', borderTop: '1px solid var(--brand-border-soft)', fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--brand-text-muted)' }}>{r.source}</td>
              <td style={{ padding: '10px 14px', borderTop: '1px solid var(--brand-border-soft)', color: 'var(--brand-text-soft)' }}>{r.notes}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/* ── VOC WBR tab ── */

interface VOCWBRTabProps {
  liveData: S9LiveData
  weekLabels: string[]
}

function VOCWBRTab({ liveData, weekLabels }: VOCWBRTabProps) {
  const { summaryKpis, dpmoMatrix, subcatHeatmap, wbrGrid, loading, error, retry } = liveData
  const isInitialLoad = loading && summaryKpis.length === 0 && wbrGrid.length === 0
  return (
    <div style={{ padding: '20px 22px 32px' }}>
      {error && (
        <ErrorBanner
          size="full"
          message="Live WBR metrics unavailable"
          detail={error}
          onRetry={retry}
        />
      )}

      {/* Summary KPI row */}
      {isInitialLoad ? (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 14, marginBottom: 24 }}>
          {[0,1,2,3].map(i => <Skeleton key={i} height={88} />)}
        </div>
      ) : summaryKpis.length > 0 ? (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 14, marginBottom: 24 }}>
          {summaryKpis.map(k => <SummaryKpiCard key={k.label} kpi={k} />)}
        </div>
      ) : (
        <div style={{ marginBottom: 24 }}>
          <EmptyState
            icon="bar-chart-3"
            title="Summary KPIs not collected yet"
            hint="Weekly NPS / DPMO / category rollups need at least one ingested complete week."
            size="compact"
          />
        </div>
      )}

      {/* WBR metric cards */}
      <SectionDivider title="Trailing 6 weeks + 12 months" subtitle="Per-function DPMO trend; owners accountable for the trailing 6w direction." />
      {isInitialLoad ? (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: 14, marginBottom: 24 }}>
          {[0,1,2,3].map(i => <Skeleton key={i} height={240} />)}
        </div>
      ) : wbrGrid.length > 0 ? (
        <>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: 14, marginBottom: 24 }}>
            {wbrGrid.slice(0, 8).map((m, i) => <WBRCard key={i} metric={m} weekLabels={weekLabels} />)}
          </div>
          {wbrGrid.length > 8 && (
            <>
              <SectionDivider title="DPMO Contribution by Function & Owner" />
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: 14, marginBottom: 24 }}>
                {wbrGrid.slice(8).map((m, i) => <WBRCard key={i + 100} metric={m} weekLabels={weekLabels} />)}
              </div>
            </>
          )}
        </>
      ) : (
        <div style={{ marginBottom: 24 }}>
          <EmptyState
            icon="bar-chart-3"
            title="No WBR metric data yet"
            hint="The wbr-grid endpoint reports zero `live` metrics for the trailing-6-week window."
          />
        </div>
      )}

      {/* Category × Channel DPMO matrix */}
      <SectionDivider title="Category × Channel DPMO" subtitle="Trailing 6 weeks · cells coloured by DPMO threshold" />
      {isInitialLoad ? (
        <Skeleton height={240} />
      ) : dpmoMatrix ? (
        <CategoryChannelMatrix data={dpmoMatrix} />
      ) : (
        <div style={{ marginBottom: 24 }}>
          <EmptyState icon="grid" title="Channel × category matrix not collected yet" size="compact" />
        </div>
      )}

      {/* DPMO Heatmap */}
      <SectionDivider title="DPMO Heatmap — Subcategory × Week" subtitle="Trailing 6 weeks · darker = more defects per million orders" />
      {isInitialLoad ? (
        <Skeleton height={240} />
      ) : subcatHeatmap ? (
        <SubcatHeatmap data={subcatHeatmap} />
      ) : (
        <div style={{ marginBottom: 24 }}>
          <EmptyState icon="grid" title="Subcategory × week heatmap not collected yet" size="compact" />
        </div>
      )}

      <SectionDivider title="Appendix · metric formulas & sources" />
      <Appendix />
    </div>
  )
}

/* ── MBR helpers ── */

function FilterPill({ label, value, hasArrow }: { label: string; value: string; hasArrow?: boolean }) {
  return (
    <span style={{ height: 32, padding: '0 12px', background: 'var(--brand-bg-soft)', border: '1px solid var(--brand-border)', borderRadius: 8, display: 'inline-flex', alignItems: 'center', gap: 8, font: '500 12px var(--font)', color: 'var(--brand-text)' }}>
      <span style={{ color: 'var(--brand-text-soft)' }}>{label}</span>
      <span style={{ fontWeight: 600 }}>{value}</span>
      {hasArrow && <Icon name="chevron-down" size={12} style={{ color: 'var(--brand-text-soft)' }} />}
    </span>
  )
}

/** Native select dressed up to look like a FilterPill — clicking opens the
 *  browser dropdown. Keeps the chrome consistent while making the control
 *  real (vs. an inert button that pretended to be one). */
function FilterSelect({ label, value, options, onChange }: {
  label: string
  value: string
  options: { value: string; label: string }[]
  onChange: (v: string) => void
}) {
  return (
    <label style={{ height: 32, padding: '0 8px 0 12px', background: 'var(--brand-bg-soft)', border: '1px solid var(--brand-border)', borderRadius: 8, display: 'inline-flex', alignItems: 'center', gap: 6, font: '500 12px var(--font)', color: 'var(--brand-text)', cursor: 'pointer' }}>
      <span style={{ color: 'var(--brand-text-soft)' }}>{label}</span>
      <select
        value={value}
        onChange={e => onChange(e.target.value)}
        style={{ border: 0, background: 'transparent', outline: 'none', font: '600 12px var(--font)', color: 'var(--brand-text)', padding: 0, cursor: 'pointer' }}
      >
        {options.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
      <Icon name="chevron-down" size={12} style={{ color: 'var(--brand-text-soft)', marginLeft: -4 }} />
    </label>
  )
}

function FilterDate({ label, value, onChange }: {
  label: string
  value: string
  onChange: (v: string) => void
}) {
  return (
    <label style={{ height: 32, padding: '0 12px', background: 'var(--brand-bg-soft)', border: '1px solid var(--brand-border)', borderRadius: 8, display: 'inline-flex', alignItems: 'center', gap: 6, font: '500 12px var(--font)', color: 'var(--brand-text)' }}>
      <span style={{ color: 'var(--brand-text-soft)' }}>{label}</span>
      <input
        type="date"
        value={value}
        onChange={e => onChange(e.target.value)}
        style={{ border: 0, background: 'transparent', outline: 'none', font: '600 12px var(--font)', color: 'var(--brand-text)', padding: 0, cursor: 'pointer' }}
      />
    </label>
  )
}

function Top10Table({ data }: { data: MbrTopSubcatRow[] }) {
  return (
    <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
      <div style={{ padding: '12px 16px', borderBottom: '1px solid var(--brand-border-soft)', display: 'flex', gap: 8, alignItems: 'center' }}>
        <Icon name="bar-chart-3" size={14} style={{ color: 'var(--brand-text-muted)' }} />
        <h3 className="ty-h3">Top 10 subcategories</h3>
        <div className="spacer" />
        <span className="ty-caption">vs prior month</span>
      </div>
      {data.map((s, i) => (
        <div key={s.name} style={{ display: 'grid', gridTemplateColumns: '24px 1fr 80px 70px 100px', gap: 10, alignItems: 'center', padding: '10px 16px', borderTop: i ? '1px solid var(--brand-border-soft)' : 'none' }}>
          <span style={{ width: 22, height: 22, borderRadius: 6, background: i === 0 ? 'var(--brand-orange)' : i < 3 ? 'var(--brand-orange-50)' : 'var(--brand-bg-soft)', color: i < 3 ? '#fff' : 'var(--brand-text-soft)', display: 'grid', placeItems: 'center', font: '700 10px/1 var(--font-mono)' }}>{i + 1}</span>
          <span className="ty-body" style={{ fontWeight: 500, fontSize: 12 }}>{s.name}</span>
          <span className="ty-mono tnum" style={{ font: '600 12px var(--font-mono)', textAlign: 'right' }}>{s.count}</span>
          <span className="ty-mono tnum" style={{ font: '600 11px var(--font-mono)', textAlign: 'right', color: s.mom > 0 ? 'var(--sla-red)' : 'var(--brand-green)' }}>
            {s.mom > 0 ? '+' : ''}{s.mom.toFixed(1)}%
          </span>
          <div style={{ height: 6, background: 'var(--brand-bg-soft)', borderRadius: 999, overflow: 'hidden' }}>
            <div style={{ height: '100%', width: `${s.share * 6}%`, background: 'var(--brand-orange)', borderRadius: 999 }} />
          </div>
        </div>
      ))}
    </div>
  )
}

function TopIssueByCity({ data }: { data: MbrTopByCityRow[] }) {
  return (
    <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
      <div style={{ padding: '12px 16px', borderBottom: '1px solid var(--brand-border-soft)', display: 'flex', gap: 8, alignItems: 'center' }}>
        <Icon name="map-pin" size={14} style={{ color: 'var(--brand-text-muted)' }} />
        <h3 className="ty-h3">Top issue by city</h3>
      </div>
      {data.map((c, i) => (
        <div key={c.city} style={{ display: 'grid', gridTemplateColumns: '60px 1fr 70px', gap: 10, alignItems: 'center', padding: '12px 16px', borderTop: i ? '1px solid var(--brand-border-soft)' : 'none' }}>
          <span className="ty-mono" style={{ font: '700 13px var(--font-mono)' }}>{c.city}</span>
          <div>
            <div className="ty-body" style={{ fontWeight: 500, fontSize: 12 }}>{c.subcat}</div>
            <div style={{ height: 4, background: 'var(--brand-bg-soft)', borderRadius: 999, marginTop: 4, overflow: 'hidden' }}>
              <div style={{ height: '100%', width: `${Math.min(100, c.count / 8)}%`, background: 'var(--brand-orange)' }} />
            </div>
          </div>
          <span className="ty-mono tnum" style={{ font: '600 13px var(--font-mono)', textAlign: 'right' }}>{c.count}</span>
        </div>
      ))}
    </div>
  )
}

function CategoryDonut({ data }: { data: MbrDonutSlice[] }) {
  const total = data.reduce((s, c) => s + c.count, 0)
  let acc = 0
  return (
    <div className="card" style={{ padding: 16, display: 'flex', gap: 18, alignItems: 'center' }}>
      <div style={{ flexShrink: 0 }}>
        <svg width="160" height="160" viewBox="0 0 100 100">
          {data.map((c) => {
            const start = (acc / total) * 360
            const sweep = (c.count / total) * 360
            acc += c.count
            const r = 38, cx = 50, cy = 50
            const startRad = (start - 90) * Math.PI / 180
            const endRad = (start + sweep - 90) * Math.PI / 180
            const x1 = cx + r * Math.cos(startRad)
            const y1 = cy + r * Math.sin(startRad)
            const x2 = cx + r * Math.cos(endRad)
            const y2 = cy + r * Math.sin(endRad)
            const largeArc = sweep > 180 ? 1 : 0
            return <path key={c.name} d={`M${cx} ${cy} L${x1} ${y1} A${r} ${r} 0 ${largeArc} 1 ${x2} ${y2} Z`} fill={c.color} stroke="#fff" strokeWidth={0.6} />
          })}
          <circle cx="50" cy="50" r="22" fill="#fff" />
          <text x="50" y="48" textAnchor="middle" style={{ font: '700 9px var(--font-mono)', fill: 'var(--brand-text)' as string }}>{total.toLocaleString()}</text>
          <text x="50" y="58" textAnchor="middle" style={{ font: '500 5px var(--font)', fill: 'var(--brand-text-soft)' as string }}>complaints</text>
        </svg>
      </div>
      <div style={{ flex: 1 }}>
        <h3 className="ty-h3" style={{ marginBottom: 8 }}>Category breakdown</h3>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6 }}>
          {data.map(c => (
            <div key={c.name} className="hstack" style={{ gap: 6 }}>
              <span style={{ width: 10, height: 10, borderRadius: 2, background: c.color }} />
              <span className="ty-caption" style={{ flex: 1, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{c.name}</span>
              <span className="ty-mono tnum" style={{ font: '600 11px var(--font-mono)' }}>{Math.round((c.count / total) * 100)}%</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}

/* ── MBR tab ── */

function ChannelDistribution({ data }: { data: { ch: string; count: number }[] }) {
  if (data.length === 0) {
    return (
      <div className="card" style={{ padding: 16 }}>
        <EmptyState icon="bar-chart-3" title="No channel data yet" size="compact" />
      </div>
    )
  }
  const max = Math.max(...data.map(d => d.count))
  return (
    <div className="card" style={{ padding: 16 }}>
      <div className="hstack" style={{ marginBottom: 14, gap: 8 }}>
        <Icon name="bar-chart-3" size={14} style={{ color: 'var(--brand-text-muted)' }} />
        <h3 className="ty-h3">Channel distribution</h3>
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        {data.map(d => (
          <div key={d.ch} style={{ display: 'grid', gridTemplateColumns: '70px 1fr 70px', gap: 10, alignItems: 'center' }}>
            <span className="ty-mono" style={{ font: '600 12px var(--font-mono)' }}>{d.ch}</span>
            <div style={{ height: 14, background: 'var(--brand-bg-soft)', borderRadius: 4, overflow: 'hidden' }}>
              <div style={{ height: '100%', width: `${(d.count / max) * 100}%`, background: 'var(--brand-orange)', borderRadius: 4 }} />
            </div>
            <span className="ty-mono tnum" style={{ font: '600 12px var(--font-mono)', textAlign: 'right' }}>{d.count}</span>
          </div>
        ))}
      </div>
    </div>
  )
}

function MBRTab({ liveData, filters, setFilters }: {
  liveData: MbrLiveData
  filters: MbrFilters
  setFilters: (f: MbrFilters) => void
}) {
  const { kpis, channelDpmo, top10, topByCity, donut, channelDist, loading, error, retry } = liveData
  const isInitialLoad = loading && kpis.length === 0

  // Channel / city / category option lists are intentionally bounded —
  // 'All' clears the param. The donut/dist data on first paint surfaces
  // the actual universe; user can pick any value the backend supports.
  // Hard-coded for now; v1.1 fetches the actual distinct list from /mbr/dashboard.
  const channelOptions = [
    { value: '', label: 'All' },
    { value: 'NPS', label: 'NPS' },
    { value: 'FreshDesk', label: 'FreshDesk' },
    { value: 'Social', label: 'Social' },
    { value: 'Konnect', label: 'Konnect' },
  ]
  const cityOptions = [
    { value: '', label: 'All' },
    { value: 'BLR', label: 'BLR' },
    { value: 'HYD', label: 'HYD' },
    { value: 'MUM', label: 'MUM' },
    { value: 'DEL', label: 'DEL' },
    { value: 'NCR', label: 'NCR' },
    { value: 'CHN', label: 'CHN' },
  ]
  const categoryOptions = [
    { value: '', label: 'All' },
    { value: 'Sample Collection', label: 'Sample Collection' },
    { value: 'Lab Excellence', label: 'Lab Excellence' },
    { value: 'Customer Support', label: 'Customer Support' },
    { value: 'Logistics', label: 'Logistics' },
    { value: 'Booking', label: 'Booking' },
    { value: 'Medical', label: 'Medical' },
  ]

  const hasFilters = !!(filters.date_from || filters.date_to || filters.channel || filters.city || filters.voc_category)

  return (
    <div style={{ padding: '20px 22px 32px' }}>
      <div style={{ height: 52, padding: '0 16px', background: '#fff', border: '1px solid var(--brand-border)', borderRadius: 10, display: 'flex', alignItems: 'center', gap: 10, marginBottom: 18 }}>
        <Icon name="filter" size={14} style={{ color: 'var(--brand-text-soft)' }} />
        <FilterDate label="From" value={filters.date_from ?? ''} onChange={v => setFilters({ ...filters, date_from: v || undefined })} />
        <FilterDate label="To" value={filters.date_to ?? ''} onChange={v => setFilters({ ...filters, date_to: v || undefined })} />
        <FilterSelect label="Channel" value={filters.channel ?? ''} options={channelOptions} onChange={v => setFilters({ ...filters, channel: v || undefined })} />
        <FilterSelect label="City" value={filters.city ?? ''} options={cityOptions} onChange={v => setFilters({ ...filters, city: v || undefined })} />
        <FilterSelect label="Category" value={filters.voc_category ?? ''} options={categoryOptions} onChange={v => setFilters({ ...filters, voc_category: v || undefined })} />
        <div className="spacer" />
        <button
          className="btn btn--ghost btn--sm"
          onClick={() => setFilters({})}
          disabled={!hasFilters}
          title={hasFilters ? 'Clear all filters' : 'No filters active'}
        >
          Reset
        </button>
      </div>

      {error && (
        <ErrorBanner
          size="full"
          message="Live MBR data unavailable"
          detail={error}
          onRetry={retry}
        />
      )}

      {isInitialLoad ? (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(5, 1fr)', gap: 12, marginBottom: 18 }}>
          {[0,1,2,3,4].map(i => <Skeleton key={i} height={72} />)}
        </div>
      ) : kpis.length > 0 ? (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(5, 1fr)', gap: 12, marginBottom: 18 }}>
          {kpis.map(k => (
            <div key={k.label} className="card" style={{ padding: 14 }}>
              <div className="ty-micro" style={{ color: 'var(--brand-text-soft)', fontFamily: 'var(--font-mono)' }}>{k.label}</div>
              <div className="hstack" style={{ alignItems: 'baseline', gap: 6, marginTop: 4 }}>
                <span style={{ font: '700 22px/1 var(--font)', color: k.value === '—' ? 'var(--brand-text-disabled)' : 'var(--brand-text)' }}>{k.value}</span>
                {k.delta != null && k.delta !== 0 && (
                  <span style={{ font: '600 11px var(--font-mono)', color: k.delta > 0 ? 'var(--brand-green)' : 'var(--sla-red)', display: 'inline-flex', alignItems: 'center', gap: 2 }}>
                    <Icon name={k.delta > 0 ? 'trending-up' : 'trending-down'} size={11} />
                    {k.delta > 0 ? '+' : ''}{k.delta}
                  </span>
                )}
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div style={{ marginBottom: 18 }}>
          <EmptyState icon="bar-chart-3" title="No MBR KPI data" size="compact" />
        </div>
      )}

      {channelDpmo.length > 0 && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(6, 1fr)', gap: 12, marginBottom: 24 }}>
          {channelDpmo.map(d => (
            <div key={d.ch} className="card" style={{ padding: 14, borderTop: `3px solid ${d.color}` }}>
              <div className="ty-micro" style={{ color: 'var(--brand-text-soft)', fontFamily: 'var(--font-mono)' }}>{d.ch} DPMO</div>
              <div style={{ font: '700 22px/1 var(--font)', marginTop: 4, color: d.color }}>{typeof d.val === 'number' ? d.val.toFixed(1) : d.val}</div>
            </div>
          ))}
        </div>
      )}

      <SectionDivider title="Priority 1 · where to focus" subtitle="DPMO tables · top issues by subcategory and city" />
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14, marginBottom: 24 }}>
        {top10.length > 0
          ? <Top10Table data={top10} />
          : <div className="card" style={{ padding: 24 }}><EmptyState icon="list-checks" title="No subcategory data yet" size="compact" /></div>}
        {topByCity.length > 0
          ? <TopIssueByCity data={topByCity} />
          : <div className="card" style={{ padding: 24 }}><EmptyState icon="map-pin" title="No per-city subcategory data yet" size="compact" /></div>}
      </div>

      <SectionDivider title="Priority 3 · distribution reference" />
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14, marginBottom: 24 }}>
        {donut.length > 0
          ? <CategoryDonut data={donut} />
          : <div className="card" style={{ padding: 24 }}><EmptyState icon="pie-chart" title="No category distribution yet" size="compact" /></div>}
        <ChannelDistribution data={channelDist} />
      </div>
    </div>
  )
}

/* ── Training WBR tab ── */

function TrainingTab() {
  const [liveData, setLiveData] = useState<TrainingWBRResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [retryToken, setRetryToken] = useState(0)

  useEffect(() => {
    const ctrl = new AbortController()
    setLoading(true)
    setError(null)
    apiFetch<TrainingWBRResponse>(`${VOC_BASE}/training-wbr`, ctrl.signal)
      .then(d => { setLiveData(d); setLoading(false) })
      .catch(e => {
        if (e.name === 'AbortError') return
        setLiveData(null)
        setError(String(e?.message ?? e))
        setLoading(false)
      })
    return () => ctrl.abort()
  }, [retryToken])

  return (
    <div style={{ padding: '20px 22px 32px' }}>
      {error && !liveData && (
        <ErrorBanner
          size="full"
          message="Training WBR data unavailable"
          detail={error}
          onRetry={() => setRetryToken(t => t + 1)}
        />
      )}

      {loading && !liveData && (
        <>
          <SectionDivider title="Training module completion" subtitle="loading…" />
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 12, marginBottom: 24 }}>
            {[0,1,2].map(i => <Skeleton key={i} height={120} />)}
          </div>
        </>
      )}

      {/* Live module completion (Mple) — only branch with data */}
      {liveData && (
        <>
          <SectionDivider
            title={`Mple module completion · ${liveData.total_specialists} FieldSpecialist`}
            subtitle={`Overall ${liveData.overall_completion_pct}% · ${liveData.specialists_with_any_completion} with ≥1 module done`}
          />
          {liveData.modules.length > 0 ? (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 12, marginBottom: 24 }}>
              {liveData.modules.map(m => (
                <div key={m.name} className="card" style={{ padding: 16 }}>
                  <div className="ty-micro" style={{ color: 'var(--brand-text-soft)', fontFamily: 'var(--font-mono)', marginBottom: 6 }}>
                    {m.name}
                  </div>
                  <div style={{ font: '700 26px/1 var(--font)', color: m.pct >= 80 ? 'var(--brand-green)' : m.pct >= 50 ? 'var(--brand-orange-deep)' : 'var(--sla-red)' }}>
                    {m.pct}%
                  </div>
                  <div className="ty-caption tnum" style={{ color: 'var(--brand-text-muted)', marginTop: 4 }}>
                    {m.completed} / {m.total} completed
                  </div>
                  <div style={{ marginTop: 10, height: 4, borderRadius: 2, background: 'var(--brand-bg-softer)', overflow: 'hidden' }}>
                    <div style={{ height: '100%', width: `${Math.min(m.pct, 100)}%`, background: m.pct >= 80 ? 'var(--brand-green)' : m.pct >= 50 ? 'var(--brand-orange-deep)' : 'var(--sla-red)', borderRadius: 2 }} />
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div style={{ marginBottom: 24 }}>
              <EmptyState icon="list-checks" title="No module completion data yet" hint="Mple sync runs daily; check back after the next sync window." size="compact" />
            </div>
          )}
        </>
      )}

      {/* Trailing-6w / trailing-12m training metric cards are part of the v1.1
          training-wbr endpoint extension. Until that ships, the tab renders
          only the live module completion section above. */}
    </div>
  )
}

/* ── CAPA tab ── */

function CAPATab() {
  // M22 CAPA module is currently in design (Phase-2 canon, deferred). Until
  // the API ships, this tab renders an explicit placeholder rather than fake
  // CAPA metrics that could mislead the WBR review.
  return (
    <div style={{ padding: '20px 22px 32px' }}>
      <SectionDivider title="CAPA module ships in v1.1" subtitle="Validation flag summary, closure-rate trend, and overdue CAPA list will appear here once M22 lands." />
      <EmptyState
        icon="list-checks"
        title="CAPA tab coming with M22"
        hint="M22 CAPA module + M21 action-tracking are scheduled for Phase-2 v1.1. Once those modules ship, this tab will show validation flags, closure-rate trends, and the open / overdue CAPA queue."
      />
    </div>
  )
}

/* ── VPP tab ── */

function VPPTab() {
  // VPP detail rollup endpoint ships in v1.1 (M9 v1.1 painful-prick aggregator).
  // Until then render explicit placeholder instead of fixture rows.
  return (
    <div style={{ padding: '20px 22px 32px' }}>
      <div style={{ height: 52, padding: '0 16px', background: '#fff', border: '1px solid var(--brand-border)', borderRadius: 10, display: 'flex', alignItems: 'center', gap: 10, marginBottom: 16 }}>
        <Icon name="filter" size={14} style={{ color: 'var(--brand-text-soft)' }} />
        <FilterPill label="From" value="07 May 26" />
        <FilterPill label="To" value="14 May 26" />
        <FilterPill label="City" value="All" hasArrow />
        <FilterPill label="Issue" value="All" hasArrow />
        <FilterPill label="FieldSpecialist" value="—" />
        <FilterPill label="Request" value="—" />
        <div className="spacer" />
        <button className="btn btn--ghost btn--sm">Reset</button>
      </div>
      <EmptyState
        icon="activity"
        title="VPP breakdown ships in v1.1"
        hint="M9 v1.1 painful-prick aggregator endpoint is in design. Once it ships, this tab will list every VPP entry (request, FieldSpecialist, attempts, issue, customer) for the selected window."
      />
    </div>
  )
}

/* ── Main S9Dashboard export ── */

export function S9Dashboard({ initialTab = 'voc' }: { initialTab?: string }) {
  const [tab, setTab] = useState(initialTab)
  // 2026-05-17 — MAX_WEEK was hardcoded to 19 which froze the dashboard at
  // a stale "Week 19 ending 04May" label and disabled the `>` (next-week)
  // button forever. Derive from today's ISO week so the dashboard tracks
  // reality (current week May 11-17 = ISO 20). Memoised so it stays stable
  // across re-renders inside the same session; refreshes naturally on tab
  // close + reopen (the dashboard explicitly notes "refreshes nightly").
  const MAX_WEEK = useMemo(() => computeCurrentISOWeek(), [])
  const [week, setWeek] = useState(MAX_WEEK)
  // Stepper goes 1..MAX_WEEK; backend week_offset is ≤0 (0 = current).
  const weekOffset = week - MAX_WEEK
  // Stepper-aware week labels — used by every BarGroup so the X-axis
  // matches the data window the user is viewing.
  const weekLabels = useMemo(() => buildWBRWeekLabels(6, weekOffset), [weekOffset])
  const [mbrFilters, setMbrFilters] = useState<MbrFilters>({})
  const wbrData = useS9WBRData(weekOffset)
  const mbrData = useMbrData(mbrFilters)

  // 2026-05-17 nav-uniformity fix: wrap in AppShell so the primary nav
  // (Kanban / Search / FieldSpecialist 360 / Metrics / Admin) is visible on the
  // metrics dashboard too. Previously this screen rendered its own custom
  // DashboardTopbar instead of AppShell, leaving the user stranded with
  // no way back to the workbench. Keep DashboardTopbar as a SECONDARY
  // header below AppShell — it still carries the "13,611 records" provenance.
  return (
    <AppShell active="metrics" breadcrumbs={['Metrics']} dense>
      <div style={{ background: 'var(--brand-bg-soft)', minHeight: 'calc(100vh - 56px)' }}>
        <DashboardTopbar />
        <TabNav active={tab} setActive={setTab} />
        {(tab === 'voc' || tab === 'training') && <WeekStepper week={week} setWeek={setWeek} max={MAX_WEEK} />}
        {tab === 'voc'      && <VOCWBRTab liveData={wbrData} weekLabels={weekLabels} />}
        {tab === 'training' && <TrainingTab />}
        {tab === 'mbr'      && <MBRTab liveData={mbrData} filters={mbrFilters} setFilters={setMbrFilters} />}
        {tab === 'capa'     && <CAPATab />}
        {tab === 'vpp'      && <VPPTab />}
      </div>
    </AppShell>
  )
}
