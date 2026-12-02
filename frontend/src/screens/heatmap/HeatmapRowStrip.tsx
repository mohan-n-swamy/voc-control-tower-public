import type { HeatmapRowStrip as Strip } from '../../api/heatmap'

export function HeatmapRowStrip({ strip }: { strip: Strip | null }) {
  if (!strip) return null
  return (
    <div className="hm-strip">
      <div><strong>Training</strong> {strip.training.length ? strip.training.map((t, i) => <span key={i}>{String(t.stream ?? 'MPLE')}</span>) : <span>—</span>}</div>
      <div><strong>Certification</strong> {strip.certification.length || '—'}</div>
      <div><strong>Series</strong> {strip.series.map((s, i) => <span key={i}>{String(s.name)} · {String(s.wire_state ?? 'live')}</span>)}</div>
    </div>
  )
}
