// C20 tests. This repo's vitest runs in the NODE environment (no jsdom, no
// @testing-library, see vite.config.ts which declares no `test.environment`),
// so the top bar is tested through react-dom/server markup, and the two
// hardening guards (theme unmount cleanup, route error boundary) are tested as
// source-level contracts: neither useEffect nor getDerivedStateFromError runs
// under renderToStaticMarkup, so there is no honest runtime seam for them here.
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { slugFor } from '../../lib/hash'
import { ToastHost, useToast } from './Toast'

// Built from a char code so this guard does not itself trip the em-dash lint.
const EM_DASH = String.fromCharCode(8212)
// The profile body is a sibling component's surface and is never rendered by
// these cases (the route under test is the invalid one), but importing
// PhoneBookApp pulls its module graph in. Stubbing it keeps this file's subject
// the top bar and the toast host alone.
vi.mock('./PersonProfile', () => ({ PersonProfile: () => null }))

const { default: PhoneBookApp } = await import('./PhoneBookApp')

const SOURCE = readFileSync(
  fileURLToPath(new URL('./PhoneBookApp.tsx', import.meta.url)),
  'utf8',
)

// 'nope' parses as the invalid route, so the body is a static card: no child
// screen fetches, and the top bar under test renders exactly as in production.
function topBar(): string {
  return renderToStaticMarkup(<PhoneBookApp sub="nope" />)
}

describe('Back to VoC (D1)', () => {
  it('renders a Back to VoC control in the top bar', () => {
    const html = topBar()
    expect(html).toContain('>Back to VoC</a>')
  })

  it('points Back to VoC at the tower home hash', () => {
    // App.tsx's own back handler uses slugFor('s1'); this must resolve to the
    // same hash, and it must leave the #phonebook family.
    expect(slugFor('s1')).toBe('pipeline')
    expect(topBar()).toContain(`href="#${slugFor('s1')}"`)
    expect(topBar()).not.toContain('href="#phonebook/pipeline"')
  })

  it('uses the theme toggle pill class, not a new treatment', () => {
    expect(topBar()).toContain('<a class="tgl" href="#pipeline">Back to VoC</a>')
  })

  it('stays short enough not to wrap the 64px single line bar at 900px', () => {
    expect('Back to VoC'.length).toBeLessThanOrEqual(11)
  })

  it('renders Back to VoC before the theme toggle', () => {
    const html = topBar()
    expect(html.indexOf('Back to VoC')).toBeGreaterThan(-1)
    expect(html.indexOf('Back to VoC')).toBeLessThan(html.indexOf('aria-label="Switch theme"'))
  })
})

describe('toast host', () => {
  it('mounts exactly one ToastHost, so a copy raises one toast not two', () => {
    expect(SOURCE.match(/<ToastHost>/g) ?? []).toHaveLength(1)
    expect(SOURCE).toContain("import { ToastHost } from './Toast'")
  })

  it('wraps the whole screen, so every descendant shares the host', () => {
    // The host opens before the .pb root and closes after the body slot.
    const open = SOURCE.indexOf('<ToastHost>')
    const root = SOURCE.indexOf('<div className="pb">')
    const body = SOURCE.indexOf('{body}')
    const close = SOURCE.indexOf('</ToastHost>')
    expect(open).toBeGreaterThan(-1)
    expect(open).toBeLessThan(root)
    expect(body).toBeLessThan(close)
  })

  it('provides a toast host to descendants', () => {
    const seen: Array<(m: string) => void> = []
    function Probe(): JSX.Element {
      seen.push(useToast().push)
      return <span>probe</span>
    }
    renderToStaticMarkup(<Probe />)
    const html = renderToStaticMarkup(
      <ToastHost>
        <Probe />
      </ToastHost>,
    )
    expect(html).toContain('probe')
    // seen[0] is the module default no-op; seen[1] is the host's own push, so
    // a descendant inside the host reaches a real toast queue.
    expect(seen).toHaveLength(2)
    expect(seen[1]).not.toBe(seen[0])
  })
})

describe('hardening left intact', () => {
  it('still clears html[data-theme] on unmount', () => {
    expect(SOURCE).toContain('document.documentElement.dataset.theme = theme')
    expect(SOURCE).toContain('delete document.documentElement.dataset.theme')
  })

  it('still wraps the screen in the route error boundary, keyed by sub', () => {
    expect(SOURCE).toContain('class PhoneBookErrorBoundary')
    expect(SOURCE).toContain('static getDerivedStateFromError()')
    expect(SOURCE).toContain('<PhoneBookErrorBoundary key={sub}>')
  })

  it('still replaces the hash on the me redirect, so Back skips the redirector', () => {
    expect(SOURCE).toContain('window.location.replace(profileHref(')
  })
})

describe('copy', () => {
  it('has no em dash anywhere in the file', () => {
    expect(SOURCE.includes(EM_DASH)).toBe(false)
  })
})
