/** C4 — R27 sentence pin. The locked R27 figures are TEST-ONLY fixtures. */
import { describe, expect, it } from 'vitest'
import { composeDvAutomationSentence } from './composeDvAutomationSentence'

describe('composeDvAutomationSentence', () => {
  it('pins the prompt:55 shape with the locked sample payload', () => {
    expect(
      composeDvAutomationSentence({
        known_pre: 125, known_post30: 29, known_post60: 8,
        new_pre: 64, new_post30: 180, new_post60: 306,
        overall_pre: 189, overall_post30: 209, overall_post60: 314,
      }),
    ).toBe(
      'Known-customer DV reschedules fell 125 → 29 → 8 after the watchlist automation. The total rose 189 → 209 → 314 because new untracked customers went 64 → 180 → 306 — the population the automation does not yet cover. A rising total is not the automation failing.',
    )
  })

  it('needs_live_wire → every slot is an em dash and the final clause still stands', () => {
    const s = composeDvAutomationSentence({})
    expect(s).toContain('fell — → — → —')
    expect(s.endsWith('A rising total is not the automation failing.')).toBe(true)
    expect(s).not.toMatch(/\b0\b/)
  })
})
