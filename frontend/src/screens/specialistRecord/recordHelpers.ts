/**
 * Pure helpers for V2-specialist (spec 217 C3). No fetch, no DOM.
 *
 * R43: the first sentence is a template; every number is a registry slot; a null slot
 * renders as an em dash and is NEVER coerced to 0. Both templates are the locked
 * literals from design/prompts/V2-specialist.txt:50-51 and design/V2-specialist.html:88-92,571.
 */
import type { SentenceSlots, SentenceTemplateId } from '../../api/specialistRecord'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'

export const EM_DASH = '—'

// TIER_RANK/rankOf moved to lib/v2shell — the rail needs them too, and a
// screen-local file is the wrong home for a shell-wide ladder. Re-exported so
// existing importers are untouched.
export { TIER_RANK, rankOf } from '../../lib/v2shell'

// Two states share the `not_enough_data` template id (the id is locked to two
// values by R43 / lld.md:231). They are NOT the same fact, and until 2026-08-31
// both rendered the under-floor copy: an FieldSpecialist who had never been intervened
// was told "the after-rate appears when the post-intervention window reaches
// 100 completed orders" — asserting an intervention that does not exist, and a
// before-rate that was never computed (before_n is null in that branch).
// `exit_evidence.tried_state` already draws this distinction as `not_tried`;
// this mirrors that vocabulary rather than inventing a second one.
export const NOT_ENOUGH_DATA_SENTENCE =
  'Fewer than 100 completed orders since the last intervention; the after-rate is not shown.'
export const NOT_ENOUGH_DATA_FOOT =
  'The before-rate stands. The after-rate appears when the post-intervention window reaches 100 completed orders.'
export const NOT_TRIED_SENTENCE =
  'No intervention has been logged for this FieldSpecialist; there is no before-and-after to show.'
export const NOT_TRIED_FOOT =
  'Rates appear here once an intervention is logged and the window since it reaches 100 completed orders.'

export function dash(v: number | string | null | undefined): string {
  if (v === null || v === undefined || v === '') return EM_DASH
  return String(v)
}

export function rate(v: number | null | undefined): string {
  if (v === null || v === undefined) return EM_DASH
  return Number.isInteger(v) ? String(v) : v.toFixed(1)
}

export function pct(v: number | null | undefined): string {
  if (v === null || v === undefined) return EM_DASH
  return `${Math.round(v * 100)}%`
}

export function fmtDay(iso: string | null | undefined): string {
  if (!iso) return EM_DASH
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00Z` : iso)
  if (Number.isNaN(d.getTime())) return EM_DASH
  return new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' }).format(d)
}

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return EM_DASH
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00Z` : iso)
  if (Number.isNaN(d.getTime())) return EM_DASH
  return new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }).format(d)
}

export function fmtAsOf(iso: string | null | undefined): string {
  if (!iso) return EM_DASH
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return EM_DASH
  return new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata' }).format(d)
}

export function tenure(months: number | null | undefined): string {
  if (months === null || months === undefined) return EM_DASH
  return `${months} months`
}

export interface ComposedSentence {
  template_id: SentenceTemplateId
  /** Headline line: "{name}, {hub} hub, {tenure}, {cohort} wave {n}. {count} interventions logged." */
  headline: string
  /** The three bullet lines (supported) — empty for not_enough_data. */
  bullets: [string, string, string] | []
  /** Footer line under the sentence. */
  foot: string
  /** The whole thing as one string — the literal R43 sentence. */
  text: string
}

/**
 * composeFirstSentence — fills the locked R43 templates.
 * `template_id === 'not_enough_data'` iff `after_n < 100` (server decides; client only renders).
 */
