import { useEffect, useMemo, useRef, useState } from 'react'
import { SummaryBullets } from '../../components/SummaryBullets'
import { heatmapApi, HEATMAP_BASE, type SpecialistRow, type HeatmapAuditResponse, type HeatmapCellDetail, type HeatmapColumnId, type HeatmapGridResponse, type HeatmapParams, type HeatmapRowStrip as HeatmapRowStripWire } from '../../api/heatmap'
import { useApi } from '../../api/client'
import { PageSkeleton } from '../../components/UXStates'
import { downloadElementAsPng } from '../../lib/export-utils'
import { apiScopeValue, useV2Shell } from '../../lib/v2shell'
import { HeatmapAudit } from './HeatmapAudit'
import { HeatmapDrillPanel } from './HeatmapDrillPanel'
import { HeatmapGrid } from './HeatmapGrid'
import { HeatmapRowStrip } from './HeatmapRowStrip'
import { composeHeatmapPoints } from './composeHeatmapSentence'
import './heatmap.css'

function qs(params: object): string {
  const q = new URLSearchParams()
  Object.entries(params as Record<string, unknown>).forEach(([k, v]) => {
    if (v !== null && v !== undefined && v !== '') q.set(k, String(v))
  })
  return q.toString()
}

// Scope is NOT hard-coded here: it is a parameter the shell owns, so an HMO or a city
// head narrows this grid the same way they narrow every other v2 screen. `national` is
// only the value until the shell context resolves. Grammar and defaulting live in
// lib/v2shell.ts apiScopeValue; the API parses it in routes/heatmap.py `_where_sql`.
function defaults(): HeatmapParams {
  return { scope: 'national', period_type: 'rolling', period_days: 90, channel: 'all', segment: 'all', mode: 'per_1000', sort: 'remarks_then_vpp' }
}

