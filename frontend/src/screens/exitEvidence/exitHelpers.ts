import { fmtIST } from '../../lib/time'
/**
 * Pure composers for V2-EXIT (spec 217). No fetch, no DOM.
 *
 * composeTriedSentence — the three LOCKED templates from
 * design/prompts/V2-EXIT.txt:55-57 (R43: slots only; a null slot renders as an
 * em dash, never a made-up number). The STATE comes from the server; the client
 * never recomputes the floors (C3 STOP).
 */
import type { Outcome, Purpose, ReassignSegment, SentenceSlots, TriedState } from '../../api/exitEvidence'

export const DASH = '—'

/** R49 deploy-gate sentence (design/prompts/V2-EXIT.txt:48). Must match the server's 423 detail. */
export const R49_CAPTION =
  'Ships last. Deployed only after HR signs off the staffing-review outcome vocabulary, the employee-response evidence policy, and the access-log reviewer and cadence.'

export const PURPOSES: { value: Purpose; label: string }[] = [
  { value: 'capacity review', label: 'Capacity review' },
  { value: 'grievance', label: 'Grievance' },
  { value: 'audit', label: 'Audit' },
]

export const REASSIGN_OPTIONS: { value: ReassignSegment; label: string }[] = [
  { value: 'pediatric', label: 'off pediatric' },
  { value: 'geriatric', label: 'off geriatric' },
  { value: 'difficult_vein', label: 'off difficult vein' },
]

export const OUTCOME_LABEL: Record<Outcome, string> = {
  retained: 'Retained',
  reassigned: 'Reassigned',
  review_closed: 'Review closed',
}

export const SEGMENT_LABEL: Record<string, string> = {
  pediatric: 'Pediatric',
  geriatric: 'Geriatric',
  difficult_vein: 'Difficult vein',
  normal: 'Normal',
}

/** Outcome state band 39 (E1a). */
export const OUTCOME_STATE_ALIAS: Record<number, string> = {
  3910: 'Provisional',
  3920: 'Active',
  3930: 'Not an outcome',
  3940: 'Suspended',
  3950: 'Archived',
  3960: 'Superseded',
  3970: 'Purged',
}

/** Intervention state band 23 (E1a). 2330 / 2360 rows are still drawn, greyed. */
export const INTERVENTION_STATE_ALIAS: Record<number, string> = {
  2310: 'Provisional',
  2320: 'Active',
  2330: 'Inactive',
  2340: 'Suspended',
  2350: 'Archived',
  2360: 'Superseded',
  2370: 'Purged',
}

export const DV_VPP_FLOOR = 20
export const DV_RESCHEDULE_FLOOR = 5

export function isDvVppFloorMet(n: number | null | undefined): boolean {
  return n != null && n >= DV_VPP_FLOOR
}

export function isDvRescheduleFloorMet(n: number | null | undefined): boolean {
  return n != null && n >= DV_RESCHEDULE_FLOOR
}

/** Registry rates travel per 1,000 completed orders; the mock's own tooltip
 *  defines VPP as a share of completed orders, so the screen shows percent. */
export function per1000ToPct(v: number | null | undefined): number | null {
  if (v == null || Number.isNaN(v)) return null
  return Math.round(v) / 10
}

export function fmtPct(v: number | null | undefined): string {
  const p = per1000ToPct(v)
  return p == null ? DASH : `${p.toFixed(1)}%`
}

export function fmtN(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return DASH
  return new Intl.NumberFormat('en-IN').format(v)
}

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return DASH
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso)
  if (Number.isNaN(d.getTime())) return DASH
  return new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeZone: 'Asia/Kolkata' }).format(d)
}

export function fmtDateTime(iso: string | null | undefined): string {
  if (!iso) return DASH
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return DASH
  return new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata' }).format(d)
}