export function composeFirstSentence(sentence: { template_id: SentenceTemplateId; slots: Partial<SentenceSlots> }): ComposedSentence {
  const s = sentence.slots
  const cohort = s.cohort_label ? s.cohort_label.toLowerCase() : EM_DASH
  const headline =
    `${dash(s.name)}, ${dash(s.hub)} hub, ${tenure(s.tenure_months)}, ${cohort} wave ${dash(s.wave_no)}. ` +
    `${dash(s.intervention_count)} interventions logged.`

  if (sentence.template_id === 'not_enough_data') {
    // No pivot => no intervention was ever logged. The server sends the same
    // template id for both, so the pivot slot is what separates them.
    const neverIntervened = s.pivot_on === null || s.pivot_on === undefined
    return {
      template_id: 'not_enough_data',
      headline,
      bullets: [],
      foot: neverIntervened ? NOT_TRIED_FOOT : NOT_ENOUGH_DATA_FOOT,
      text: neverIntervened ? NOT_TRIED_SENTENCE : NOT_ENOUGH_DATA_SENTENCE,
    }
  }

  const pivot = s.pivot_type ? s.pivot_type.toLowerCase() : 'intervention'
  const b1 =
    `Hematoma, after the ${pivot} on ${fmtDay(s.pivot_on)}: ${rate(s.hematoma_before)} → ${rate(s.hematoma_after)} ` +
    `per 1000 completed orders (before n=${dash(s.before_n)}, after n=${dash(s.after_n)}).`
  const b2 =
    `Painful pricks are unchanged: ${rate(s.painful_before)} → ${rate(s.painful_after)} per 1000 ` +
    `(before n=${dash(s.before_n)}, after n=${dash(s.after_n)}). Not a meaningful change.`
  const b3 = `Pediatric exposure: ${pct(s.pediatric_share)} of his completed orders, against ${pct(s.pediatric_hub_share)} for his hub.`
  return {
    template_id: 'supported',
    headline,
    bullets: [b1, b2, b3],
    foot: s.hematoma_wire_state === 'live'
      ? 'Every figure above is a registry slot read live from the fact table.'
      : `The intervention date comes from the record. Hematoma: ${NEEDS_LIVE_WIRE} (MEA-4). An em dash means unknown, not zero.`,
    text: `${headline} ${b1} ${b2} ${b3}`,
  }
}

export const SOURCE_LABEL: Record<string, string> = { cohort: 'Cohort', in_person: 'In-person', mple: 'MPLE' }
export const STREAM_LABEL: Record<string, string> = { in_person: 'In-person', mple: 'MPLE' }
export const COURSE_STATE_LABEL: Record<string, string> = { never: 'Never', valid: 'Valid to', due: 'Due', failed: 'Failed' }

export const ITV_ACTIVE = 2320
export const ITV_NOT_INTERVENTION = 2330
export const ITV_SUPERSEDED = 2360
export const DV_ACTIVE = 2420
export const DV_CLINICAL_REFUSAL = 2430
export const TR_ACTIVE = 4020
export const TR_STATE_LABEL: Record<number, string> = {
  4010: 'Draft',
  4020: 'Pending',
  4030: 'Withdrawn',
  4040: 'Declined',
  4050: 'Closed by intervention',
  4060: 'Reopened',
  4070: 'Purged',
}

/** Percent-of-window x position for a marker inside [start, end]; null when outside. */
export function markerX(at: string, start: string, end: string): number | null {
  const a = new Date(at).getTime()
  const s = new Date(start).getTime()
  const e = new Date(end).getTime()
  if ([a, s, e].some(Number.isNaN) || e <= s) return null
  if (a < s || a > e) return null
  return ((a - s) / (e - s)) * 100
}

/** Hash for the V2-LOG hand-off with this person pre-ticked (R65, C13). */
export const logHandoffHash = (specialistId: number) => `log/new?specialist=${specialistId}`
/** Hash for V2-EXIT — master lld §0 R-3: `#specialist:{id}:exit` (C15's `#exit:{id}` is superseded). */
export const exitEvidenceHash = (specialistId: number) => `specialist:${specialistId}:exit`
/** Raw-rows drill for V2-RAW (INV-1). The rows screen owns the token grammar; this is the filter set. */
export const rawRowsHash = (specialistId: number, metric: 'completed' | 'painful' | 'hematoma', windowDays: number) =>
  `rows/specialist=${specialistId};metric=${metric};window=${windowDays}d`