export default function HeatmapApp({ sub }: { sub: string }) {
  const { shell, scope: shellScope } = useV2Shell()
  const [params, setParams] = useState<HeatmapParams>(() => defaults())
  const scopeValue = apiScopeValue(shellScope, shell?.scope.city ?? null, shell?.identity?.specialist_id ?? null)
  useEffect(() => {
    if (scopeValue) setParams(p => (p.scope === scopeValue ? p : { ...p, scope: scopeValue }))
  }, [scopeValue])
  const [selected, setSelected] = useState<{ row: SpecialistRow; column: HeatmapColumnId } | null>(null)
  const [expanded, setExpanded] = useState<number | null>(null)
  const exportRef = useRef<HTMLDivElement | null>(null)
  const url = useMemo(() => `${HEATMAP_BASE}/grid?${qs(params)}`, [params])
  const { data, loading, error, retry } = useApi<HeatmapGridResponse>(url)
  const cellUrl = selected ? `${HEATMAP_BASE}/cell?${qs({ ...params, specialist_id: selected.row.specialist_id, column: selected.column })}` : null
  const { data: detail } = useApi<HeatmapCellDetail>(cellUrl)
  const stripUrl = expanded ? `${HEATMAP_BASE}/row/${expanded}/strip?${qs(params)}` : null
  const { data: strip } = useApi<HeatmapRowStripWire>(stripUrl)
  const { data: audit } = useApi<HeatmapAuditResponse>(`${HEATMAP_BASE}/audit?${qs({ ...params, column: 'vpp' })}`)
  const periodLabel = params.period_type === 'rolling' ? `${params.period_days ?? 90}d` : 'period'
  const blocked = error?.includes('503') || error?.includes('fact table not built')

  async function onPng() {
    if (!exportRef.current || !data) return
    const ts = new Date().toISOString().replace(/[:.]/g, '') // ist-lint-exempt: non-display — stable UTC download filename stamp.
    const target = exportRef.current
    const previousWidth = target.style.width
    let capture: Promise<void>
    try {
      const grid = target.querySelector<HTMLElement>('.hm-grid')
      target.style.width = `${Math.max(target.clientWidth, (grid?.scrollWidth ?? 0) + 2)}px`
      capture = downloadElementAsPng(target, `hotspots_${params.scope}_${periodLabel}_${params.channel}_${params.segment}_${ts}.png`, {
        asOf: `${data.as_of} · scope=${params.scope} · period=${periodLabel} · channel=${params.channel} · segment=${params.segment} · test_excluded=${data.test_excluded.specialist}e/${data.test_excluded.hubs}h`,
        footer: true,
      })
    } finally {
      target.style.width = previousWidth
    }
    await capture
    await heatmapApi.logExport({ kind: 'png', scope: params.scope, periodLabel, channel: params.channel, segment: params.segment })
  }

  return (
    <div className="hm-app" data-width="1440" data-sub={sub}>
      <div className="hm-toolbar">
        <select aria-label="Period" value={params.period_days ?? 90} onChange={e => setParams(p => ({ ...p, period_days: Number(e.target.value) }))}>
          <option value={30}>30d</option><option value={60}>60d</option><option value={90}>90d</option>
        </select>
        <select aria-label="Channel" value={params.channel} onChange={e => setParams(p => ({ ...p, channel: e.target.value as HeatmapParams['channel'] }))}>
          <option value="all">All channels</option><option value="ServiceHub">ServiceHub</option><option value="At-Home">At-Home</option><option value="e-Clinic">e-Clinic</option>
        </select>
        <select aria-label="Segment" value={params.segment} onChange={e => setParams(p => ({ ...p, segment: e.target.value as HeatmapParams['segment'] }))}>
          <option value="all">All segments</option><option value="pediatric">Pediatric</option><option value="geriatric">Geriatric</option><option value="normal">Normal</option>
        </select>
        <select aria-label="Mode" value={params.mode} onChange={e => setParams(p => ({ ...p, mode: e.target.value as HeatmapParams['mode'] }))}>
          <option value="per_1000">Per 1000</option><option value="absolute">Absolute</option><option value="share">Share</option>
        </select>
        <button type="button" onClick={() => heatmapApi.csv(params)}>CSV</button>
        <button type="button" onClick={onPng}>PNG</button>
      </div>
      {loading && <PageSkeleton rows={6} label="Loading Hotspots" />}
      {blocked && <div className="hm-empty"><strong>Fact table not built.</strong> Run the MEA-1 build.<button type="button" onClick={retry}>Retry</button></div>}
      {error && !blocked && <div className="hm-empty">{error}<button type="button" onClick={retry}>Retry</button></div>}
      {data && (
        <div className="hm-layout">
          <div className="hm-main" ref={exportRef}>
            {data.degraded && <p className="hm-degraded">Build failed for a partition in range — grid incomplete.</p>}
            <SummaryBullets items={composeHeatmapPoints(data.sentence_slots)} />
            <p className="hm-banner">Difficult-vein columns are an avoidance-risk signal from an operational cancellation reason, not clinical ground truth. At least 5 DV events before any individual review. Survey-derived columns carry the response rate.</p>
            <HeatmapGrid cities={data.cities} mode={params.mode} expandedId={expanded} onCell={(row, column) => setSelected({ row, column })} onExpandRow={row => setExpanded(expanded === row.specialist_id ? null : row.specialist_id)} />
            <HeatmapRowStrip strip={strip} />
            <footer className="hm-footer">drew {String(data.footer.drew_count ?? '—')} · idle {String(data.footer.idle_count ?? '—')} · suppressed {String(data.footer.suppressed_cells ?? '—')} · test excluded {data.test_excluded.specialist}e/{data.test_excluded.hubs}h</footer>
            <aside className="hm-legend">VPP bands only · thresholds pending registry: {data.legend.pending_registry_columns.join(', ')} · {data.reschedule_group.label}</aside>
            <HeatmapAudit audit={audit} />
          </div>
          <HeatmapDrillPanel detail={detail} params={params} />
        </div>
      )}
    </div>
  )
}
