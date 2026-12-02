import type { KeyboardEvent } from 'react'

export type FlowSignalKey = 'g1' | 'g2' | 'g3' | 'g4' | 'g5' | 'g6' | 'g7' | 'g8' | 'late_arrival_lab' | 'lab_delay' | 'delivery_delay' | 'saved_by_lab' | 'timing_unknown'
type Metrics = Record<string, number | null>
const fmt = (n: number | null | undefined) => n == null ? '–' : n.toLocaleString('en-IN')
const sx = (x: number) => Math.round(120 + (x - 120) * 1.19)
const link = (xa: number, ya: number, xb: number, yb: number, h: number) => {
  const x1 = xa + (xb - xa) * .28, x2 = xa + (xb - xa) * .62
  return `M${xa},${ya} C${x1},${ya} ${x2},${yb} ${xb},${yb} L${xb},${yb+h} C${x2},${yb+h} ${x1},${ya+h} ${xa},${ya+h} Z`
}

/** Claude Design geometry, bound to first-defect metrics. Info never changes ribbon width. */
export function GoldenSankey({ p, periodType, onSignal }: {
  p: { period_start: string; metrics: Metrics }; periodType: 'week' | 'month'; onSignal: (key: FlowSignalKey) => void
}) {
  const m = p.metrics, total = Math.max(0, m.denominator ?? 0), golden = Math.max(0, Math.min(total, m.golden_count ?? m.golden_staged ?? 0))
  const pct = (n: number | null | undefined) => n == null ? '–%' : `${(total ? n / total * 100 : 0).toFixed(1)}%`
  const staged = m.stage_drain_g1 != null
  const count = (k: string) => Math.max(0, (staged ? m[`stage_drain_${k}`] : m[`${k}_count`]) ?? 0)
  const report = count('g4')
  const split = ['lab_delay', 'delivery_delay', 'timing_unknown'].every(k => m[`stage_drain_${k}`] != null)
    && m.stage_drain_lab_delay! + m.stage_drain_delivery_delay! + m.stage_drain_timing_unknown! === report
  const pendingReportWidth = report ? Math.max(2, Math.round(report * 340 / (total || 1))) : 0
  type Branch = { key: FlowSignalKey; code: string; label: string; x: number; n: number | null; ex: number; ey: number; c: string; pendingWidth?: number; t?: number; before?: number }
  const branches: Branch[] = [
    { key:'g2',code:'G2',label:'Company-caused cancellation',x:150,n:count('g2'),ex:330,ey:1022,c:'#9E4A3B' },
    { key:'g1',code:'G1',label:'Company-caused reschedule',x:172,n:count('g1'),ex:330,ey:955,c:'#D9776A' },
    { key:'g8',code:'G4',label:'Painful / multiple pricks',x:360,n:count('g8'),ex:540,ey:887,c:'#8FB3C4' },
    { key:'g3',code:'G3',label:'FieldSpecialist late to customer',x:382,n:count('g3'),ex:540,ey:819,c:'#6FAAB9' },
    { key:'g5',code:'G6',label:'Sample reject',x:585,n:count('g5'),ex:720,ey:751,c:'#A88C75' },
    ...(split ? [
      { key:'lab_delay' as const,code:'G7',label:'Delay in lab',x:740,n:m.stage_drain_lab_delay,ex:900,ey:683,c:'#E3B86A' },
      { key:'delivery_delay' as const,code:'G8',label:'Report late within lab allowance',x:765,n:m.stage_drain_delivery_delay,ex:900,ey:616,c:'#C9720B' },
    ] : [
      { key:'lab_delay' as const,code:'G7',label:'Delay in lab',x:740,n:null,ex:900,ey:683,c:'#E3B86A',pendingWidth:pendingReportWidth/2 },
      { key:'delivery_delay' as const,code:'G8',label:'Report late within lab allowance',x:765,n:null,ex:900,ey:616,c:'#C9720B',pendingWidth:pendingReportWidth/2 },
    ]),
    ...(split && m.stage_drain_timing_unknown! > 0 ? [{ key:'timing_unknown' as const,code:'',label:'Report late · timing unavailable',x:790,n:m.stage_drain_timing_unknown,ex:1100,ey:738,c:'#9AA0A0' }] : []),
    { key:'g6',code:'G10',label:'Fatal complaint',x:905,n:count('g6'),ex:1200,ey:548,c:'#6E6E6E' },
    { key:'g7',code:'G11',label:'NPS detractor',x:930,n:count('g7'),ex:1200,ey:480,c:'#E39A8B' },
  ]
  // Keep the reference's visible hairlines, but zero-count branches remove no width.
  let bottom = 510
  const rawThickness = branches.map(b => b.pendingWidth ?? (b.n ? Math.max(2, Math.round(b.n * 340 / (total || 1))) : 0))
  const thicknessScale = Math.min(1, 320 / (rawThickness.reduce((a,b) => a+b,0) || 1))
  branches.forEach((b, i) => { b.x = sx(b.x); b.ex = sx(b.ex); b.t = rawThickness[i] * thicknessScale; b.before = bottom; bottom -= b.t })
  let d = `M120,170 H1600 V${bottom} `, cur = bottom
  branches.slice().reverse().forEach(b => { d += `L${b.x},${cur} L${b.x},${cur+b.t!} `; cur += b.t! })
  d += `L120,${cur} Z`
  const gy = 170 + (bottom-170)/2
  const action = (key: FlowSignalKey) => ({ role:'button' as const, tabIndex:0, onClick:() => onSignal(key), onKeyDown:(e: KeyboardEvent<SVGGElement>) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSignal(key) } } })
  const stages: [string,number,number,number][] = [
    ['S1 · Booking',120,340,count('g1')+count('g2')], ['S2 · Collection',340,560,count('g3')+count('g8')],
    ['S3 · Processing',560,720,count('g5')], ['S4 · Reporting',720,880,report], ['S5 · Post-report',880,1060,count('g6')+count('g7')],
  ]
  return <div className="golden-sankey">
    <style>{CSS}</style>
    <header className="golden-head">
      <h1>{pct(golden)} <span>GOLDEN</span></h1>
      <p>{fmt(golden)} of {fmt(total)} completed orders fired zero defect signals.</p>
      <div><b>GOLDEN FUNNEL</b><span>{p.period_start} · {periodType}</span></div>
    </header>
    <div className="golden-scroll"><svg viewBox="0 0 1660 1080" aria-label="Golden flow: five stages, sequential G signals" role="group">
      {stages.map(([label,x,next,n],i) => { const cx=(sx(x)+(i===4?1600:sx(next)))/2, text=`−${fmt(n)}`, w=text.length>4?64:50; return <g key={label}>
        <text className="st" x={cx} y={118} textAnchor="middle">{label}</text>
        <rect x={cx-w/2} y={128} width={w} height={22} rx={3.8} fill="#B0432F"/>
        <text className="pt" x={cx} y={144} textAnchor="middle">{text}</text>
      </g> })}
      {branches.map(b => <g key={b.key} className="br" {...action(b.key)} aria-label={`${b.code} ${b.label}: ${fmt(b.n)} orders, ${pct(b.n)}. View orders`}>
        <title>{`${b.label} — view matching orders`}</title>
        {b.t! > 0 && <path className="fill" d={link(b.x,b.before!-b.t!,b.ex,b.ey,b.t!)} fill={b.c}/>}
        <rect x={b.ex} y={b.ey-2} width={6} height={Math.max(4,b.t!+4)} fill={b.c} rx={2}/>
        <text className="nm" x={b.ex+14} y={b.ey+b.t!/2-4}>{b.code ? `${b.code} ` : ''}{b.label}</text>
        <text className="ct" x={b.ex+14} y={b.ey+b.t!/2+20}><tspan fontWeight={700} fill={b.c}>{fmt(b.n)}</tspan> orders · <tspan className="pct" fill={b.c}>{pct(b.n)}</tspan></text>
      </g>)}
      <path d={d} fill="#F7941D"/>
      {stages.slice(1).map(([,x]) => <line key={x} className="bd" x1={sx(x)} y1={150} x2={sx(x)} y2={560}/>)}
      <rect x={110} y={170} width={8} height={340} fill="#333" rx={2.4}/>
      <text className="wt" x={144} y={gy-4} fontSize={33} fontWeight={700} letterSpacing={1}>{fmt(total)}</text>
      <text className="wt" x={144} y={gy+20} fontSize={16} fontWeight={700}>completed orders</text>
      <text className="wt" x={144} y={gy+40} fontSize={16} fontWeight={600}>100%</text>
      <text className="wt" x={1576} y={gy-4} textAnchor="end" fontSize={33} fontWeight={700} letterSpacing={2}>GOLDEN</text>
      <text className="wt" x={1576} y={gy+20} textAnchor="end" fontSize={16} fontWeight={700}>{fmt(golden)} orders</text>
      <text className="wt" x={1576} y={gy+40} textAnchor="end" fontSize={16} fontWeight={600}>{pct(golden)}</text>
      {([{key:'late_arrival_lab',code:'G5',label:'Late arrival to lab',x:560}, {key:'saved_by_lab',code:'G9',label:'Late arrivals saved by lab',x:880}] as const).map(info => {
        const cx=sx(info.x), n=m[`${info.key}_count`]
        return <g key={info.key} className="br info" {...action(info.key)} aria-label={`${info.code} ${info.label}: ${fmt(n)} orders. Information only; view orders`}>
          <title>Information only. No outflow. View matching orders.</title>
          <text className="nm" x={cx} y={34} textAnchor="middle">{info.code} {info.label}</text>
          <text className="ct" x={cx} y={60} textAnchor="middle"><tspan fontWeight={700}>{fmt(n)}</tspan> orders · <tspan className="pct">{pct(n)}</tspan></text>
          <rect x={cx-3} y={84} width={6} height={5} rx={2} fill="#878888"/>
          <line className="ld" x1={cx} y1={89} x2={cx} y2={168}/>
          <rect x={cx-3.5} y={167.5} width={7} height={1.5} fill="#333"/>
        </g>
      })}
    </svg></div>
    <div className="golden-caption"><span>All percentages are of {fmt(total)} completed orders. – pending. G5 and G9 are information only.</span><span>Journey order, left to right.</span></div>
    {(!split || (m.stage_drain_timing_unknown ?? 0)>0) && <p className="golden-evidence">Report late: {fmt(report)} orders ({pct(report)}). {split ? `${fmt(m.stage_drain_timing_unknown)} have missing or invalid timing evidence; attribution remains unknown.` : 'G7/G8 counts pending. Their two widths are schematic; combined report-late loss is unchanged.'}</p>}
  </div>
}
const CSS = `
.golden-sankey{background:white;color:#616262;padding:25.9px 25.9px 25.9px 35.9px;font-family:Montserrat,sans-serif;font-weight:400;font-variant-numeric:tabular-nums;width:100%;box-sizing:border-box}
.golden-head,.golden-scroll,.golden-caption,.golden-evidence{max-width:1600px;margin-left:auto;margin-right:auto}
.golden-head{display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:baseline;gap:16px 25.9px;padding-bottom:16px;border-bottom:1px solid #EFEFEF}
.golden-head h1{font-size:41.9px;line-height:1;font-weight:700;letter-spacing:-.01em;color:#333;white-space:nowrap;margin:0}.golden-head h1 span{color:#F7941D}
.golden-head p{font-size:16px;line-height:1.272;max-width:620px;margin:0}.golden-head>div{display:flex;flex-direction:column;align-items:flex-end;gap:6.1px;text-align:right;white-space:nowrap}.golden-head b{font-size:16px;color:#333;letter-spacing:.08em}.golden-head>div span{font-size:12.6px}
.golden-scroll{margin-top:27.9px;overflow-x:auto}.golden-scroll svg{display:block;width:100%;height:auto;min-width:1200px}.golden-scroll text{font-family:Montserrat,sans-serif;font-variant-numeric:tabular-nums}
.golden-sankey .st{font-size:16px;font-weight:700;fill:#333}.golden-sankey .pt{font-size:12.6px;font-weight:700;fill:#fff}.golden-sankey .bd{stroke:#333;stroke-dasharray:2 4;stroke-width:1;opacity:.7}.golden-sankey .br{cursor:pointer}.golden-sankey .nm{font-size:16px;font-weight:700;fill:#333}.golden-sankey .ct{font-size:12.6px;fill:#878888}.golden-sankey .pct{font-size:16px;font-weight:700}.golden-sankey .wt{fill:white}.golden-sankey .ld{stroke:#A1A2A2;stroke-width:1;stroke-dasharray:2 3}.golden-sankey .br:hover .nm{text-decoration:underline}.golden-sankey .br:focus-visible{outline:2px solid #F7941D;outline-offset:3px}
.golden-caption{display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;font-size:9.9px;color:#A1A2A2;margin-top:9.9px}.golden-evidence{font-size:11px;color:#878888;line-height:1.5;margin-top:12px}
@media(max-width:900px){.golden-head{grid-template-columns:auto minmax(0,1fr)}.golden-head>div{grid-column:1/-1;align-items:flex-start}.golden-head h1{font-size:33px}}
`
