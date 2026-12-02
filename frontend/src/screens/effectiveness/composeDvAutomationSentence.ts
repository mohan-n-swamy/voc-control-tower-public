// composeDvAutomationSentence — R27 (prompt:55 / pack/V2-EFFECT/lld.md §5). Separate
// from composeEffectSentence on purpose (C4). Pure; slots in, prose out; null → em dash.
// Locked mock figures live only in design/V2-EFFECT.html and the test fixture.
import type { DvSentenceSlots } from '../../api/effect'
import { EM } from './composeEffectSentence'

function n(v: number | null | undefined): string {
  return v == null ? EM : String(v)
}

export function composeDvAutomationSentence(s: Partial<DvSentenceSlots>): string {
  return (
    `Known-customer DV reschedules fell ${n(s.known_pre)} → ${n(s.known_post30)} → ${n(s.known_post60)} ` +
    `after the watchlist automation. The total rose ${n(s.overall_pre)} → ${n(s.overall_post30)} → ${n(s.overall_post60)} ` +
    `because new untracked customers went ${n(s.new_pre)} → ${n(s.new_post30)} → ${n(s.new_post60)} ` +
    `${EM} the population the automation does not yet cover. A rising total is not the automation failing.`
  )
}
