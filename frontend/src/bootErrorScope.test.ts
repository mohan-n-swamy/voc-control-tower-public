/**
 * The boot error card must never eat a post-boot error.
 *
 * Shipped and seen in production 2026-08-31: index.html's `window.onerror`
 * handler was a BOOT handler with no boot guard, so it stayed armed for the
 * life of the tab. A React error thrown during a hash navigation — #426 on
 * #effectiveness, in index-C6hEme5J.js — replaced the ENTIRE dashboard with
 * "Dashboard failed to load". One screen failing took the whole app down.
 *
 * Two rules, both pinned here:
 *   1. after React mounts (boot loader gone), the handlers log and stand down
 *   2. a stale lazy chunk — the normal consequence of a deploy landing under an
 *      open tab — reloads ONCE instead of showing a dead card, which is what
 *      TrainingAcademy already does ('TrainingAcademy was updated' + location.reload()).
 */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'

const HTML = readFileSync(join(__dirname, '..', 'index.html'), 'utf8')

describe('boot error handlers are scoped to boot', () => {
  it('knows whether React has mounted', () => {
    expect(HTML).toMatch(/function booted\(\)/)
  })

  it('stands down after mount instead of replacing the page', () => {
    // Each handler must consult booted() BEFORE its own showError call. Slicing
    // a fixed window is not enough — it picks up booted() from the neighbouring
    // handler and the guard can then never fail.
    for (const handler of ['error', 'unhandledrejection']) {
      const start = HTML.indexOf(`addEventListener('${handler}'`)
      expect(start, `${handler} handler missing`).toBeGreaterThan(-1)
      const rest = HTML.slice(start)
      const showAt = rest.indexOf('showError(')
      expect(showAt, `${handler} handler has no showError to guard`).toBeGreaterThan(-1)
      const beforeShowError = rest.slice(0, showAt)
      expect(
        beforeShowError,
        `${handler} handler reaches showError without checking booted() — a ` +
          'post-mount error will replace the whole dashboard again',
      ).toContain('booted()')
    }
  })

  it('recovers from a stale lazy chunk by reloading once', () => {
    expect(HTML).toContain('recoverIfStale')
    expect(HTML).toContain('window.location.reload()')
    // The one-shot guard is what stops a reload loop when the error is not staleness.
    expect(HTML).toMatch(/sessionStorage[\s\S]{0,120}voc-chunk-reloaded/)
  })

  it('treats the React errors a missing chunk actually raises as stale', () => {
    const m = HTML.match(/var STALE = \/(.+?)\/i;/)
    expect(m, 'STALE pattern missing').toBeTruthy()
    const re = new RegExp(m![1], 'i')
    expect(re.test('Minified React error #426')).toBe(true)
    expect(re.test('Failed to fetch dynamically imported module')).toBe(true)
    expect(re.test('Importing a module script failed')).toBe(true)
    // And must NOT swallow ordinary application errors into a reload loop.
    expect(re.test("Cannot read properties of undefined (reading 'map')")).toBe(false)
  })
})
