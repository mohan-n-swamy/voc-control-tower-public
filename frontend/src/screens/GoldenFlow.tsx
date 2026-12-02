import { istDateKey } from '../lib/time'
/**
 * GoldenFlow — Golden Flow v2 dashboard (spec 061, ui-flow S1).
 *
 * Weekly + monthly golden-flow %: of all COMPLETED orders (denominator =
 * every status=6 order, bucketed by COMPLETION week/month IST — reconciles to
 * the FieldSpecialist WBR sheet; spec 062), the share that hit all 6 milestones AND
 * fired ZERO of the 8 customer-affecting defect signals. An incomplete-journey
 * order counts in the denominator but is not golden. Channels = WBR 5-bucket
 * (Camp/ServiceHub/Partner/D2C/eClinic). Source: GET /voc-complaints/v1/metrics/golden-flow,
 * fed by golden_flow.rollup ← golden_flow_sync worker (daily 08:00 IST).
 *
 * Provisional periods (start > today−35d: reports/complaints/NPS still
 * settling) render dashed in the trend + flagged in the table.
 * G7/G8 (NPS detractor / painful prick) use the RESPONDER base (~9%
 * response rate) — their per-1000 reads small (survey coverage); the chip says so.
 *
 * Hash: #golden-flow (ScreenId 'gf'). Nav: minRank 10 (agent+).
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { GoldenSankey, type FlowSignalKey } from '../components/GoldenSankey'
import { AppShell } from '../components/AppShell'
import { ErrorBanner } from '../components/UXStates'
import { GoldenFlowTour } from '../components/GoldenFlowTour'
import { GoldenFlowTarget } from './GoldenFlowPathView'
import { GF_TARGET_PCT, monthLabel } from './goldenFlowTarget'
import { apiFetch } from '../api/client'
import { PanelPng } from '../components/PanelPng'
import { captionOf, pngFilename } from '../lib/export-utils'

interface GfPeriod {
  period_start: string
  provisional: boolean
  metrics: Record<string, number | null>
  sample_sizes: Record<string, number | null>
}
interface GfResponse {
  period_type: string
  dimension: string
  dimension_value: string
  since: string
  until: string
  periods: GfPeriod[]
  period_count: number
}
interface GfValuesResponse {
  period_type: string
  dimension: string
  values: string[]
}
interface FailedCase {
  request_id: string
  alnum_request_id: string | null
  city: string
  channel: string
  completed_ist: string
  all_milestones: boolean
  g1: boolean
  g2: boolean
  g3: boolean
  g4: boolean
  g5: boolean
  g6: boolean
  g7: boolean
  g8: boolean
  fail_reasons: string
}
interface FailedCasesResponse {
  period_type: string
  period_start: string
  dimension: string
  dimension_value: string
  signal: string | null
  count: number
  cases: FailedCase[]
}

type PeriodType = 'week' | 'month'
type Dimension = 'overall' | 'city' | 'channel'
type LegacySignalKey = 'g1' | 'g2' | 'g3' | 'g4' | 'g5' | 'g6' | 'g7' | 'g8'
type SignalKey = FlowSignalKey
// Collection-type scope (mig 189) — MULTI-SELECT (Mohan 2026-07-31). Default At-Home only:
// G3 arrival-late only has meaning for At-Home collection. The API sums the selected
// precomputed scopes and recomputes ratio metrics from the summed counts. Orders with no
// recorded collection type are excluded whenever a subset is selected.
type Collection = 'At-Home' | 'In-Clinic' | 'Camps' | 'ServiceHub'
const ALL_COLLECTIONS: Collection[] = ['At-Home', 'In-Clinic', 'Camps', 'ServiceHub']
// Spec 219 preset (Mohan 2026-10-22): the board scope, one click.
const EXCEPT_CAMPS: Collection[] = ['At-Home', 'In-Clinic', 'ServiceHub']
const collectionLabel = (sel: Collection[]): string =>
  sel.length === ALL_COLLECTIONS.length ? 'all collection types' : `${sel.join(' + ')} only`

const DEV_KEY = import.meta.env.VITE_INTERNAL_KEY as string | undefined

// Signal registry — labels lock to spec 061 definitions. G7/G8 responder-based.
const SIGNALS: { key: SignalKey; label: string; note: string; responder: boolean }[] = [
  { key: 'g1', label: 'G1 · Reschedule (Company-caused)', note: 'REASSIGNMENT_REASON internal set', responder: false },
  { key: 'g2', label: 'G2 · Cancellation (Company-caused)', note: 'internal cancel reasons', responder: false },
  { key: 'g3', label: 'G3 · FieldSpecialist late to customer', note: 'CX arrival OT (WBR rule): on-demand slot + 5 min, scheduled slot + 10 min, OTP completion within 30 min, cancelled tasks scored', responder: false },
  { key: 'g4', label: 'Report late (G7 + G8 + unattributed)', note: 'any test report sent after REPORT_ETA (ETA crossed)', responder: false },
  { key: 'g5', label: 'G6 · Sample reject', note: 'REJECTED_AT set on any sample', responder: false },
  { key: 'g6', label: 'G10 · Fatal complaint', note: 'fatal-47 + ADD-list, any VOC medium', responder: false },
  { key: 'g7', label: 'G11 · NPS detractor', note: 'in-app 1–5 survey, score ≤ 3', responder: true },
  { key: 'g8', label: 'G4 · Painful / multiple pricks', note: 'painful prick response or >2 pricks', responder: true },
]

const DIAGNOSTICS: { key: string; label: string }[] = [
  { key: 'd1_transport_late_count', label: 'D1 · Collected → lab drop > logistics TAT' },
  { key: 'd2_accession_wait_count', label: 'D2 · Accession TAT > 30 min (Camps 5 h)' },
  { key: 'd3_count', label: 'D3 · Lab→report > 180 min' },
  { key: 'nonfatal_complaint_count', label: 'Non-fatal complaint' },
]

function fmtPct(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined) return '—'
  return `${Number(v).toFixed(digits)}%`
}
function fmtInt(v: number | null | undefined): string {
  if (v === null || v === undefined) return '—'
  return Number(v).toLocaleString('en-IN')
}

// ISO 8601 week number for a period_start (YYYY-MM-DD, IST date). Used to label
// the trend X-axis as "Wnn" alongside the calendar date. Parsed as UTC-noon so
// the day never rolls across a timezone boundary.
function isoWeek(dateStr: string): number {
  const [y, m, d] = dateStr.split('-').map(Number)
  const dt = new Date(Date.UTC(y, (m || 1) - 1, d || 1))
  const day = (dt.getUTCDay() + 6) % 7 // Mon=0..Sun=6
  dt.setUTCDate(dt.getUTCDate() - day + 3) // to Thursday of this ISO week
  const firstThu = new Date(Date.UTC(dt.getUTCFullYear(), 0, 4))
  const firstDay = (firstThu.getUTCDay() + 6) % 7
  firstThu.setUTCDate(firstThu.getUTCDate() - firstDay + 3)
  return 1 + Math.round((dt.getTime() - firstThu.getTime()) / (7 * 864e5))
}

// Static short-month names — the period_start is a date-only IST string, so we
// label it directly from its month index (no Date/locale/timezone rendering;
// keeps IST-lint happy since this is not a timestamp display).
const _SHORT_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

// "W29 · Jul 13" (week) or "Jul" (month) label for a period_start.
function periodAxisLabel(dateStr: string, periodType: PeriodType): { top: string; bot: string } {
  const [y, m, d] = dateStr.split('-').map(Number)
  const mon = _SHORT_MONTHS[((m || 1) - 1) % 12]
  if (periodType === 'month') return { top: mon, bot: String(y).slice(2) }
  return { top: `W${isoWeek(dateStr)}`, bot: `${mon} ${d}` }
}

/* ══ CLASSIC VIEW — winding-ribbon journey funnel ═════════════════════════════
   The original Golden Flow infographic (restored 2026-07-24). A golden ribbon
   winds through 6 milestone nodes; each defect G1–G8 branches off as a red
   breach callout anchored where it bites, with count + drop-off % of denominator.
   G6/G7 sit in a whole-journey rail (they can break golden anywhere). Selectable
   via the Classic|Flow toggle; the Sankey (below) is the Flow view. ══════════ */

// drop-off % of a breach vs the period denominator (G7/G8 vs responder base is
// still shown as denom-share — the "orders affected" framing the funnel wants).
function breachPct(count: number | null | undefined, denom: number | null | undefined): string {
  if (count == null || !denom) return '—'
  return `${(count / denom * 100).toFixed(1)}%`
}

// Milestone icons — inline SVG paths lifted from the auteur design.
const NODE_ICONS: Record<string, React.ReactNode> = {
  Booking: <><rect x="3" y="5" width="18" height="16" rx="2" /><line x1="3" y1="10" x2="21" y2="10" /><line x1="8" y1="3" x2="8" y2="7" /><line x1="16" y1="3" x2="16" y2="7" /><line x1="8" y1="15" x2="12" y2="15" /></>,
  Payment: <><rect x="2" y="5" width="20" height="14" rx="2" /><line x1="2" y1="10" x2="22" y2="10" /><line x1="6" y1="15" x2="10" y2="15" /></>,
  Arrival: <><path d="M12 21c-4-4.5-7-7.8-7-11a7 7 0 0 1 14 0c0 3.2-3 6.5-7 11z" /><circle cx="12" cy="10" r="2.6" /></>,
  'Sample Collection': <><path d="M12 3.5c3.2 4.2 5.5 7.4 5.5 10.5a5.5 5.5 0 0 1-11 0c0-3.1 2.3-6.3 5.5-10.5z" /><path d="M9.5 14a2.5 2.5 0 0 0 2.5 2.5" /></>,
  'Lab Processing': <><path d="M10 3h4" /><path d="M10 3v6.5L4.8 18a2.4 2.4 0 0 0 2.1 3.5h10.2a2.4 2.4 0 0 0 2.1-3.5L14 9.5V3" /><line x1="7.5" y1="15" x2="16.5" y2="15" /></>,
  Report: <><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" /><path d="M14 3v5h5" /><path d="M9 14.5l2 2 4-4.5" /></>,
}
const WARN_ICO = <svg viewBox="0 0 24 24"><path d="M12 3 22 20H2z" /><line x1="12" y1="10" x2="12" y2="14.5" /><line x1="12" y1="17" x2="12" y2="17.01" /></svg>

