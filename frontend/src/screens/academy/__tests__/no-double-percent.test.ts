// G-guard: a percentage must never render its sign twice.
//
// Prod shipped `85%%`, `9%%`, `51%%`, `15%%`, `100%%`, `0%%` across the KPI
// tiles, the Course-detail KPI subs, the ladder-mix chips and the four donut
// ring tooltips (2026-07-29). The cause is structural, not a typo: the locked
// design puts the sign in MARKUP — `73.4<small>%</small>` (design.body.html,
// .kpi .v) — while fmtPct() also appends one. Any call site that pairs them
// doubles the sign, and nothing in the type system objects because both halves
// are valid strings.
//
// The existing layout-contract test passed through all of it: it asserts which
// CLASSES exist, never what they render. This file asserts the rendered text.
//
// Two checks, because the bug has two shapes:
//   1. source-level — fmtPct(...) immediately followed by a literal '%'
//   2. helper-level — fmtPctBare never emits a sign, fmtPct always does
import { readFileSync, readdirSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

import { fmtPct, fmtPctBare } from '../../../lib/academy-api'

const screenDir = new URL('../', import.meta.url)

const screenFiles = readdirSync(screenDir)
  .filter((f) => f.endsWith('.tsx'))
  .map((f) => [f, readFileSync(new URL(f, screenDir), 'utf8')] as const)

describe('percentages render their sign exactly once', () => {
  it('never follows fmtPct(...) with a literal % in any screen', () => {
    // Matches `fmtPct(<anything balanced-ish>)` directly followed by `%`,
    // whether that lands in JSX text (`{fmtPct(x)}%`) or a template/concat
    // (`fmtPct(x) + '% of'`). Deliberately NOT matched: `${pct}%` inside a
    // style width, which is correct CSS and never passes through fmtPct.
    const offenders: string[] = []
    for (const [file, src] of screenFiles) {
      const lines = src.split('\n')
      lines.forEach((line, i) => {
        if (/fmtPct\([^\n]*?\)\s*\}?\s*(\+\s*)?['"`]?%/.test(line)) {
          offenders.push(`${file}:${i + 1}: ${line.trim().slice(0, 100)}`)
        }
      })
    }
    expect(offenders).toEqual([])
  })

  it('keeps the two formatters honest: fmtPct signs, fmtPctBare does not', () => {
    expect(fmtPct(85)).toBe('85%')
    expect(fmtPctBare(85)).toBe('85')
    expect(fmtPctBare(73.4, 1)).toBe('73.4')

    // A null must not become "Not available%" when a caller pairs the bare
    // number with its own <small>%</small>; callers key the sign off this value.
    expect(fmtPct(null)).toBe('Not available')
    expect(fmtPctBare(null)).toBe('Not available')
    expect(fmtPctBare(undefined)).toBe('Not available')
    expect(fmtPctBare(Number.NaN)).toBe('Not available')
  })

  it('is a real guard — the pattern it looks for would actually fire', () => {
    // Negative test: an honor-system regex that matches nothing is theater.
    // This is the exact shape that shipped to prod.
    const planted = `            {fmtPct(data.pct_adopted)}%`
    expect(/fmtPct\([^\n]*?\)\s*\}?\s*(\+\s*)?['"`]?%/.test(planted)).toBe(true)

    const plantedConcat = `sub: fmtPct(100 * a / b) + '% of all learners',`
    expect(/fmtPct\([^\n]*?\)\s*\}?\s*(\+\s*)?['"`]?%/.test(plantedConcat)).toBe(true)

    // And must NOT fire on a legitimate CSS width.
    const styleWidth = `<i style={{ width: \`\${pct}%\` }} />`
    expect(/fmtPct\([^\n]*?\)\s*\}?\s*(\+\s*)?['"`]?%/.test(styleWidth)).toBe(false)
  })
})

describe('no developer-facing copy reaches a user-facing surface', () => {
  it('never ships an "API gap" note as screen copy', () => {
    // Two cards rendered "API gap: /summary does not return this" and "API gap:
    // /summary does not return per-learner distinct training counts" to VoC
    // associates on a compliance surface. A missing metric must be stated in
    // the user's terms, not the endpoint's.
    // Strip comments wholesale before scanning. A per-line "does this start
    // like a comment" test is not enough: the comments that document THIS fix
    // quote the offending copy on continuation lines, which begin with ordinary
    // prose. Removing whole comment blocks leaves only what actually renders.
    const offenders: string[] = []
    for (const [file, src] of screenFiles) {
      const code = src
        .replace(/\{?\/\*[\s\S]*?\*\/\}?/g, '')
        .replace(/^\s*\/\/.*$/gm, '')
      code.split('\n').forEach((line, i) => {
        if (/API gap/i.test(line)) {
          offenders.push(`${file}:${i + 1}: ${line.trim().slice(0, 100)}`)
        }
      })
    }
    expect(offenders).toEqual([])
  })
})
