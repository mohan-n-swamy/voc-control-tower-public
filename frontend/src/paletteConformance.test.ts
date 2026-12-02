/**
 * 2026-09-01 palette conformance guard.
 *
 * The v2 screens drifted because CSS accumulated invented literals (#484848,
 * #18211f, #f4e8b8 bands, warm greys) that exist on no artboard. The cleaned
 * files may only use hex literals that are values of the vendored DS token
 * sheet (app-ds-shell.css) — everything else must be a var().
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const read = (p: string) => readFileSync(resolve(__dirname, p), 'utf8')
const HEX = /#[0-9a-fA-F]{3,8}\b/g
// var() fallbacks never render while the token sheet is loaded — only
// first-class literals are the drift surface.
const strip = (css: string) =>
  css.replace(/\/\*[\s\S]*?\*\//g, '').replace(/var\(--[a-z0-9-]+\s*,\s*[^)]+\)/gi, 'var()')

const DS = new Set(
  (strip(read('./components/shell/app-ds-shell.css')).match(HEX) ?? []).map(h => h.toLowerCase()),
)
DS.add('#fff')
DS.add('#ffffff')

const CLEAN_FILES = [
  './components/shell/shell.css',
  './components/shell/app-alias-overrides.css',
  './screens/heatmap/heatmap.css',
  './screens/report/report.css',
  './screens/log/log.css',
  './screens/scorecard/scorecard.css',
]

describe('217 palette conformance', () => {
  for (const file of CLEAN_FILES) {
    it(`${file} uses only DS hex values`, () => {
      const strays = (strip(read(file)).match(HEX) ?? []).filter(h => !DS.has(h.toLowerCase()))
      expect(strays, `${file} invents colors again: ${[...new Set(strays)].join(', ')}`).toEqual([])
    })
  }

  it('guard can fail', () => {
    expect(('a{color:#18211f}'.match(HEX) ?? []).filter(h => !DS.has(h))).not.toEqual([])
  })
})