const NODES: { name: string; step: number; left: number; top: number; labelLeft: number }[] = [
  { name: 'Booking', step: 1, left: 280, top: 90, labelLeft: 346 },
  { name: 'Payment', step: 2, left: 620, top: 310, labelLeft: 686 },
  { name: 'Arrival', step: 3, left: 280, top: 530, labelLeft: 346 },
  { name: 'Sample Collection', step: 4, left: 620, top: 750, labelLeft: 686 },
  { name: 'Lab Processing', step: 5, left: 280, top: 970, labelLeft: 346 },
  { name: 'Report', step: 6, left: 620, top: 1190, labelLeft: 686 },
]
// Breach callouts anchored where each signal bites (positions from the design).
const BREACHES: { key: string; label: string; left: number; top: number; tag?: string }[] = [
  { key: 'g1', label: 'Company-caused reschedule', left: 8, top: 170 },
  { key: 'g2', label: 'Company-caused cancel', left: 8, top: 292 },
  { key: 'g3', label: 'FieldSpecialist arrived late (CX arrival OT)', left: 8, top: 462 },
  { key: 'g8', label: 'Painful / multiple pricks', left: 330, top: 672, tag: 'among survey responders' },
  { key: 'g5', label: 'Sample rejected', left: 8, top: 902 },
  { key: 'g4', label: 'Report late (ETA crossed)', left: 330, top: 1122 },
]
const RAIL_BREACHES: { key: string; label: string; tag?: string }[] = [
  { key: 'g6', label: 'Fatal VOC complaint' },
  { key: 'g7', label: 'NPS detractor (score ≤3)', tag: 'among responders' },
]
const RIBBON_D = 'M280,90 C280,200 620,200 620,310 C620,420 280,420 280,530 C280,640 620,640 620,750 C620,860 280,860 280,970 C280,1080 620,1080 620,1190'

function Breach({ sigKey, label, tag, m, denom, staticPos, onClick }: {
  sigKey: string; label: string; tag?: string
  m: Record<string, number | null>; denom: number | null | undefined; staticPos?: boolean
  onClick?: () => void
}) {
  const count = m[`${sigKey}_count`]
  return (
    <button type="button" className={`gf-breach${staticPos ? ' gf-breach-static' : ''}`} onClick={onClick}>
      <div className="gf-breach-head">
        <span className="gf-warn">{WARN_ICO}</span>
        <span className="gf-code">{({ g1: 'G1', g2: 'G2', g3: 'G3', g4: 'G7 + G8', g5: 'G6', g6: 'G10', g7: 'G11', g8: 'G4' } as Record<string, string>)[sigKey] ?? sigKey.toUpperCase()}</span>
      </div>
      <div className="gf-blabel">{label}</div>
      <div className="gf-figure">{fmtInt(count)} orders <span className="gf-pct">/ {breachPct(count, denom)}</span></div>
      {tag && <span className="gf-tag">{tag}</span>}
    </button>
  )
}

function GoldenFunnel({ p, periodType, onSignal }: {
  p: GfPeriod; periodType: PeriodType; onSignal: (signal: SignalKey) => void
}) {
  const m = p.metrics
  const denom = m.denominator
  return (
    <div className="gf-card">
      <style>{GF_FUNNEL_CSS}</style>

      {/* header */}
      <div className="gf-eyebrow"><span className="gf-eyebrow-dot" />Northstar Operations · The Golden Flow · {p.period_start} ({periodType})</div>
      <div className="gf-headline">
        <div className="gf-bigstat">{fmtPct(m.golden_pct, 1).replace('%', '')}%<span className="gf-golden-word">GOLDEN</span></div>
        <div className="gf-headsub">
          <strong>{fmtInt(m.golden_count)} of {fmtInt(denom)} orders</strong> had a report sent and fired zero customer-affecting defect signals.
        </div>
      </div>
      <div className="gf-headrule" />

      {/* journey stage — fixed 1064-wide, scaled to column by CSS transform wrapper */}
      <div className="gf-stage-wrap">
        <div className="gf-stage">
          <svg className="gf-wires" viewBox="0 0 1064 1310" width="1064" height="1310" aria-hidden="true">
            <path d={RIBBON_D} fill="none" stroke="#E5F7F1" strokeWidth="40" strokeLinecap="round" />
            <path d={RIBBON_D} fill="none" stroke="#17A578" strokeWidth="16" strokeLinecap="round" />
            <path d={RIBBON_D} fill="none" stroke="#FFFFFF" strokeWidth="3" strokeLinecap="round" strokeDasharray="2 18" opacity="0.9" />
            <g stroke="#D64541" strokeWidth="2" strokeDasharray="5 5" fill="none">
              <path d="M204,222 L300,205 L430,196" /><path d="M204,338 L340,380 L455,420" />
              <path d="M204,516 L232,526" /><path d="M526,738 L568,748" />
              <path d="M204,956 L232,966" /><path d="M526,1178 L568,1188" />
            </g>
            <g fill="#D64541">
              <circle cx="430" cy="196" r="5" /><circle cx="455" cy="420" r="5" /><circle cx="232" cy="526" r="5" />
              <circle cx="568" cy="748" r="5" /><circle cx="232" cy="966" r="5" /><circle cx="568" cy="1188" r="5" />
            </g>
          </svg>

          {NODES.map(n => (
            <div key={n.name}>
              <div className="gf-node" style={{ left: n.left, top: n.top }}>
                <span className="gf-step-no">{n.step}</span>
                <svg viewBox="0 0 24 24">{NODE_ICONS[n.name]}</svg>
              </div>
              <div className="gf-node-label" style={{ left: n.labelLeft, top: n.top }}>
                <div className="gf-kicker">Milestone {n.step}</div>
                <div className="gf-name">{n.name}</div>
              </div>
            </div>
          ))}

          {BREACHES.map(b => (
            <div key={b.key} className="gf-breach-pos" style={{ left: b.left, top: b.top }}>
              <Breach sigKey={b.key} label={b.label} tag={b.tag} m={m} denom={denom} onClick={() => onSignal(b.key as SignalKey)} />
            </div>
          ))}

          <div className="gf-rail">
            <div className="gf-rail-title">Anywhere on<br />the journey</div>
            {RAIL_BREACHES.map(b => (
              <Breach key={b.key} sigKey={b.key} label={b.label} tag={b.tag} m={m} denom={denom} staticPos onClick={() => onSignal(b.key as SignalKey)} />
            ))}
            <div className="gf-rail-note">These two signals can break golden at any point along the path — they span the entire journey.</div>
          </div>
        </div>
      </div>

      {/* diagnostic strip */}
      <div className="gf-diagnostics">
        <div className="gf-diag-cap">Internal delays, customer outcome intact — these never break golden</div>
        <div className="gf-diag-row">
          {DIAGNOSTICS.map(d => (
            <div key={d.key} className="gf-diag-item">
              <div className="gf-d-label">{d.label}</div>
              <div className="gf-d-count">{fmtInt(m[d.key])}</div>
            </div>
          ))}
        </div>
      </div>

      <div className="gf-footer">
        <span>Triangulated from OMS timestamps / VOC complaints / surveys</span>
        <span className="gf-f-rule" />
        <span>defects per 1,000 orders is the unit · G7/G8 among NPS responders ({fmtPct(m.response_rate_pct)})</span>
      </div>
    </div>
  )
}

