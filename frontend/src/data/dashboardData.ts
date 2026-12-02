/**
 * dashboardData.ts — types + minimal UI-axis metadata only.
 *
 * 2026-05-16 Phase-2 fixture-rip: removed every fake-metric constant
 * (WBR_GRID, WBR_SUMMARY_KPIS, TRAINING_WBR_GRID, CHANNEL_DPMO_MATRIX,
 * SUBCAT_WEEK_HEATMAP, MBR_KPIS, MBR_CHANNEL_DPMO, TOP10_SUBCATS,
 * TOP_BY_CITY, CATEGORY_DONUT, CAPA_FLAGS, VPP_KPIS, VPP_ROWS).
 *
 * Kept:
 *   - WBRMetric / SummaryKpi types (so S9Dashboard can declare props).
 *   - WBR_WEEKS / WBR_MONTHS — purely display-axis labels (week-of and
 *     trailing-12-month labels), not metric data. They are UI metadata.
 *
 * Audit: docs/audits/2026-05-16-phase2-fixture-rip-audit.md.
 */

/* ── Display-axis labels: trailing 6 weeks + trailing 12 months ── */
// 2026-05-17 dynamicised — was previously hardcoded to "04May" ending,
// which froze the dashboard and blocked `>` (next-week) navigation.
// computeCurrentISOWeek + buildWBRWeekLabels + buildWBRMonthLabels derive
// from today so the dashboard tracks reality without a code push each
// week. WBR_WEEKS / WBR_MONTHS constants retained for compat where
// imported elsewhere; they now reflect the current trailing window.

const MONTH_SHORT = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']

function pad2(n: number): string { return n.toString().padStart(2, '0') }

/** ISO 8601 week number (1-53) — IST-anchored (UTC+5:30). */
export function computeCurrentISOWeek(now: Date = new Date()): number {
  // Treat the wall-clock as IST so we don't flip at UTC midnight.
  const ist = new Date(now.getTime() + (5 * 60 + 30) * 60_000)
  const d = new Date(Date.UTC(ist.getUTCFullYear(), ist.getUTCMonth(), ist.getUTCDate()))
  // ISO weeks start Monday; week 1 is the week containing the first Thursday.
  const dayNum = (d.getUTCDay() + 6) % 7  // Mon=0
  d.setUTCDate(d.getUTCDate() - dayNum + 3)
  const firstThursday = new Date(Date.UTC(d.getUTCFullYear(), 0, 4))
  const diff = (d.getTime() - firstThursday.getTime()) / 86_400_000
  return 1 + Math.round((diff - 3 + ((firstThursday.getUTCDay() + 6) % 7)) / 7)
}

/** Trailing N week labels (day+month short, e.g. "04May") ending at the
 *  Sunday of `weekOffset` weeks ago from current ISO week (offset 0 = this week). */
export function buildWBRWeekLabels(count: number = 6, weekOffset: number = 0, now: Date = new Date()): string[] {
  const ist = new Date(now.getTime() + (5 * 60 + 30) * 60_000)
  const today = new Date(Date.UTC(ist.getUTCFullYear(), ist.getUTCMonth(), ist.getUTCDate()))
  const dow = (today.getUTCDay() + 6) % 7  // Mon=0
  // Current week's Sunday:
  const sundayThisWeek = new Date(today)
  sundayThisWeek.setUTCDate(today.getUTCDate() - dow + 6)
  // Step back weekOffset more weeks:
  const endSunday = new Date(sundayThisWeek)
  endSunday.setUTCDate(sundayThisWeek.getUTCDate() + (weekOffset * 7))
  const out: string[] = []
  for (let i = count - 1; i >= 0; i--) {
    const d = new Date(endSunday)
    d.setUTCDate(endSunday.getUTCDate() - (i * 7))
    out.push(pad2(d.getUTCDate()) + MONTH_SHORT[d.getUTCMonth()])
  }
  return out
}

/** Trailing N month labels ending at current month, e.g. ["Jun'25", ..., "May'26"]. */
export function buildWBRMonthLabels(count: number = 12, now: Date = new Date()): string[] {
  const ist = new Date(now.getTime() + (5 * 60 + 30) * 60_000)
  const out: string[] = []
  for (let i = count - 1; i >= 0; i--) {
    const d = new Date(Date.UTC(ist.getUTCFullYear(), ist.getUTCMonth() - i, 1))
    const yy = d.getUTCFullYear().toString().slice(2)
    out.push(MONTH_SHORT[d.getUTCMonth()] + "'" + yy)
  }
  return out
}

// Lazy default labels — frozen at module load (cheap, no cron needed).
// S9Dashboard recomputes per-render for the WeekStepper's offset semantics.
export const WBR_WEEKS = buildWBRWeekLabels(6, 0)
export const WBR_MONTHS = buildWBRMonthLabels(12)

/* ── Type definitions ── */

export interface WBRMetric {
  name: string
  owner: string
  target: string
  rag_dir: 'low' | 'high'
  green: number
  amber: number
  weeks: number[]
  months: number[]
}

export interface SummaryKpi {
  label: string
  // value accepts number for fixture/legacy paths and string for pre-formatted
  // live values (e.g. DPMO "1,262" with thousands separator, NPS "4.9" 1-dp).
  // null = "no scalar, render items[] instead" (Top 3 lists).
  value?: number | string | null
  unit?: string
  delta?: number
  target?: string
  tone?: string
  items?: string[]
}

/* DPMO matrix / Heatmap shapes — used by S9Dashboard CategoryChannelMatrix /
   SubcatHeatmap components. Pure typing, no values. */

export interface DpmoMatrixShape {
  categories: string[]
  rows: { channel: string; vals: number[]; overall: boolean }[]
}

export interface HeatmapShape {
  weeks: string[]
  rows: { subcat: string; vals: number[] }[]
}

/* MBR per-channel DPMO row + Top10 row + Top-by-city row + donut slice.
   Pure typing. */
export interface MbrChannelDpmoRow { ch: string; val: number | string; color: string }
export interface MbrTopSubcatRow   { name: string; count: number; mom: number; share: number }
export interface MbrTopByCityRow   { city: string; subcat: string; count: number }
export interface MbrDonutSlice     { name: string; count: number; color: string }
export interface MbrKpiRow         { label: string; value: string | number; delta: number }
export interface CapaFlagRow       { label: string; value: number; tone: string }
export interface VppKpiRow         { label: string; value: number | string }
export interface VppRow {
  date: string; req: string; city: string; hub: string
  specialist: string; attempts: number; issue: string; customer: string
}
