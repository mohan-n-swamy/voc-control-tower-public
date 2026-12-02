/**
 * The 38-column raw table must scroll, not compress.
 *
 * Shipped defect (QA 2026-08-31, 1440 viewport): columns rendered 8-20px wide,
 * headers clipped to two or three characters, a request_id rendered as ten
 * stacked glyphs and one row stood ~410px tall. `.raw-scroll` declares
 * `overflow-x: auto`, but a <table> defaults to shrink-to-fit, so the table
 * never exceeded its container and the scroll never engaged; `white-space:
 * nowrap` then clipped glyphs instead of wrapping.
 *
 * The screen exists so a disputed rate can be joined back to Snowflake by
 * request_id. An unreadable request_id defeats the screen's whole purpose.
 */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'

const css = readFileSync(join(__dirname, 'raw.css'), 'utf8')

function block(selector: string): string {
  const i = css.indexOf(selector + ' {')
  expect(i, `${selector} missing from raw.css`).toBeGreaterThan(-1)
  return css.slice(i, css.indexOf('}', i))
}

describe('raw table horizontal scroll', () => {
  it('gives the table its natural width so the scroll container engages', () => {
    expect(block('.raw-table')).toMatch(/width:\s*max-content/)
  })

  it('keeps the scroll container that width is meant to overflow', () => {
    expect(block('.raw-scroll')).toMatch(/overflow-x:\s*auto/)
  })

  it('still fills the card when the columns are narrower than it', () => {
    expect(block('.raw-table')).toMatch(/min-width:\s*100%/)
  })
})
