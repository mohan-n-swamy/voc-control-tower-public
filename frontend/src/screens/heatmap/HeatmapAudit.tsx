import type { HeatmapAuditResponse } from '../../api/heatmap'

export function HeatmapAudit({ audit }: { audit: HeatmapAuditResponse | null }) {
  if (!audit) return <section className="hm-audit"><h2>Concentration curve</h2><p>—</p></section>
  const points = audit.curve.map((p, i) => `${i === 0 ? 'M' : 'L'} ${20 + p.rank * 18} ${140 - p.cumulative_share_pct}`).join(' ')
  return (
    <section className="hm-audit">
      <h2>Concentration curve</h2>
      <svg viewBox="0 0 360 160" role="img" aria-label={`${audit.column} concentration curve`}>
        <path d="M20 140 H340 M20 20 V140" className="hm-axis" />
        {points && <path d={points} className="hm-curve" />}
      </svg>
      <p>{audit.low_n_count} low-N exclusions</p>
    </section>
  )
}