// Scoped funnel styling — ported from the auteur design, prefixed `gf-` to
// avoid colliding with dashboard globals. The stage keeps the design's fixed
// 1064×1310 coordinate system; gf-stage-wrap scales it down responsively.
const GF_FUNNEL_CSS = `
.gf-card{background:#fff;border:1px solid var(--brand-border);border-radius:12px;padding:32px 28px 24px;font-family:Montserrat,var(--font),sans-serif;color:#2B2B2B;--gf-red:#D64541}
.gf-eyebrow{display:flex;align-items:center;gap:9px;font-size:12px;font-weight:700;letter-spacing:.14em;text-transform:uppercase;color:#F7941D;margin-bottom:14px}
.gf-eyebrow-dot{width:9px;height:9px;border-radius:50%;background:#F7941D}
.gf-headline{display:flex;align-items:flex-end;gap:24px;flex-wrap:wrap}
.gf-bigstat{font-size:76px;font-weight:800;line-height:.95;color:#17A578;letter-spacing:-.02em;white-space:nowrap}
.gf-golden-word{display:block;font-size:24px;font-weight:800;letter-spacing:.28em;color:#2B2B2B;margin-top:6px}
.gf-headsub{max-width:440px;padding-bottom:6px;font-size:15px;line-height:1.5;color:#616262;font-weight:500}
.gf-headsub strong{color:#2B2B2B;font-weight:700}
.gf-headrule{height:6px;border-radius:3px;margin:26px 0 8px;background:linear-gradient(90deg,#E5F7F1 0%,#FFF4E6 100%)}
.gf-stage-wrap{container-type:inline-size;overflow:hidden;margin-top:16px}
.gf-stage{position:relative;width:1064px;height:1310px;transform-origin:top left}
.gf-wires{position:absolute;inset:0;overflow:visible}
.gf-node{position:absolute;width:88px;height:88px;transform:translate(-50%,-50%);background:#F7941D;border-radius:50%;display:flex;align-items:center;justify-content:center;box-shadow:0 0 0 6px #fff,0 0 0 13px #FFF4E6,0 10px 22px rgba(247,148,29,.35);z-index:3}
.gf-node svg{width:40px;height:40px;stroke:#fff;fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.gf-step-no{position:absolute;top:-6px;right:-6px;width:26px;height:26px;border-radius:50%;background:#fff;color:#F7941D;font-size:12px;font-weight:800;display:flex;align-items:center;justify-content:center;box-shadow:0 2px 6px rgba(43,43,43,.18)}
.gf-node-label{position:absolute;transform:translateY(-50%);z-index:3;width:172px}
.gf-kicker{font-size:11px;font-weight:700;letter-spacing:.14em;text-transform:uppercase;color:#17A578;margin-bottom:3px}
.gf-name{font-size:18px;font-weight:700;line-height:1.2;color:#2B2B2B}
.gf-breach-pos{position:absolute;width:196px;z-index:4}
.gf-breach{width:100%;text-align:left;background:#fff;border:1.5px solid var(--gf-red);border-radius:12px;padding:11px 13px;box-shadow:0 6px 16px rgba(214,69,65,.14);cursor:pointer;font-family:inherit}
.gf-breach:hover{box-shadow:0 8px 20px rgba(214,69,65,.2);transform:translateY(-1px)}
.gf-breach:focus-visible{outline:2px solid #F7941D;outline-offset:2px}
.gf-breach-head{display:flex;align-items:center;gap:8px;margin-bottom:5px}
.gf-warn{width:18px;height:18px;flex:none}
.gf-warn svg{width:18px;height:18px;stroke:var(--gf-red);fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.gf-code{font-size:11px;font-weight:800;letter-spacing:.08em;color:#fff;background:var(--gf-red);border-radius:5px;padding:2px 7px}
.gf-blabel{font-size:12.5px;font-weight:600;line-height:1.35;color:#2B2B2B}
.gf-figure{font-size:15px;font-weight:800;color:var(--gf-red);margin-top:6px}
.gf-pct{font-weight:700;font-size:13px}
.gf-tag{display:inline-block;margin-top:6px;font-size:10px;font-weight:600;letter-spacing:.04em;color:#616262;background:#F4F2EF;border-radius:4px;padding:2px 6px}
.gf-rail{position:absolute;right:0;top:30px;bottom:30px;width:208px;z-index:3;border-left:3px solid var(--gf-red);padding-left:18px;display:flex;flex-direction:column;gap:20px}
.gf-rail::before,.gf-rail::after{content:"";position:absolute;left:-3px;width:16px;height:3px;background:var(--gf-red)}
.gf-rail::before{top:0}.gf-rail::after{bottom:0}
.gf-rail-title{font-size:11px;font-weight:800;letter-spacing:.14em;text-transform:uppercase;color:var(--gf-red);line-height:1.5}
.gf-breach-static{position:static;width:100%}
.gf-rail-note{font-size:11px;line-height:1.5;color:#616262;font-weight:500}
.gf-diagnostics{margin-top:32px;background:#F4F2EF;border-radius:14px;padding:20px 24px}
.gf-diag-cap{font-size:12px;font-weight:700;letter-spacing:.1em;text-transform:uppercase;color:#616262;margin-bottom:14px}
.gf-diag-row{display:flex;gap:14px;flex-wrap:wrap}
.gf-diag-item{flex:1;min-width:150px;background:#fff;border-radius:10px;padding:12px 14px;border:1px solid #E7E4DF}
.gf-d-label{font-size:12px;font-weight:600;color:#616262;line-height:1.35}
.gf-d-count{font-size:20px;font-weight:800;color:#616262;margin-top:6px}
.gf-footer{margin-top:20px;display:flex;align-items:center;gap:10px;font-size:12px;font-weight:500;color:#616262;flex-wrap:wrap}
.gf-f-rule{flex:1;min-width:20px;height:1px;background:#E7E4DF}
/* spec 063 (Mohan 2026-07-28: "when we zoom out the golden flow the filter and everything below
   it becomes too small"). The scale factor is 100cqi/1064 — CONTAINER width. Zooming the browser
   out widens the container in CSS px, so the factor grew without bound: the 1064x1310 canvas
   inflated, the wrapper height grew with it, and the filter bar + trend chart below were pushed
   down and dwarfed. min() clamps the factor at 1 so zoom-out can no longer blow the canvas up
   past its design size — it just gains whitespace, and everything below keeps its proportion.
   Zoom-IN (container narrower than 1064) still scales down normally, as before. */
.gf-stage{transform:scale(min(1, calc(100cqi / 1064)))}
.gf-stage-wrap{height:calc(1310px * min(1, calc(100cqi / 1064)))}
`

/* ── Order composition over time — bands = % of NON-GOLDEN orders.
      Per period: X = completed orders, Y = non-golden (X − golden).
      Each G1–G8 band is (defect count ÷ Y) × 100. Defects overlap (one order
      can fire several signals), so a bar can total MORE than 100% — the y-axis
      scales dynamically. Above each bar: Y/X % (non-golden share of all
      completed) and the absolute Y count. Largest mean band sits at the bottom. ── */
const DEFECT_KEYS: LegacySignalKey[] = ['g1', 'g2', 'g3', 'g4', 'g5', 'g6', 'g7', 'g8']
type StackLayerKey = LegacySignalKey | 'other' | 'golden'

const LAYER_COLORS: Record<StackLayerKey, string> = {
  g1: '#F7941D', // brand orange — reschedule
  g2: '#D64541', // red — cancel
  g3: '#E8A838', // amber — arrival late
  g4: '#8B6BB5', // purple — report late
  g5: '#0D9488', // teal — sample reject (green reserved for golden)
  g6: '#9B2C2C', // deep red — fatal VOC
  g7: '#3B82F6', // blue — NPS detractor
  g8: '#EC4899', // pink — painful prick
  other: '#D4D0C8', // residual non-golden
  golden: '#17A578', // ORG green — golden orders (BOTTOM of stack)
}

const LAYER_LABELS: Record<StackLayerKey, string> = {
  g1: 'G1 · Reschedule',
  g2: 'G2 · Cancel',
  g3: 'G3 · FieldSpecialist late to customer',
  g4: 'Report late (G7 + G8 + unattributed)',
  g5: 'G6 · Sample reject',
  g6: 'G10 · Fatal VOC',
  g7: 'G11 · NPS detractor',
  g8: 'G4 · Painful / multi-prick',
  other: 'Other non-golden',
  golden: 'Golden',
}

/** Raw defect count for a signal (null if missing). */
function signalCount(m: Record<string, number | null>, key: SignalKey): number | null {
  const c = m[`${key}_count`]
  return c == null ? null : Number(c)
}

