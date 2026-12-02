// defsHelpers.ts — pure helpers for the V2-DEFS screen (spec 217, C1).
// The R43 sentence template lives HERE and nowhere else (hld §6).
import type { DefinitionEntry, SentenceSlots } from '../../api/definitions'

export const DASH = '—'

/** E1a state aliases (pack lld §7). Frontend maps code → alias, never the reverse. */
export const DEFINITION_STATE: Record<number, string> = {
  2810: 'Provisional',
  2820: 'Active',
  2830: 'Inactive',
  2840: 'Suspended',
  2850: 'Archived',
  2860: 'Superseded',
}

/** Chip copy per state (lld §7 render column). Active renders no chip. */
export function stateChip(code: number): string | null {
  switch (code) {
    case 2810: return 'drafted, not reconciled'
    case 2830: return 'defined, not currently rendered'
    case 2840: return 'reconciliation guard red'
    case 2850: return 'retired'
    case 2860: return 'superseded'
    default: return null
  }
}

/** Registry family key → the family heading. Keys per METRIC-REGISTRY.md §Family A–H. */
export const FAMILY_LABELS: Record<string, string> = {
  A: 'Family A · core quality metrics',
  B: 'Family B · event lists and governance',
  C: 'Family C · fleet and training',
  D: 'Family D · hub, ServiceHub and leadership',
  E: 'Family E · trainer incentives',
  F: 'Family F · age segments',
  G: 'Family G · trends, interventions and training effectiveness',
  H: 'Family H · dimensions and buckets',
}

export const FAMILY_NOTES: Record<string, string> = {
  A: 'R19 order: VPP · MPP · Hematoma, then Orders · NPS · Painful pricks',
  C: 'Two streams, never blended (R52, R66)',
  E: 'Deliberate divergence — stated on each entry',
}

export interface FamilyGroup {
  key: string
  label: string
  note: string
  entries: DefinitionEntry[]
}

/** Group in the order the API delivered (R19 within family) — never re-sorted client-side. */
export function groupByFamily(entries: DefinitionEntry[]): FamilyGroup[] {
  const groups: FamilyGroup[] = []
  for (const e of entries) {
    let g = groups.find(x => x.key === e.family)
    if (!g) {
      g = { key: e.family, label: FAMILY_LABELS[e.family] ?? `Family ${e.family}`, note: FAMILY_NOTES[e.family] ?? '', entries: [] }
      groups.push(g)
    }
    g.entries.push(e)
  }
  return groups
}

export function slot(slots: SentenceSlots | null | undefined, id: keyof SentenceSlots): string {
  const v = slots?.[id]
  if (v === null || v === undefined || v === '') return DASH
  return String(v)
}

/** Locked R43 template (hld §6). Null diff_week → the exception clause is omitted
 *  entirely; null restatement → "No restatements on record." Never "except —". */
export function composeDefsSentence(slots: SentenceSlots | null | undefined): string {
  const count = slot(slots, 'metric-count')
  const diffWeek = slots?.['diff-week']
  const exception = diffWeek === null || diffWeek === undefined || diffWeek === ''
    ? ''
    : ` except ${diffWeek} (${slot(slots, 'diff-metric')}, ${slot(slots, 'diff-dimension')}: app ${slot(slots, 'app-value')}, sheet ${slot(slots, 'sheet-value')} — open issue ${slot(slots, 'open-issue-ref')})`
  const restated = slots?.['restatement-date']
  const restatement = restated === null || restated === undefined || restated === ''
    ? 'No restatements on record.'
    : `One restatement on record: ${restated}, ${slot(slots, 'restatement-rule')}, before and after per tab below.`
  return `${count} metrics defined. App and sheet agree for every ISO week since 1 Jan 2026${exception}. `
    + `Test entities excluded from every number: ${slot(slots, 'test-excluded-specialist')} FieldSpecialist, ${slot(slots, 'test-excluded-hubs')} hubs. `
    + restatement
}

export function fmtNum(v: number | null | undefined, precision = 2): string {
  if (v === null || v === undefined || Number.isNaN(v)) return DASH
  return Number(v).toFixed(precision)
}

export function fmtIst(iso: string | null | undefined): string {
  if (!iso) return DASH
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return DASH
  return new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' }).format(d) + ' IST'
}

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return DASH
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return DASH
  return new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'Asia/Kolkata' }).format(d)
}

export function asOfStamp(iso: string | null | undefined): string {
  if (!iso) return 'unknown'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return 'unknown'
  return d.toISOString().replace(/[-:]/g, '').replace(/\.\d{3}Z$/, 'Z') // ist-lint-exempt: non-display — stable UTC download filename stamp.
}
