/**
 * With no closed wave, say so — do not compose a sentence out of em dashes.
 *
 * Seen in production 2026-08-31, when the cohort tables were empty
 * (cohort_wave = 0, cohort = 0, cohort_member = 0):
 *
 *   "National scope. Hematoma wave —: the trained group improved — — FieldSpecialist
 *    went from — to — per 1000 completed orders over 12 weeks either side of
 *    training, — of — recurred. The overall rate barely moved (— → —) because
 *    the — never trained rose from — to —."
 *
 * 12 em dashes in 414 characters. Technically honest, unreadable in practice,
 * and it was the entire screen. #waves already handles this well — one plain
 * sentence plus the action that fixes it — so this screen now does the same.
 *
 * Rendered check on the built bundle: 12 em dashes -> 0, 414 chars -> 28.
 */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'

const APP = readFileSync(join(__dirname, 'EffectApp.tsx'), 'utf8')

describe('no-wave empty state', () => {
  it('does not compose the verdict sentence when there is no wave', () => {
    // Anchor on the CALL SITE, not the import at the top of the file.
    const i = APP.indexOf('slots ? composeEffectSentence(slots)')
    expect(i, 'the verdict sentence call site is gone entirely').toBeGreaterThan(-1)
    // The compose call must sit on the FALSE branch of a noWave ternary. A
    // fixed lookback window is not enough — the empty-state JSX between them is
    // longer than any window worth guessing, and too short a window fails on
    // correct code while too long a one passes on broken code.
    const guard = APP.indexOf('noWave ? (')
    expect(
      guard,
      'composeEffectSentence is reached without checking noWave — the screen ' +
        'will render a paragraph of em dashes again when no wave has closed',
    ).toBeGreaterThan(-1)
    expect(guard, 'the noWave check must come BEFORE the compose call').toBeLessThan(i)
  })

  it('names the action that fixes it, like #waves does', () => {
    expect(APP).toContain('No closed ')
    expect(APP).toMatch(/href="#waves"/)
  })

  it('still explains why the figures are dashes rather than zeros', () => {
    // The honesty rule this product is built on: absence is never a zero.
    expect(APP).toMatch(/em dashes rather than becoming zeros/)
  })
})
