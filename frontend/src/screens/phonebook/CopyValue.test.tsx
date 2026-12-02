// C13 tests. This repo's vitest runs in the node environment (no jsdom,
// no @testing-library), so the click behaviour is tested through the
// `performCopy` seam and the markup through react-dom/server.
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { CopyValue, FLIP_MS, performCopy } from './CopyValue'
import type { CopyEffects } from './CopyValue'
import { ToastHost } from './Toast'

function effects(ok: boolean): CopyEffects & {
  pushed: string[]
  flips: boolean[]
  scheduled: Array<{ fn: () => void; ms: number }>
} {
  const pushed: string[] = []
  const flips: boolean[] = []
  const scheduled: Array<{ fn: () => void; ms: number }> = []
  return {
    pushed,
    flips,
    scheduled,
    copy: vi.fn(async () => ok),
    push: (m: string) => pushed.push(m),
    setCopied: (v: boolean) => flips.push(v),
    schedule: (fn: () => void, ms: number) => scheduled.push({ fn, ms }),
  }
}

describe('performCopy', () => {
  it('copies the value and flips the tag', async () => {
    const fx = effects(true)
    const ok = await performCopy('9812345670', fx)
    expect(ok).toBe(true)
    expect(fx.copy).toHaveBeenCalledWith('9812345670')
    expect(fx.flips[0]).toBe(true)
  })

  it('reverts the tag after 1600ms', async () => {
    const fx = effects(true)
    await performCopy('KA01AB1234', fx)
    expect(fx.scheduled).toHaveLength(1)
    expect(fx.scheduled[0].ms).toBe(FLIP_MS)
    expect(FLIP_MS).toBe(1600)
    fx.scheduled[0].fn()
    expect(fx.flips).toEqual([true, false])
  })

  it('raises exactly one toast per copy', async () => {
    const fx = effects(true)
    await performCopy('a@ops.example.org', fx)
    expect(fx.pushed).toEqual(['Copied'])
  })

  it('shows a failure message when copy fails', async () => {
    const fx = effects(false)
    const ok = await performCopy('a@ops.example.org', fx)
    expect(ok).toBe(false)
    expect(fx.pushed).toEqual(['Could not copy'])
    // No flip and no revert timer on a failed copy.
    expect(fx.flips).toEqual([])
    expect(fx.scheduled).toEqual([])
  })
})

describe('CopyValue markup', () => {
  it('renders children when given, else the raw value', () => {
    const bare = renderToStaticMarkup(<CopyValue value="9812345670" />)
    expect(bare).toContain('9812345670')

    const wrapped = renderToStaticMarkup(
      <CopyValue value="9812345670">
        <span className="v">+91 98123 45670</span>
      </CopyValue>,
    )
    expect(wrapped).toContain('+91 98123 45670')
    expect(wrapped).not.toContain('>9812345670<')
  })

  it('is a button, never an anchor, and carries the COPY tag', () => {
    const html = renderToStaticMarkup(<CopyValue value="KA01AB1234" />)
    expect(html.startsWith('<button type="button"')).toBe(true)
    expect(html).not.toContain('<a ')
    expect(html).toContain('COPY')
    expect(html).toContain('aria-hidden="true"')
  })

  it('defaults the aria-label and lets a caller override it', () => {
    expect(renderToStaticMarkup(<CopyValue value="KA01AB1234" />)).toContain(
      'aria-label="Copy KA01AB1234"',
    )
    expect(
      renderToStaticMarkup(<CopyValue value="KA01AB1234" label="Copy the number plate" />),
    ).toContain('aria-label="Copy the number plate"')
  })

  it('merges an extra class onto the copy class', () => {
    const html = renderToStaticMarkup(<CopyValue value="x" className="plate" />)
    expect(html).toContain('class="copy plate"')
  })
})

describe('ToastHost', () => {
  it('renders no toast at rest', () => {
    const html = renderToStaticMarkup(
      <ToastHost>
        <p>body</p>
      </ToastHost>,
    )
    expect(html).toBe('<p>body</p>')
    expect(html).not.toContain('pb-toast')
  })
})
