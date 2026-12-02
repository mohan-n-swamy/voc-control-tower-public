// rawHelpers.ts — pure display helpers for the raw-rows screen (spec 217 V2-RAW).
// No fetch, no DOM. Every function here is unit-testable under the node vitest env.
import type { EnrichedRow, RowContext } from '../../api/rows'
import { composeRowSentence } from '../../lib/drill'

export const EM_DASH = '—'

/** Locked verbatim (prompt line 61 / C1 §6). Do not edit the copy. */
export const EMPTY_STATE_TEXT = 'No rows match. If a count on the previous screen said otherwise, open an issue against the metric.'

/** Locked (R40): a null HMO renders as the ServiceHub grouping, never as an empty cell. */
export const NO_HMO_TEXT = 'no HMO — ServiceHub'

/** Display copy only; API wire-state values remain unchanged. */
export const NEEDS_LIVE_WIRE = 'Source unavailable'

/** The C4 denial string shown when the reveal path 403s. */
export const REVEAL_DENIED_TEXT = 'reveal requires voc_agent or above'

/** Why the patient-number reveal is dashed on this screen (see C4 blocked_on). */
export const REVEAL_UNWIRED_REASON =
  'Source unavailable: the fact table carries only patient_number_masked, and POST /v1/specialist/{id}/reveal-pii reveals FieldSpecialist fields, not the patient’s number.'

const asOfFormatter = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Kolkata',
  day: 'numeric',
  month: 'short',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

/** "27 Aug 02:15" in IST — the sentence appends " IST" itself. Null → em dash. */
export function fmtAsOfIST(iso: string | null | undefined): string {
  if (!iso) return EM_DASH
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return EM_DASH
  const parts = Object.fromEntries(asOfFormatter.formatToParts(d).map(p => [p.type, p.value]))
  return `${parts.day} ${parts.month} ${parts.hour}:${parts.minute}`
}

export function fmtN(n: number | null | undefined): string {
  if (n === null || n === undefined) return EM_DASH
  return n.toLocaleString('en-IN')
}

/** Raw wire slots → display strings (numbers grouped, as-of IST). Null stays null so
 *  composeRowSentence renders the em dash itself. */
export function displaySlots(slots: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = { ...slots }
  for (const k of ['numerator-n', 'denominator-n', 'side-n']) {
    const v = slots[k]
    out[k] = typeof v === 'number' ? fmtN(v) : v ?? null
  }
  out['as-of'] = slots['as-of'] ? fmtAsOfIST(String(slots['as-of'])) : null
  return out
}

/** The locked sentence split for the verdict block: headline + three bullets. The
 *  joined form equals composeRowSentence(displaySlots(slots)) character for character. */
export function sentenceParts(slots: Record<string, unknown>): { headline: string; bullets: string[] } {
  const full = composeRowSentence(displaySlots(slots))
  const idx = full.indexOf(': ')
  const headline = `${full.slice(0, idx)}.`
  const rest = full.slice(idx + 2)
  const bullets = rest.split('. ').map(s => (s.endsWith('.') ? s : `${s}.`))
  return { headline, bullets }
}

export function yesNo(v: boolean | null | undefined): string {
  if (v === null || v === undefined) return EM_DASH
  return v ? 'Yes' : 'No'
}

export function text(v: string | number | null | undefined): string {
  if (v === null || v === undefined || v === '') return EM_DASH
  return String(v)
}

const tsFormatter = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Kolkata',
  day: '2-digit',
  month: 'short',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

export function fmtTs(iso: string | null | undefined): string {
  if (!iso) return EM_DASH
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return EM_DASH
  return tsFormatter.format(d)
}

export function ageCell(row: EnrichedRow): string {
  const { patient_age_min: lo, patient_age_max: hi, patient_age: age } = row
  if (lo !== null && hi !== null && lo !== hi) return `${lo}–${hi}`
  return text(age ?? lo ?? hi)
}

export function segmentCell(row: EnrichedRow): string {
  const p = row.is_paediatric === true
  const g = row.is_geriatric === true
  if (p && g) return 'paediatric + geriatric'
  if (p) return 'paediatric'
  if (g) return 'geriatric'
  if (row.is_paediatric === false && row.is_geriatric === false) return 'neither pediatric nor geriatric'
  return text(row.age_segment)
}

export function formatFilters(ctx: RowContext): string {
  const parts = Object.entries(ctx.filters_applied).map(([k, v]) => `${k} = ${v}`)
  if (ctx.saved_filter) parts.push(`saved filter = ${ctx.saved_filter}`)
  return parts.length ? parts.join(', ') : 'none'
}

/** The PNG footer stamp (PUB-2): scope, period, side + filters, as-of — always ≥4 lines. */
export function rawFooterLines(ctx: RowContext): string[] {
  const provisional = ctx.is_provisional ? ' (provisional)' : ''
  return [
    `scope: ${ctx.scope_label}`,
    `period: ${ctx.period_label}${provisional}`,
    `side: ${ctx.side} · filters: ${formatFilters(ctx)}`,
    `data as of ${fmtAsOfIST(ctx.as_of)} IST${provisional ? ' · provisional' : ''}`,
  ]
}

export function exportBasename(ctx: RowContext): string {
  return `raw-rows_${ctx.metric_id}_${ctx.side}_${ctx.scope}_${ctx.period_start}_${ctx.period_end ?? 'open'}`
}

export function tableTitle(ctx: RowContext): string {
  const phrase = ctx.side === 'numerator' ? ctx.sentence_slots['numerator-phrase'] : ctx.sentence_slots['denominator-phrase']
  const side = ctx.side === 'numerator' ? 'Numerator rows' : 'Denominator rows'
  return `${side}: ${text(phrase as string)}, ${ctx.scope_label}, ${ctx.period_label}`
}

export function paginationText(page: number, pageSize: number, total: number | null, shown: number, columns: number): string {
  if (total === null) return `Rows ${EM_DASH} of ${EM_DASH} · ${columns} columns`
  const from = total === 0 ? 0 : (page - 1) * pageSize + 1
  const to = (page - 1) * pageSize + shown
  const pages = Math.max(1, Math.ceil(total / pageSize))
  if (pages === 1) return `${fmtN(shown)} of ${fmtN(total)} rows · ${columns} columns`
  return `Rows ${fmtN(from)} to ${fmtN(to)} of ${fmtN(total)} · page ${page} of ${pages} · ${columns} columns`
}