function TrendChart({ periods, periodType, height = 340 }: { periods: GfPeriod[]; periodType: PeriodType; height?: number }) {
  type RawPt = {
    start: string
    provisional: boolean
    /** Y — non-golden orders (denominator − golden_count). null if missing. */
    nonGolden: number | null
    /** Y as % of all completed orders (Y/X). */
    nonGoldenPct: number | null
    /** Defect counts aligned to DEFECT_KEYS. */
    counts: number[]
  }
  type StackPt = RawPt & {
    /** Band heights = % of non-golden orders; may sum past 100 (overlap). */
    slivers: number[]
    cum: number[]
    total: number
  }

  const rawPts: RawPt[] = []
  for (const p of periods) {
    const counts = DEFECT_KEYS.map(k => signalCount(p.metrics, k))
    if (counts.some(v => v == null)) continue
    const denom = p.metrics.denominator
    const goldenCount = p.metrics.golden_count
    const nonGolden = denom != null && goldenCount != null ? Math.max(0, Number(denom) - Number(goldenCount)) : null
    rawPts.push({
      start: p.period_start,
      provisional: p.provisional,
      nonGolden,
      nonGoldenPct: denom != null && Number(denom) > 0 && nonGolden != null ? (nonGolden / Number(denom)) * 100 : null,
      counts: counts as number[],
    })
  }
  if (rawPts.length < 2) {
    return <div style={{ padding: 24, color: 'var(--brand-text-muted)' }}>Not enough periods yet.</div>
  }

  // Band height for defect i: count ÷ Y (non-golden). 0 when Y is 0/unknown.
  const pctOf = (rp: RawPt, i: number) =>
    rp.nonGolden != null && rp.nonGolden > 0 ? (rp.counts[i] / rp.nonGolden) * 100 : 0

  // Defect order in the stack: LARGEST mean %-of-non-golden at the BOTTOM.
  // Fixed for the series so colours don't re-rank period-to-period.
  const defectRank = DEFECT_KEYS.map((key, i) => {
    const mean = rawPts.reduce((s, rp) => s + pctOf(rp, i), 0) / rawPts.length
    return { key, mean, baseIdx: i }
  }).sort((a, b) => b.mean - a.mean)
  const stackKeys = defectRank.map(d => d.key)

  const pts: StackPt[] = rawPts.map(rp => {
    const slivers = defectRank.map(d => pctOf(rp, d.baseIdx))
    const cum: number[] = []
    let run = 0
    for (const v of slivers) {
      run += v
      cum.push(run)
    }
    return { ...rp, slivers, cum, total: run }
  })

  // Y-axis: bars can exceed 100% (overlapping defects) — scale to the tallest.
  const maxTotal = Math.max(...pts.map(p => p.total), 0)
  const yMax = Math.max(100, Math.ceil(maxTotal / 25) * 25)
  const gridVals: number[] = []
  for (let v = 0; v <= yMax; v += 25) gridVals.push(v)

  const W = 100
  const H = 100
  const stepX = W / pts.length
  const barWidth = stepX * 0.72
  const yOf = (v: number) => H - (v / yMax) * H
  const barX = (i: number) => i * stepX + (stepX - barWidth) / 2

  const skip = pts.length <= 8 ? 1 : pts.length <= 16 ? 2 : 4
  const last = pts[pts.length - 1]

  return (
    <div style={{ position: 'relative', width: '100%', padding: '46px 0 4px' }}>
      <div style={{ display: 'flex', gap: 0 }}>
        <div style={{ width: 44, flex: 'none', height: height - 28, position: 'relative', font: '500 12px var(--font-mono)', color: 'var(--brand-text-muted)' }}>
          {gridVals.map(v => (
            <span key={v} style={{ position: 'absolute', right: 4, top: `${yOf(v)}%`, transform: 'translateY(-50%)' }}>
              {v}%
            </span>
          ))}
        </div>
        <div style={{ flex: 1, minWidth: 0, position: 'relative' }}>
          <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" width="100%" height={height - 28}
            style={{ display: 'block', overflow: 'visible' }} role="img"
            aria-label="Stacked columns of defect signals as % of non-golden orders; bars can exceed 100% because defects overlap">
            {gridVals.map(v => (
              <line key={v} x1={0} y1={yOf(v)} x2={W} y2={yOf(v)}
                stroke="var(--brand-border, #E7E4DF)" strokeWidth="0.25" vectorEffect="non-scaling-stroke" />
            ))}
            {pts.map((p, i) => {
              const bits = stackKeys.map((k, si) =>
                `${LAYER_LABELS[k]}: ${p.slivers[si].toFixed(1)}% of non-golden (${fmtInt(p.counts[defectRank[si].baseIdx])} orders)`
              ).join('\n')
              const head = `Non-golden: ${fmtInt(p.nonGolden)} of completed${p.nonGoldenPct != null ? ` (${p.nonGoldenPct.toFixed(1)}%)` : ''}`
              return (
                <g key={p.start}>
                  {stackKeys.map((k, si) => {
                    const base = si === 0 ? 0 : p.cum[si - 1]
                    const value = p.slivers[si]
                    if (value <= 0) return null
                    return <rect key={k} x={barX(i)} y={yOf(base + value)} width={barWidth} height={value}
                      fill={LAYER_COLORS[k]} fillOpacity={0.88} />
                  })}
                  {p.provisional && p.total > 0 && <rect x={barX(i)} y={yOf(p.total)} width={barWidth} height={p.total} fill="none" stroke="#2B2B2B"
                    strokeWidth="0.45" strokeDasharray="1.5 1.5" vectorEffect="non-scaling-stroke" opacity={0.55} />}
                  <rect x={barX(i)} y={0} width={barWidth} height={H} fill="transparent">
                    <title>{`${p.start}${p.provisional ? ' (provisional)' : ''}\n${head}\n${bits}`}</title>
                  </rect>
                </g>
              )
            })}
          </svg>
          {/* Above-bar labels — HTML overlay (crisp text; the SVG is
              non-uniformly scaled, so text inside it would distort). Each bar:
              Y/X % (non-golden share of completed) over the absolute Y count. */}
          <div style={{ position: 'absolute', left: 0, right: 0, top: 0, height: height - 28, pointerEvents: 'none' }} aria-hidden="true">
            {pts.map((p, i) => (
              <span key={`hd-${p.start}`} style={{
                position: 'absolute',
                left: `${barX(i) + barWidth / 2}%`,
                top: `${yOf(p.total)}%`,
                transform: 'translate(-50%, -115%)',
                display: 'flex', flexDirection: 'column', alignItems: 'center', lineHeight: 1.2,
                whiteSpace: 'nowrap',
              }}>
                <span style={{ font: '700 13px var(--font)', color: '#C2410C', background: 'rgba(255,255,255,0.82)', borderRadius: 3, padding: '0 2px' }}>
                  {p.nonGoldenPct != null ? `${p.nonGoldenPct.toFixed(1)}%` : '—'}
                </span>
                <span style={{ font: '600 12px var(--font-mono)', color: 'var(--brand-text-muted)', background: 'rgba(255,255,255,0.82)', borderRadius: 3, padding: '0 2px' }}>
                  {fmtInt(p.nonGolden)}
                </span>
              </span>
            ))}
          </div>
          {/* X-axis — one equal-width grid track per bar so labels center on
              their bar even at narrow (A4-probe) widths. nowrap on both lines:
              wrapped dates used to collide with the caption below. */}
          <div style={{ display: 'grid', gridTemplateColumns: `repeat(${pts.length}, minmax(0, 1fr))`, marginTop: 4 }}>
            {pts.map((p, i) => {
              const ax = periodAxisLabel(p.start, periodType)
              // ≤14 bars: label every period; above that thin out for overlap.
              const show = pts.length <= 14 || i === 0 || i === pts.length - 1 || i % skip === 0
              return (
                <span key={p.start} style={{
                  visibility: show ? 'visible' : 'hidden',
                  display: 'flex', flexDirection: 'column', alignItems: 'center', lineHeight: 1.25,
                  whiteSpace: 'nowrap', overflow: 'hidden',
                }}>
                  <span style={{ font: '700 15px var(--font)', color: 'var(--brand-text)', whiteSpace: 'nowrap' }}>{ax.top}</span>
                  <span style={{ font: '500 13px var(--font-mono)', color: 'var(--brand-text-muted)', whiteSpace: 'nowrap' }}>{ax.bot}</span>
                </span>
              )
            })}
          </div>
          <div style={{ font: '600 12px var(--font)', letterSpacing: '0.04em', textTransform: 'uppercase', color: 'var(--brand-text-muted)', textAlign: 'center', marginTop: 8 }}>
            {periodType === 'week' ? 'ISO week · week-start date' : 'Month'}
          </div>
        </div>
      </div>

      {/* Legend — bottom of stack → top (largest defect band first) */}
      <div style={{ marginTop: 14, paddingLeft: 44 }} aria-label="Order composition legend">
        <div style={{ font: '600 12px var(--font)', letterSpacing: '0.06em', textTransform: 'uppercase', color: 'var(--brand-text-muted)', marginBottom: 6 }}>
          Legend · bottom → top · bands = % of non-golden orders
        </div>
        {last.total > 0 && (
          <div style={{ display: 'flex', height: 12, borderRadius: 3, overflow: 'hidden', border: '1px solid var(--brand-border, #E7E4DF)' }}>
            {stackKeys.map((k, si) => {
              const w = last.slivers[si]
              if (w <= 0) return null
              const wNorm = (w / last.total) * 100
              return (
                <span key={k} title={`${LAYER_LABELS[k]} · ${w.toFixed(1)}% of non-golden (${last.start})`}
                  style={{ width: `${wNorm}%`, background: LAYER_COLORS[k], minWidth: wNorm < 1.5 ? 2 : undefined }} />
              )
            })}
          </div>
        )}
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 14px', marginTop: 10 }}>
          {stackKeys.map(k => (
            <span key={k} style={{ display: 'inline-flex', alignItems: 'center', gap: 6, font: '600 13px var(--font)', color: 'var(--brand-text)', whiteSpace: 'nowrap' }}>
              <span style={{ width: 13, height: 13, borderRadius: 2, background: LAYER_COLORS[k], flex: 'none' }} />
              {LAYER_LABELS[k]}
            </span>
          ))}
        </div>
      </div>
    </div>
  )
}

function failedCasesUrl(
  selected: GfPeriod,
  periodType: PeriodType,
  dimension: Dimension,
  dimensionValue: string,
  collections: Collection[],
  signal?: SignalKey | null,
  csv = false,
): string {
  const qs = new URLSearchParams({
    period_type: periodType,
    period_start: selected.period_start,
    dimension,
  })
  if (dimension !== 'overall') qs.set('dimension_value', dimensionValue)
  if (signal) qs.set('signal', signal)
  // Always explicit: even all-four differs from '_all_' (orders with no recorded
  // collection type only count under '_all_'), and the drilldown must match the rollup.
  qs.set('collection', collections.join(','))
  return `/voc-complaints/v1/metrics/golden-flow/failed-cases${csv ? '.csv' : ''}?${qs.toString()}`
}

// Always fetch → blob → object-URL download (dev AND prod). A plain
// `<a href download>` to the CSV endpoint was unreliable in prod: the auth-gate
// can 302 the top-level navigation and the browser opens a blank tab instead of
// downloading. Fetching keeps auth (cookie in prod, X-Internal-Key in dev),
// verifies the 200, and forces a real file save. Returns the saved filename
// (parsed from Content-Disposition) so the caller can confirm to the user.
async function downloadCsv(url: string): Promise<string> {
  const headers: Record<string, string> = {}
  if (import.meta.env.DEV && DEV_KEY) headers['X-Internal-Key'] = DEV_KEY
  const res = await fetch(url, { headers, credentials: 'same-origin', redirect: 'manual' })
  if (res.type === 'opaqueredirect' || res.status === 401) {
    throw new Error('Session expired — reload and sign in, then retry the download.')
  }
  if (!res.ok) throw new Error(`CSV ${res.status}`)

  // Filename from Content-Disposition (server sets it); fall back to a default.
  const cd = res.headers.get('content-disposition') || ''
  const m = /filename="?([^"]+)"?/.exec(cd)
  const filename = m?.[1] || 'golden_flow_failed_cases.csv'

  const blob = await res.blob()
  const objectUrl = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = objectUrl
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(objectUrl)
  return filename
}