export function fmtMonth(iso: string | null | undefined): string {
  if (!iso) return DASH
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso)
  if (Number.isNaN(d.getTime())) return DASH
  return new Intl.DateTimeFormat('en-IN', { month: 'short', year: 'numeric', timeZone: 'Asia/Kolkata' }).format(d)
}

const n = (v: number | null | undefined) => (v == null ? DASH : String(v))
const d = (v: string | null | undefined) => (v == null ? DASH : fmtDate(v))

/** Three locked templates (prompt :55-57). Slots only; never a computed floor. */
export function composeTriedSentence(state: TriedState, s: SentenceSlots): string {
  const name = s.name ?? DASH
  // The template ends the clause with a full stop; a name that already ends in one
  // ("Suresh M.") must not double it.
  const nameStop = name.endsWith('.') ? name : `${name}.`
  if (state === 'not_tried') {
    return `Nothing has been tried. No intervention is logged for ${nameStop} 'Not recoverable' is not supported by this record.`
  }
  if (state === 'too_early') {
    return `Too early: one intervention on ${d(s.last_intervention_on)}, ${n(s.completed_orders_since)} completed orders since; the record supports a decision from ${d(s.decision_supported_from)}.`
  }
  return `Record supports a decision: ${n(s.intervention_count)} interventions, ${n(s.completed_orders_since)} completed orders since the last, ${n(s.weeks_since)} weeks.`
}

/** `#specialist:{id}:exit` → id; anything else → null (SCREEN-LIST:230; never `#exit:{id}`). */
export function parseExitHash(raw: string): number | null {
  const m = raw.replace(/^#/, '').match(/^specialist:(\d+):exit(?:[?#].*)?$/)
  return m ? Number(m[1]) : null
}

export function exitHashFor(specialistId: number): string {
  return `#specialist:${specialistId}:exit`
}

export interface OutcomeDraft {
  outcome: Outcome | ''
  review_date: string
  reassign_segments: ReassignSegment[]
  reason: string
}

/** Mirrors the server's 422 rules (C8); the server remains the backstop. */
export function validateOutcomeDraft(draft: OutcomeDraft): string | null {
  if (!draft.outcome) return 'Choose an outcome.'
  if (!draft.reason.trim()) return 'A reason is required. An unexplained staffing decision is the one thing this screen exists to prevent.'
  if (draft.outcome === 'retained' && !draft.review_date) return 'Retained needs a review date.'
  if (draft.outcome === 'reassigned' && draft.reassign_segments.length === 0) return 'Reassigned needs at least one draw to come off.'
  return null
}

export function describeOutcome(row: { outcome: Outcome; review_date: string | null; reassign_segments: ReassignSegment[] }): string {
  if (row.outcome === 'retained') return `Retained, review date ${fmtDate(row.review_date)}`
  if (row.outcome === 'reassigned') {
    const offs = row.reassign_segments.map(s => REASSIGN_OPTIONS.find(o => o.value === s)?.label ?? s)
    return `Reassigned, ${offs.join(', ') || DASH}`
  }
  return 'Review closed'
}

/** Watermark footer — period · as-of · downloader · access-log id (SCREEN-LIST:49; four slots, no omission). */
export function buildExitFooter(p: { period: string; asOf: string | null; viewer: string; accessId: number | null }): string {
  return `Downloaded by ${p.viewer} · ${fmtIST(Date.now())} · period ${p.period} · data as of ${p.asOf ? fmtDateTime(p.asOf) : DASH} · scoped to this FieldSpecialist only · access log #${p.accessId ?? DASH}`
}

export function pngFilename(specialistId: number, date: string): string {
  return `exit-evidence_${specialistId}_${date}.png`
}

export function isLockedError(e: unknown): boolean {
  const status = (e as { status?: number })?.status
  if (status === 423) return true
  return /\b423\b/.test(String((e as Error)?.message ?? ''))
}

export function isForbiddenError(e: unknown): boolean {
  const status = (e as { status?: number })?.status
  if (status === 403) return true
  return /\b403\b/.test(String((e as Error)?.message ?? ''))
}
