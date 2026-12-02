/**
 * govHelpers.test.ts — C10 frontend V-gates for V2-GOV.
 *
 *  V-sentence-locked : composeGovSentence(full slots) === the locked literal, character for character;
 *                      null slot → em dash, never "0"
 *  V-not-purposed    : all_with_purpose=false renders "NOT all with a purpose"
 *  V-state-labels    : partitionStateLabel(3040) === 'degraded'; never "0 rows" text
 *  V-revoke-copy     : revoke confirmation carries "Their exports and views stay in the log."
 *                      rebuild sheet carries "the nightly build will recompute this partition; …"
 *  V-no-png          : GovApp.tsx / govHelpers.ts never import downloadElementAsPng; gov.css has no
 *                      phone breakpoint (R64)
 */
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import {
  COPY, DASH, EMPTY_SLOTS, composeGovBullets, composeGovHeadline, composeGovSentence, partitionStateLabel,
  type GovSentenceSlots,
} from './govHelpers'

const FULL: GovSentenceSlots = {
  exit_view_count: 14,
  exit_download_count: 6,
  exit_people_count: 3,
  all_with_purpose: true,
  joiner_export_count: 9,
  pii_reveal_count: 41,
  job_states: ['green', 'green', 'green'],
  as_of_ist: '02:40 IST',
  not_wired_feed: 'difficult-vein',
  pending_scope_changes: 3,
}

// Locked literal — specs/217-specialist-360-v2/design/prompts/V2-GOV.txt (02:40 IST variant).
const LOCKED =
  'Last 30 days: 14 exit-evidence views and 6 exit-evidence downloads by 3 people, all with a purpose; ' +
  '9 joiner-list exports; 41 PII reveals. Nightly fact build, sheet render and reconciliation all green ' +
  'as of 02:40 IST today; every feed fresh except difficult-vein (Source unavailable). 3 scope changes pending from Darwinbox.'

describe('composeGovSentence (V-sentence-locked)', () => {
  it('renders the locked literal character for character when every slot is filled', () => {
    expect(composeGovSentence(FULL)).toBe(LOCKED)
  })

  it('renders an em dash for every null slot, never 0', () => {
    const s = composeGovSentence(EMPTY_SLOTS)
    expect(s).toContain(`${DASH} exit-evidence views`)
    expect(s).toContain(`by ${DASH} people`)
    expect(s).toContain(`as of ${DASH} today`)
    expect(s).toContain(`${DASH} scope changes pending`)
    expect(s).not.toMatch(/\b0\b/)
  })

  it('names each job state when they are not all green', () => {
    const s = composeGovSentence({ ...FULL, job_states: ['green', 'blind', 'new failure'] })
    expect(s).toContain('Nightly fact build green, sheet render blind and reconciliation new failure')
    expect(s).not.toContain('all green')
  })
})

describe('all_with_purpose false (V-not-purposed)', () => {
  it('renders the honest NOT branch in sentence, bullets and headline', () => {
    const slots = { ...FULL, all_with_purpose: false }
    expect(composeGovSentence(slots)).toContain('NOT all with a purpose')
    expect(composeGovBullets(slots)[0]).toContain('NOT all with a purpose')
    expect(composeGovHeadline(slots)).toContain('NOT every access was purposed')
  })

  it('bullets are the sentence decomposed, in the mock order', () => {
    const b = composeGovBullets(FULL)
    expect(b).toHaveLength(4)
    expect(b[0]).toBe('14 exit-evidence views and 6 exit-evidence downloads by 3 people, all with a purpose.')
    expect(b[1]).toBe('9 joiner-list exports and 41 PII reveals.')
    expect(b[2]).toBe('Nightly fact build, sheet render and reconciliation all green as of 02:40 IST today; every feed fresh except difficult-vein (Source unavailable).')
    expect(b[3]).toBe('3 scope changes pending from Darwinbox.')
  })
})

describe('partitionStateLabel (V-state-labels)', () => {
  it('3040 Suspended renders degraded, never zero', () => {
    expect(partitionStateLabel(3040)).toBe('degraded')
    expect(partitionStateLabel('suspended')).toBe('degraded')
    expect(partitionStateLabel('built')).toBe('built')
    expect(partitionStateLabel(null)).toBe(DASH)
    expect(partitionStateLabel(3040)).not.toMatch(/0 rows/)
  })
})

describe('locked copy (V-revoke-copy)', () => {
  it('carries the revoke and rebuild sentences verbatim', () => {
    expect(COPY.revokeStays).toBe('Their exports and views stay in the log.')
    expect(COPY.rebuildConfirm).toBe('the nightly build will recompute this partition; screens show it as degraded until then.')
  })
})

describe('no PNG, no phone breakpoint (V-no-png)', () => {
  const here = dirname(fileURLToPath(import.meta.url))
  it('never imports downloadElementAsPng and never adds a max-width media query', () => {
    const app = readFileSync(join(here, 'GovApp.tsx'), 'utf8')
    const helpers = readFileSync(join(here, 'govHelpers.ts'), 'utf8')
    const css = readFileSync(join(here, 'gov.css'), 'utf8')
    expect(app).not.toMatch(/import[^\n]*downloadElementAsPng/)
    expect(helpers).not.toMatch(/import[^\n]*downloadElementAsPng/)
    expect(css).not.toMatch(/@media\s*\(max-width/)
    expect(app).not.toMatch(/useState[^\n]*[sS]cope[sS]elector/)
  })
})