// CSV download button with idle → downloading → downloaded/error status, so the
// user always sees that a download started/finished (files land silently in the
// browser's download tray otherwise).
function CsvDownloadButton({ url, label, style }: {
  url: string; label: string; style?: React.CSSProperties
}) {
  const [status, setStatus] = useState<'idle' | 'busy' | 'done' | 'error'>('idle')
  const onClick = () => {
    setStatus('busy')
    downloadCsv(url)
      .then(() => {
        setStatus('done')
        window.setTimeout(() => setStatus('idle'), 2500)
      })
      .catch(() => {
        setStatus('error')
        window.setTimeout(() => setStatus('idle'), 4000)
      })
  }
  const text = status === 'busy' ? 'Downloading…'
    : status === 'done' ? 'Downloaded ✓'
    : status === 'error' ? 'Download failed — retry'
    : label
  const color = status === 'error' ? 'var(--brand-red, #D64541)'
    : status === 'done' ? 'var(--brand-green, #17A578)'
    : 'var(--brand-orange, #C2410C)'
  return (
    <button type="button" onClick={onClick} disabled={status === 'busy'}
      style={{ ...clearBtnStyle, color, cursor: status === 'busy' ? 'wait' : 'pointer', ...style }}>
      {status === 'busy' && <span className="gf-spinner" style={{ width: 11, height: 11, marginRight: 6, verticalAlign: '-1px' }} aria-hidden="true" />}
      {text}
    </button>
  )
}

