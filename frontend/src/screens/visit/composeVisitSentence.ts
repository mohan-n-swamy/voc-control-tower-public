// composeVisitSentence — the R43 first-sentence template for V2-VISIT (pack C10).
// Two locked shapes (SCREENS-BY-JOB §V2-VISIT, lld §6). A null slot renders an
// em dash — never 0, never a guessed figure (design prompt UNKNOWABLE block).
import type { SentenceSlots } from '../../api/visit'

export const EM_DASH = '—'

const num = (v: number | string | null): string => (v === null || v === undefined ? EM_DASH : String(v))

export function isEmptyVariant(s: SentenceSlots): boolean {
  return s['places-needing-visit'] === 0
    || (s['places-needing-visit'] === null && s['recerts-due'] === null && s['never-certified'] === null)
}

export function composeVisitSentence(s: SentenceSlots): string {
  const pending = num(s['pending-requests'])
  if (isEmptyVariant(s)) return `Nothing due in your scope this week. ${pending} pending trainer requests.`
  return `This week: ${num(s['places-needing-visit'])} places need a visit — `
    + `${num(s['recerts-due'])} recertifications due, `
    + `${num(s['never-certified'])} FieldSpecialist never certified, `
    + `${num(s['hubs-no-session-6mo'])} hubs with no in-person session in 6 months, `
    + `${pending} pending trainer requests. `
    + `Nearest: ${s['nearest-place'] ?? EM_DASH} (${num(s['nearest-due-count'])} due).`
}