function FailedCasesPanel({
  selected,
  periodType,
  dimension,
  dimensionValue,
  collections,
  signal,
  onClose,
}: {
  selected: GfPeriod
  periodType: PeriodType
  dimension: Dimension
  dimensionValue: string
  collections: Collection[]
  signal: SignalKey
  onClose: () => void
}) {
  const [data, setData] = useState<FailedCasesResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const rootRef = useRef<HTMLDivElement>(null)
  const signalLabel = ({ late_arrival_lab: 'G5 · Late arrival to lab', lab_delay: 'G7 · Delay in lab', delivery_delay: 'G8 · Report late within lab allowance', saved_by_lab: 'G9 · Late arrivals saved by lab', timing_unknown: 'Report late · timing unavailable' } as Partial<Record<SignalKey, string>>)[signal] ?? SIGNALS.find(s => s.key === signal)?.label ?? signal.toUpperCase()
  const jsonUrl = failedCasesUrl(selected, periodType, dimension, dimensionValue, collections, signal)
  const csvUrl = failedCasesUrl(selected, periodType, dimension, dimensionValue, collections, signal, true)

  // The panel renders below the funnel — far below the fold. Scroll it into
  // view when it opens or the signal changes so the click visibly does
  // something. Deferred to the next frame so the ref is attached and the panel
  // has laid out before we scroll (a mount-time scroll targets a 0-height node
  // and lands short). Runs on signal change; the fetch re-render below doesn't
  // re-trigger it.
  useEffect(() => {
    const id = window.setTimeout(() => {
      rootRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }, 60)
    return () => window.clearTimeout(id)
  }, [signal])

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(null)
    apiFetch<FailedCasesResponse>(jsonUrl)
      .then(r => { if (!cancelled) setData(r) })
      .catch(e => { if (!cancelled) setError(String((e as Error)?.message ?? e)) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [jsonUrl])

  return (
    <div ref={rootRef} style={{ background: '#fff', border: '2px solid var(--brand-orange, #F7941D)', borderRadius: 8, overflow: 'hidden', scrollMarginTop: 12, boxShadow: '0 6px 20px rgba(247,148,29,.18)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '12px 16px', borderBottom: '1px solid var(--brand-border)' }}>
        <div style={{ minWidth: 0 }}>
          <div style={{ font: '700 14px var(--font)', color: 'var(--brand-text)' }}>{signalLabel}</div>
          <div className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>
            {selected.period_start} · {collectionLabel(collections)} · {dimension === 'overall' ? 'overall' : `${dimension}: ${dimensionValue}`} · {fmtInt(data?.count)} orders
          </div>
        </div>
        <CsvDownloadButton url={csvUrl} label="Download this signal (CSV)" style={{ marginLeft: 'auto' }} />
        <button type="button" onClick={onClose} style={clearBtnStyle}>close</button>
      </div>
      {loading && <div style={{ padding: 16, color: 'var(--brand-text-muted)' }}>Loading orders…</div>}
      {error && <div style={{ padding: 16 }}><ErrorBanner size="full" message="Couldn't load orders" detail={error} /></div>}
      {!loading && !error && (
        <div style={{ overflowX: 'auto', maxHeight: 360 }}>
          <table style={{ width: '100%', borderCollapse: 'collapse' }}>
            <thead>
              <tr>
                <th style={hStyle('left')}>Request</th>
                <th style={hStyle('left')}>City</th>
                <th style={hStyle('left')}>Channel</th>
                <th style={hStyle('left')}>Completed</th>
                <th style={hStyle('left')}>Signals</th>
              </tr>
            </thead>
            <tbody>
              {(data?.cases ?? []).map(row => (
                <tr key={row.request_id} style={{ borderBottom: '1px solid var(--brand-border-soft)' }}>
                  <td style={cStyle('left')}>{row.alnum_request_id || row.request_id}</td>
                  <td style={cStyle('left')}>{row.city}</td>
                  <td style={cStyle('left')}>{row.channel}</td>
                  <td style={cStyle('left')}>{row.completed_ist}</td>
                  <td style={cStyle('left', 'var(--brand-text-muted)')}>{row.fail_reasons}</td>
                </tr>
              ))}
              {data?.cases.length === 0 && (
                <tr><td colSpan={5} style={{ padding: 16, color: 'var(--brand-text-muted)' }}>No orders for this signal.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

type GfView = 'flow' | 'classic' | 'path'
const GF_VIEW_KEY = 'gf-view'

export function GoldenFlow() {
  const [periodType, setPeriodType] = useState<PeriodType>('week')
  // Which diagram renders: 'flow' = Sankey (default), 'classic' = winding-ribbon
  // journey funnel. Persisted so the choice sticks across reloads.
  const [view, setView] = useState<GfView>(() => {
    const v = typeof localStorage !== 'undefined' ? localStorage.getItem(GF_VIEW_KEY) : null
    return v === 'classic' || v === 'path' ? v : 'flow'
  })
  const [dimension, setDimension] = useState<Dimension>('overall')
  const [dimensionValue, setDimensionValue] = useState<string>('')
  // Page-wide collection-type scope, multi-select. Defaults to At-Home only (not
  // persisted): G3 arrival-late is only meaningful for At-Home, so the headline
  // number should read At-Home unless deliberately widened. At least one stays on.
  const [collections, setCollections] = useState<Collection[]>(['At-Home'])
  const collectionParam = collections.join(',')
  const toggleCollection = (c: Collection) =>
    setCollections(prev => {
      const next = prev.includes(c) ? prev.filter(x => x !== c) : [...prev, c]
      if (next.length === 0) return prev // never allow an empty scope
      return ALL_COLLECTIONS.filter(x => next.includes(x)) // canonical order
    })
  const [values, setValues] = useState<string[]>([])
  const [data, setData] = useState<GfResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  // Which period the funnel + DPMO table show. '' = follow latest settled.
  const [selectedStart, setSelectedStart] = useState<string>('')
  // Optional date-range bound on the series fetch ('' = API default lookback).
  const [since, setSince] = useState<string>('')
  const [until, setUntil] = useState<string>('')
  const [drillSignal, setDrillSignal] = useState<SignalKey | null>(null)
  // Whole-page snapshot root for A4-portrait PNG (excludes the nav shell).
  const pageRef = useRef<HTMLDivElement>(null)
  // Per-chart snapshot roots — flow diagram card + trend (composition) card.
  const flowRef = useRef<HTMLDivElement>(null)
  const trendRef = useRef<HTMLDivElement>(null)
  // Guided-tour spotlight anchors + replay trigger (GoldenFlowTour).
  const kpiRef = useRef<HTMLDivElement>(null)
  const pillsRef = useRef<HTMLDivElement>(null)
  const exportsRef = useRef<HTMLSpanElement>(null)
  const [tourSignal, setTourSignal] = useState(0)
  // Month picked on Path to 91%, for the page PNG's name and caption.
  const [pathMonth, setPathMonth] = useState('')

  // Filter values feed — refetch when the dimension family changes.
  useEffect(() => {
    if (dimension === 'overall') { setValues([]); setDimensionValue(''); return }
    let cancelled = false
    apiFetch<GfValuesResponse>(`/voc-complaints/v1/metrics/golden-flow/values?period_type=${periodType}&dimension=${dimension}`)
      .then(r => {
        if (cancelled) return
        setValues(r.values)
        setDimensionValue(v => (v && r.values.includes(v) ? v : (r.values[0] ?? '')))
      })
      .catch(e => { if (!cancelled) setError(String((e as Error)?.message ?? e)) })
    return () => { cancelled = true }
  }, [dimension, periodType])

  // Series fetch. AbortController cancels the in-flight request when a filter
  // changes mid-flight (rapid date-input edits / select churn) so stacked
  // requests don't race — the newest filter always wins, and the network isn't
  // clogged by superseded reads.
  useEffect(() => {
    if (dimension !== 'overall' && !dimensionValue) return // waiting for values feed
    const ctrl = new AbortController()
    setLoading(true)
    setError(null)
    const dv = dimension === 'overall' ? '' : `&dimension_value=${encodeURIComponent(dimensionValue)}`
    const range = `${since ? `&since=${since}` : ''}${until ? `&until=${until}` : ''}`
    const coll = `&collection=${encodeURIComponent(collectionParam)}`
    apiFetch<GfResponse>(`/voc-complaints/v1/metrics/golden-flow?period_type=${periodType}&dimension=${dimension}${dv}${range}${coll}`, ctrl.signal)
      .then(r => { setData(r); setSelectedStart('') }) // reset picker to latest on refetch
      .catch(e => {
        if ((e as { name?: string })?.name === 'AbortError') return // superseded — ignore
        console.error('[GoldenFlow] fetch failed:', e)
        setError(String((e as Error)?.message ?? e))
      })
      .finally(() => { if (!ctrl.signal.aborted) setLoading(false) })
    return () => { ctrl.abort() }
  }, [periodType, dimension, dimensionValue, since, until, collectionParam])

  const periods = useMemo(() => data?.periods ?? [], [data])
  const settled = useMemo(() => periods.filter(p => !p.provisional), [periods])
  const latest = settled[settled.length - 1]           // latest SETTLED (stable)
  const newest = periods[periods.length - 1]           // newest of all (may be provisional)
  // LAST COMPLETE period — the one the user means by "last week" (Mohan 2026-07-28).
  // Distinct from `latest`: `provisional` marks a period as still-SETTLING for ~7 days after it
  // ENDS (late reports/complaints/surveys keep arriving), so on 2026-07-28 the week of 07-20 has
  // finished but still reads provisional — and defaulting to `latest` showed 07-13, a week older
  // than asked. This picks the newest period whose END is in the past: complete, even if its
  // numbers may still tick up. The provisional badge already communicates that.
  const lastComplete = useMemo(() => {
    const today = istDateKey(new Date().toISOString()) // ist-lint-exempt: non-display — intermediate instant for India-day period completion.
    const ended = periods.filter(p => {
      const start = new Date(p.period_start + 'T00:00:00Z')
      const end = new Date(start)
      if (periodType === 'month') end.setUTCMonth(end.getUTCMonth() + 1)
      else end.setUTCDate(end.getUTCDate() + 7)
      return end.toISOString().slice(0, 10) <= today // ist-lint-exempt: non-display — compare date-only exclusive boundary to India day.
    })
    return ended[ended.length - 1]
  }, [periods, periodType])
  // The period the funnel + table render. Default = the latest SETTLED period — i.e. LAST WEEK,
  // never the in-flight one (Mohan 2026-07-28: "don't show incomplete week", "show only last
  // week"). This REVERSES the 2026-07-07 default (newest-even-if-provisional): a partial week
  // reads as a real drop in golden %, and under spec 063's report-sent bucketing the current
  // week is doubly incomplete because late reports are still landing in it.
  // `newest` remains the fallback so a series with NO settled period still renders something.
  // The picker still reaches every period, provisional included.
  const selected = useMemo(
    () =>
      (selectedStart ? periods.find(p => p.period_start === selectedStart) : undefined) ??
      lastComplete ??
      latest ??
      newest,
    [selectedStart, periods, newest, latest, lastComplete],
  )
  // WoW/MoM delta = selected vs the period immediately before it (in full series).
  const selIdx = selected ? periods.findIndex(p => p.period_start === selected.period_start) : -1
  const prev = selIdx > 0 ? periods[selIdx - 1] : undefined
  // spec 063: derive the KPI % the SAME way the Sankey card does (golden_count / denominator)
  // instead of reading m.golden_pct, so the page-level number, the card header, and the chart
  // terminal cannot disagree. Falls back to golden_pct only when the counts are absent.
  const pctOf = (p?: GfPeriod): number | null => {
    if (!p) return null
    const denom = Number(p.metrics.denominator ?? 0)
    const g = p.metrics.golden_count
    if (denom > 0 && g != null) return Number(g) / denom * 100
    return p.metrics.golden_pct ?? null
  }
  const selectedPct = pctOf(selected)
  const prevPct = pctOf(prev)
  const delta = selectedPct !== null && prevPct !== null ? selectedPct - prevPct : null
  const allFailedCsvUrl = selected ? failedCasesUrl(selected, periodType, dimension, dimensionValue, collections, null, true) : ''
  // PNG names and captions (T-26): every image says which view, period and scope it shows.
  const pngName = (part: string) => pngFilename(
    'golden-flow', part, periodType, selected?.period_start ?? '',
    collections.length === ALL_COLLECTIONS.length ? 'all-collections' : collections.join('+'),
    dimension === 'overall' ? 'overall' : `${dimension}-${dimensionValue || 'all'}`,
  )
  const shareCaption = captionOf(
    'Golden Flow', view === 'classic' ? 'Classic' : 'Flow',
    selected && `${periodType === 'week' ? 'week of' : 'month of'} ${selected.period_start}${selected.provisional ? ' (provisional)' : ''}`,
    collectionLabel(collections), dimension === 'overall' ? 'overall' : `${dimension}: ${dimensionValue}`,
  )
  // The path view picks its own month and covers all cities and channels.
  const pageCaption = view === 'path'
    ? captionOf('Golden Flow', `Path to ${GF_TARGET_PCT}%`, pathMonth && monthLabel(pathMonth), collectionLabel(collections), 'all cities and channels')
    : shareCaption
  const pageName = view === 'path'
    ? pngFilename('golden-flow-path-page', ...(pathMonth ? [pathMonth.slice(0, 7)] : []), ...collections)
    : pngName('page')

  return (
    <AppShell active="gf" dense>
      {/* Data-reliability disclaimer (Mohan 2026-10-17). The date is CONNECTOR_DROP_FROM_IST in
          src/lib/golden_flow_evidence.py — change both together. */}
      <div role="note" style={{ padding: '8px 24px', background: 'var(--brand-orange-soft, #FEF3E2)', color: 'var(--brand-orange, #C2410C)', font: '600 12px var(--font)', borderBottom: '1px solid var(--brand-border)' }}>
        Calculations are reliable from 16 October 2026. Earlier periods are directional: logistics before that date
        is timed to the lab accession scan, not the RL connector drop, and weeks stored before this change used the
        previous arrival and logistics rules.
      </div>
      {/* KPI header */}
      <div ref={kpiRef} style={{ padding: '18px 24px', background: '#fff', borderBottom: '1px solid var(--brand-border)' }}>
        <div style={{ display: 'flex', alignItems: 'baseline', gap: 16, flexWrap: 'wrap' }}>
          <div>
            <div className="ty-caption" style={{ color: 'var(--brand-text-muted)', textTransform: 'uppercase', letterSpacing: '0.05em', font: '600 11px var(--font)' }}>
              Golden Flow · {periodType} · {collectionLabel(collections)}
              {selected ? ` · ${selected.period_start}${selected.provisional ? ' (provisional)' : ''}` : ''}
            </div>
            <div style={{ font: '700 34px/1.15 var(--font)', letterSpacing: '-0.02em' }}>
              {fmtPct(selectedPct)}
              {delta !== null && (
                <span style={{ marginLeft: 10, font: '600 14px var(--font-mono)', color: delta >= 0 ? 'var(--brand-green, #17A578)' : 'var(--brand-red, #D64541)' }}>
                  {delta >= 0 ? '▲' : '▼'} {Math.abs(delta).toFixed(1)}pp {periodType === 'week' ? 'WoW' : 'MoM'}
                </span>
              )}
              {selected?.provisional && (
                <span style={{ marginLeft: 10, padding: '3px 9px', borderRadius: 999, background: 'var(--brand-orange-soft, #FEF3E2)', color: 'var(--brand-orange, #C2410C)', font: '600 11px var(--font)', verticalAlign: 'middle' }}
                  title="Current period — still settling. Late reports, complaints and surveys arrive over ~30 days, so this number will rise.">
                  provisional · still settling
                </span>
              )}
            </div>
          </div>
          <span className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>
            {selected ? `denominator ${fmtInt(selected.metrics.denominator)} ${collectionLabel(collections)} orders · zero of 8 defect signals = golden` : ''}
          </span>
        </div>
        {/* Filters */}
        <div style={{ display: 'flex', gap: 10, marginTop: 14, alignItems: 'center', flexWrap: 'wrap' }}>
          {/* Diagram toggle — Flow (Sankey) default, Classic (journey funnel). */}
          <div role="tablist" aria-label="Diagram view" style={viewToggleWrap}>
            {(['flow', 'classic', 'path'] as GfView[]).map(v => (
              <button key={v} type="button" role="tab" aria-selected={view === v}
                onClick={() => { setView(v); try { localStorage.setItem(GF_VIEW_KEY, v) } catch { /* private mode */ } }}
                style={view === v ? viewToggleActive : viewToggleBtn}
                title={v === 'flow' ? 'Sankey — where orders are lost, by defect' : v === 'classic' ? 'Journey funnel — winding path through 6 milestones' : 'Monthly gap to target, leak changes and a plan to close it'}>
                {v === 'flow' ? 'Flow' : v === 'classic' ? 'Classic' : `Path to ${GF_TARGET_PCT}%`}
              </button>
            ))}
          </div>
          <select value={periodType} onChange={e => setPeriodType(e.target.value as PeriodType)} style={selStyle}>
            <option value="week">Weekly (ISO Mon–Sun IST)</option>
            <option value="month">Monthly</option>
          </select>
          {/* Page-wide collection-type scope — MULTI-SELECT pills; applies to KPI, flow,
              trend, drilldowns. Default At-Home: G3 arrival-late is only meaningful for
              At-Home. At least one pill always stays on. */}
          <div ref={pillsRef} role="group" aria-label="Collection-type scope (multi-select)" style={viewToggleWrap}
            title="Collection-type scope for the whole page — click to toggle, several can be on. G3 arrival-late only has meaning for At-Home collection — ServiceHub / In-Clinic / Camps dilute it, so At-Home is the default.">
            {(() => {
              const on = collections.join() === EXCEPT_CAMPS.join()
              return (
                <button type="button" aria-pressed={on} onClick={() => setCollections(EXCEPT_CAMPS)}
                  style={on ? viewToggleActive : viewToggleBtn} title="At-Home, In-Clinic and ServiceHub">
                  All except Camps
                </button>
              )
            })()}
            {ALL_COLLECTIONS.map(c => {
              const on = collections.includes(c)
              return (
                <button key={c} type="button" aria-pressed={on}
                  onClick={() => toggleCollection(c)}
                  style={on ? viewToggleActive : viewToggleBtn}>
                  {c}
                </button>
              )
            })}
          </div>
          <select value={dimension} onChange={e => setDimension(e.target.value as Dimension)} style={selStyle}
            disabled={view === 'path'} title={view === 'path' ? 'Path to target covers all cities and channels' : undefined}>
            <option value="overall">Overall</option>
            <option value="city">By city</option>
            <option value="channel">By channel</option>
          </select>
          {dimension !== 'overall' && (
            <select value={dimensionValue} onChange={e => setDimensionValue(e.target.value)} style={selStyle}>
              {values.map(v => <option key={v} value={v}>{v}</option>)}
            </select>
          )}
          {/* Which period the funnel + table show. Newest first; provisional tagged. */}
          {periods.length > 0 && (
            <select value={selectedStart || (selected?.period_start ?? '')}
              onChange={e => setSelectedStart(e.target.value)} style={selStyle}
              title={`Pick which ${periodType} to inspect`}>
              {[...periods].reverse().map(p => (
                <option key={p.period_start} value={p.period_start}>
                  {p.period_start}{p.provisional ? ' · provisional' : ''}
                </option>
              ))}
            </select>
          )}
          {/* Date-range bound on the series (native inputs; API clamps span). */}
          <label style={dateWrapStyle}>from
            <input type="date" value={since} max={until || undefined}
              onChange={e => setSince(e.target.value)} style={dateStyle} />
          </label>
          <label style={dateWrapStyle}>to
            <input type="date" value={until} min={since || undefined}
              onChange={e => setUntil(e.target.value)} style={dateStyle} />
          </label>
          {(since || until) && (
            <button onClick={() => { setSince(''); setUntil('') }} style={clearBtnStyle}
              title="Clear date range">clear</button>
          )}
          {/* Export cluster — one span so the guided tour can spotlight it whole. */}
          <span ref={exportsRef} style={{ display: 'inline-flex', alignItems: 'center', gap: 10 }}>
          {selected && (
            <CsvDownloadButton url={allFailedCsvUrl} label="Download failed cases (CSV)" />
          )}
          {selected && (
            <>
              <PanelPng target={pageRef} page="a4-portrait" label="Page PNG (A4)" style={toolbarPngStyle}
                name="the whole Golden Flow page on one A4 sheet" filename={`${pageName}-a4`} caption={pageCaption} />
              <PanelPng target={pageRef} label="Page PNG (full)" style={toolbarPngStyle}
                name="the whole Golden Flow page, full length" filename={`${pageName}-full`} caption={pageCaption} />
            </>
          )}
          </span>
          {/* Replay the guided tour (GoldenFlowTour auto-opens on first visit). */}
          <button type="button" onClick={() => setTourSignal(v => v + 1)}
            title="Replay the Golden Flow tour" aria-label="Replay the Golden Flow tour"
            style={{ width: 26, height: 26, borderRadius: '50%', border: '1px solid var(--brand-border)', background: '#fff', color: 'var(--brand-text-muted)', font: '700 13px var(--font)', cursor: 'pointer', lineHeight: 1 }}>
            ?
          </button>
          {/* Inline "updating" spinner — shows on every filter refetch while the
              prior funnel/trend/table stay mounted below, so the page doesn't
              blank + re-flow on each change. */}
          {loading && periods.length > 0 && (
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, marginLeft: 12, color: 'var(--brand-text-muted)', font: '600 11px var(--font)' }}>
              <span className="gf-spinner" aria-hidden="true" />
              updating…
            </span>
          )}
          {selected && (
            <span style={{ marginLeft: 'auto', padding: '4px 10px', borderRadius: 999, background: 'var(--brand-orange-soft, #FEF3E2)', color: 'var(--brand-orange, #C2410C)', font: '600 11px var(--font)' }}
              title="G4/G11 measure only NPS responders — low response rate biases them; read with the response rate.">
              NPS response rate {fmtPct(selected.metrics.response_rate_pct)} · G4/G11 among responders
            </span>
          )}
        </div>
      </div>

      <style>{GF_SPINNER_CSS}</style>
      {/* First-run guided wizard + "?" replay. Anchors: KPI card, collection pills,
          flow card, trend card, export cluster. */}
      <GoldenFlowTour openSignal={tourSignal}
        targets={{ kpi: kpiRef, pills: pillsRef, flow: flowRef, trend: trendRef, exports: exportsRef }} />
      {/* pageRef = whole-page PNG target (A4 portrait). Toolbar stays outside. */}
      <div ref={pageRef} style={{ padding: 16, display: 'grid', gap: 16, position: 'relative', background: 'var(--brand-bg, #F4F2EF)' }}>
        {/* First load only (no prior data): full-panel spinner. Refetches keep
            the prior data visible + use the inline toolbar spinner above. */}
        {loading && periods.length === 0 && (
          <div style={{ padding: 24, display: 'flex', alignItems: 'center', gap: 10, color: 'var(--brand-text-muted)' }}>
            <span className="gf-spinner" aria-hidden="true" />
            Loading golden flow…
          </div>
        )}
        {error && <ErrorBanner size="full" message="Couldn't load golden flow" detail={error} />}
        {!loading && !error && periods.length === 0 && (
          <div style={{ padding: '32px 18px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>
            <div className="ty-caption">No rollups yet — golden_flow_sync runs daily 08:00 IST.</div>
          </div>
        )}

        {/* Spec 219: Path to target — monthly, own fetch, all cities and channels; it does not
            depend on the weekly series below loading. */}
        {view === 'path' && <GoldenFlowTarget collections={collections} onMonth={setPathMonth} />}
        {/* Keep content mounted during a refetch (loading && periods present) so
            filters feel instant — the inline spinner signals the update. */}
        {!error && periods.length > 0 && (
          <>
            {view !== 'path' && <>
            {/* Sankey includes the defect table; stacks on narrow viewports. */}
            {selected && (
              <>
                <div className="gf-funnel-row" ref={flowRef} data-png-panel style={{ position: 'relative' }}>
                  {view === 'classic'
                    ? <GoldenFunnel p={selected} periodType={periodType} onSignal={setDrillSignal} />
                    : <GoldenSankey p={selected} periodType={periodType} onSignal={setDrillSignal} />}
                  <PanelPng name={view === 'classic' ? 'the journey funnel' : 'the flow diagram'} filename={pngName(view === 'classic' ? 'funnel' : 'flow')} caption={shareCaption} />
                </div>
              </>
            )}

            {selected && drillSignal && (
              <FailedCasesPanel
                selected={selected}
                periodType={periodType}
                dimension={dimension}
                dimensionValue={dimensionValue}
                collections={collections}
                signal={drillSignal}
                onClose={() => setDrillSignal(null)}
              />
            )}

            {/* Order composition — defect bands as % of non-golden orders */}
            <div ref={trendRef} data-png-panel style={{ position: 'relative', background: '#fff', border: '1px solid var(--brand-border)', borderRadius: 8, padding: 16 }}>
              <PanelPng name="order composition over time" filename={pngName('trend')} caption={shareCaption} />
              <div style={{ font: '600 13px var(--font)', marginBottom: 2, paddingRight: 76 }}>
                Order composition over time
                <span style={{ marginLeft: 8, font: '500 11px var(--font)', color: 'var(--brand-text-muted)' }}>
                  {collectionLabel(collections)} · bands = % of non-golden orders · largest band at bottom · dashed = provisional
                </span>
              </div>
              <div style={{ font: '500 11px var(--font)', color: 'var(--brand-text-muted)', marginBottom: 8 }}>
                Each band is that defect’s count ÷ non-golden orders (Y) for the period. Defects overlap — one order can fire several signals — so a bar can total more than 100%.
                Above each bar: non-golden share of all completed orders (Y/X %) and the absolute non-golden count (Y).
              </div>
              {/* Weekly view: last 12 ISO weeks only (full history gets unreadable).
                  Month view keeps the full series. */}
              <TrendChart periods={periodType === 'week' ? periods.slice(-12) : periods} periodType={periodType} />
            </div>

            {/* Diagnostic bucket — context, not part of golden break */}
            <div data-png-panel style={{ position: 'relative', background: '#fff', border: '1px solid var(--brand-border)', borderRadius: 8, padding: 16 }}>
              <PanelPng name="the diagnostic bucket" filename={pngName('diagnostics')} caption={shareCaption} />
              <div style={{ font: '600 13px var(--font)', marginBottom: 8, paddingRight: 76 }}>
                Diagnostic bucket
                <span style={{ marginLeft: 8, font: '500 11px var(--font)', color: 'var(--brand-text-muted)' }}>
                  internal-flow signals — reported for diagnosis, do NOT break golden
                </span>
              </div>
              <div style={{ display: 'flex', gap: 24, flexWrap: 'wrap' }}>
                {DIAGNOSTICS.map(d => (
                  <div key={d.key}>
                    <div style={{ font: '600 18px var(--font-mono)' }}>{fmtInt(selected?.metrics[d.key])}</div>
                    <div className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>{d.label}</div>
                  </div>
                ))}
                <div>
                  <div style={{ font: '600 18px var(--font-mono)' }}>{fmtInt(selected?.metrics.diagnostic_any_count)}</div>
                  <div className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>Any diagnostic</div>
                </div>
              </div>
            </div>

            </>}
            {/* How these numbers are defined — collapsed by default (Mohan 2026-07-24) */}
            <DefinitionsPanel collections={collections} />
          </>
        )}
      </div>
    </AppShell>
  )
}

// spec 062 — canonical copy mirrors specs/062-golden-flow-wbr-reconcile/definitions.md
function DefinitionsPanel({ collections }: { collections: Collection[] }) {
  const dt: React.CSSProperties = { font: '600 12px var(--font)', color: 'var(--brand-text)', margin: '10px 0 3px' }
  const p: React.CSSProperties = { font: '400 12px/1.5 var(--font)', color: 'var(--brand-text-muted)', margin: '0 0 6px' }
  const li: React.CSSProperties = { font: '400 12px/1.5 var(--font)', color: 'var(--brand-text-muted)' }
  return (
    <details style={{ background: '#fff', border: '1px solid var(--brand-border)', borderRadius: 8, padding: '12px 16px' }}>
      <summary style={{ font: '600 13px var(--font)', cursor: 'pointer', color: 'var(--brand-text)' }}>
        How these numbers are defined
      </summary>
      <div style={{ marginTop: 10, maxWidth: 780 }}>
        <p style={p}>
          <strong>Golden Flow %</strong> = of all <strong>completed</strong> orders in the period, the
          share with zero customer-affecting defect signals. G5 and G9 are information only.
        </p>

        <div style={dt}>Collection-type filter — page-wide scope (multi-select)</div>
        <p style={p}>
          Every number on this page is computed within the selected collection types
          (currently <strong>{collectionLabel(collections)}</strong>). The default is
          <strong> At-Home</strong>: G3 arrival-late measures the FieldSpecialist reaching the customer&apos;s
          home, which has no meaning for ServiceHub, In-Clinic or Camps collection — including them dilutes
          G3 and inflates golden %. Several types can be toggled on together; counts are summed
          across the selected types and percentages recomputed from the sums. Orders with no
          recorded collection type are excluded from every filtered view (even with all four types
          on).
        </p>

        <div style={dt}>Denominator — “completed orders”</div>
        <p style={p}>
          Every order that reached <strong>status = completed</strong> and has a report sent, counted in the week/month its
          <strong> last report was sent</strong> (IST), interlab transfers excluded. It is <em>not</em> booked orders and <em>not</em> the Central
          Revenue Dashboard count. A recent period is <strong>provisional</strong> — it keeps growing as
          more orders complete and late reports/complaints/surveys settle (~30 days).
        </p>

        <div style={dt}>Numerator — “golden orders”</div>
        <p style={p}>
          Completed orders with a report sent and zero defect signals. Orders without a report-sent timestamp are excluded. G5 late arrival and G9 saved by lab do not subtract from golden.
        </p>

        <div style={dt}>G3 — FieldSpecialist arrival</div>
        <p style={p}>
          G3 is the company CX arrival OT verdict, the same one the WBR Cx Arrival OT% (Inc Cancelled) row reports
          (GOLD.LOGISTICS.LOGISTICS_ARRIVAL_OT). An order fails when any of its tasks is out of time: on-demand later than
          slot + 5 min, scheduled later than slot + 10 min, an OTP-validated task completed more than 30 min after
          validation, or a cancelled or rescheduled task the rules score as out of time. Tasks cancelled before
          assignment (other than by DO) are left out. The source covers At-Home only, so G3 never fires for ServiceHub,
          In-Clinic or Camps.
        </p>

        <div style={dt}>Logistics and lab timing</div>
        <p style={p}>
          G5 uses the WBR logistics verdict for each sample (GOLD.LOGISTICS.LOGISTICS_SLA, against that sample’s
          logistics TAT): collection to lab accession scan for samples collected before 16 October 2026, collection to
          RL connector drop from that date (the source falls back to the accession scan when no drop is recorded). Any
          late sample makes the order late; an order with missing logistics data is unknown, never on time.
          G7 counts late reports with lab dwell over three hours;
          G8 counts late reports with lab dwell within three hours; this alone does not prove a logistics TAT breach.
          G9 counts late arrivals whose reports were all sent on time. G5 and G9 remain in the flow.
          Missing or invalid timing stays unattributed inside the report-late total; it is never treated as zero.
          Diagnostics D1 and D2 split the RL chain where a connector drop is recorded: D1 counts orders whose
          collection-to-drop time exceeded the sample’s logistics TAT; D2 counts orders that waited at the lab from
          drop to accession scan longer than the sample’s accession allowance (30 min; Camps 5 h). Both never break
          golden. Weeks last computed before this change show — for both.
          First-defect priority applies to outflows, and each order drains only once.
        </p>
        <div style={dt}>Customer-affecting signals (any one ⇒ not golden)</div>
        <ul style={{ margin: '0 0 6px', paddingLeft: 18 }}>
          {SIGNALS.map(s => (
            <li key={s.key} style={li}><strong>{s.label}</strong> — {s.note}</li>
          ))}
        </ul>
        <p style={p}>
          <strong>G1 reschedule</strong> and <strong>G2 cancellation</strong> count <strong>Company-initiated
          only</strong> — a customer/patient-initiated reschedule or cancellation does NOT fire them.
          <strong> G4/G11</strong> come from the FieldSpecialist survey (~9% response rate), so they read small by
          design; the NPS response rate is shown for context and their per-1,000 base is still all
          completed orders.
        </p>

        <div style={dt}>Channels</div>
        <p style={p}>
          Five buckets matching the WBR sheet, one per order (priority Camp &gt; ServiceHub &gt; Partner &gt;
          D2C &gt; eClinic): <strong>Camp · ServiceHub · Partner · D2C · eClinic</strong>.
        </p>
      </div>
    </details>
  )
}

// Spinner — 14px orange ring, keyframe spin. Used inline (toolbar "updating…")
// and full-panel (first load).
const GF_SPINNER_CSS = `
.gf-spinner{width:14px;height:14px;border-radius:50%;border:2px solid var(--brand-border, #E7E4DF);border-top-color:var(--brand-orange, #F7941D);display:inline-block;animation:gf-spin .6s linear infinite}
@keyframes gf-spin{to{transform:rotate(360deg)}}
`

const selStyle: React.CSSProperties = {
  font: '500 12px var(--font)',
  padding: '6px 10px',
  border: '1px solid var(--brand-border)',
  borderRadius: 6,
  background: '#fff',
  color: 'var(--brand-text)',
}
const viewToggleWrap: React.CSSProperties = {
  display: 'inline-flex', padding: 2, gap: 2,
  border: '1px solid var(--brand-border)', borderRadius: 8, background: 'var(--brand-bg, #F4F2EF)',
}
const viewToggleBtn: React.CSSProperties = {
  font: '600 12px var(--font)', padding: '5px 14px', cursor: 'pointer',
  border: 'none', borderRadius: 6, background: 'transparent', color: 'var(--brand-text-muted)',
}
const viewToggleActive: React.CSSProperties = {
  ...viewToggleBtn,
  background: '#fff', color: 'var(--brand-orange, #C2410C)',
  boxShadow: '0 1px 3px rgba(43,43,43,.12)',
}
const dateWrapStyle: React.CSSProperties = {
  display: 'inline-flex', alignItems: 'center', gap: 6,
  font: '500 11px var(--font)', color: 'var(--brand-text-muted)',
}
const dateStyle: React.CSSProperties = {
  font: '500 12px var(--font)', padding: '5px 8px',
  border: '1px solid var(--brand-border)', borderRadius: 6,
  background: '#fff', color: 'var(--brand-text)',
}
const toolbarPngStyle: React.CSSProperties = {
  font: '500 11px var(--font)', padding: '5px 9px', border: '1px solid var(--brand-border)', borderRadius: 6,
  background: '#fff', color: 'var(--brand-orange, #C2410C)', display: 'inline-flex', alignItems: 'center', gap: 4,
}
const clearBtnStyle: React.CSSProperties = {
  font: '500 11px var(--font)', padding: '5px 9px', cursor: 'pointer',
  border: '1px solid var(--brand-border)', borderRadius: 6,
  background: '#fff', color: 'var(--brand-text-muted)',
}
function hStyle(align: 'left' | 'right'): React.CSSProperties {
  return {
    textAlign: align,
    padding: '10px 12px',
    font: '600 11px/1.2 var(--font)',
    textTransform: 'uppercase',
    letterSpacing: '0.04em',
    color: 'var(--brand-text-muted)',
    borderBottom: '1px solid var(--brand-border)',
    whiteSpace: 'nowrap',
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
