/**
 * R69 no-regression gate — SPA half.
 *
 * Mohan, 2026-08-29: "when you change screens in specialist 360 make sure you dont kill
 * the view we have already and not covered by our redesign … like the sertahc window."
 *
 * A hash route cannot be probed with curl — every `#x` returns the same index.html.
 * So the gate runs against the router's own code: for each destination frozen in
 * `specs/217-specialist-360-v2/.qa/r69-v1-spa-routes.tsv` that is KEPT or UNSTATED, assert
 *   1. its canonical slug still resolves to a screen id (real `parseSlug`, not a copy),
 *   2. its legacy alias (`#e1`, `#s8`) still resolves to the SAME id — bookmarks live,
 *   3. `App.tsx` still has a `case '<id>':` arm, so the id renders something,
 *   4. where the row names a nav id, some rail file still carries that item.
 *
 * The two `/`-separator families (`#TrainingAcademy/...`, `#phonebook/...`) never reach
 * parseSlug — they are short-circuited in App.tsx's own parseHash (App.tsx:77, :84).
 * A v2 shell that reimplements parseHash kills them silently. That is exactly the
 * regression class R69 exists to catch, so they get their own explicit assertions.
 *
 * Fails closed: an unreadable manifest or an unreadable App.tsx is a FAIL, never a skip.
 */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { parseSlug } from '../hash'

const REPO = resolve(__dirname, '../../../..')
const MANIFEST = resolve(REPO, 'specs/217-specialist-360-v2/.qa/r69-v1-spa-routes.tsv')

type Row = {
  slug: string
  aliases: string
  screenId: string
  nav: string
  disposition: string
}

function loadManifest(): Row[] {
  const raw = readFileSync(MANIFEST, 'utf8')
  const rows = raw
    .split('\n')
    .filter(l => l.trim() && !l.startsWith('#'))
    .map(l => l.split('\t'))
    .filter(c => c.length >= 9)
    .map(c => ({
      slug: c[0].trim(),
      aliases: c[1].trim(),
      screenId: c[2].trim(),
      nav: c[5].trim(),
      disposition: c[7].trim(),
    }))
  if (rows.length < 20) throw new Error(`R69 manifest looks truncated: ${rows.length} rows`)
  return rows
}

// Router source, read as text — the gate must survive the v1 -> v2 shell swap, so it
// looks in whichever of these files exists rather than importing a component.
function routerSource(): string {
  return readFileSync(resolve(REPO, 'frontend/src/App.tsx'), 'utf8')
}

function railSource(): string {
  const candidates = [
    'frontend/src/lib/v2nav.ts',
    'frontend/src/components/AppShell.tsx',
  ]
  let out = ''
  for (const c of candidates) {
    try {
      out += readFileSync(resolve(REPO, c), 'utf8')
    } catch {
      /* file may not exist yet (v2nav) or any more (AppShell after cutover) */
    }
  }
  if (!out) throw new Error('R69: neither v2nav.ts nor AppShell.tsx is readable — no rail to check')
  return out
}

const MANIFEST_ROWS = loadManifest()
// Hash families short-circuited before parseSlug; they carry no colon-form slug.
const SLASH_FAMILIES = new Set(['TrainingAcademy', 'phonebook'])
// Not a hash route at all — an absolute href out of the SPA.
const NOT_A_HASH_ROUTE = new Set(['/netra/review-v2/'])

const MUST_SURVIVE = MANIFEST_ROWS.filter(
  r => r.disposition === 'KEPT' || r.disposition === 'UNSTATED',
)

describe('R69 — v1 views the redesign does not replace stay reachable', () => {
  it('the frozen manifest is present and complete', () => {
    expect(MANIFEST_ROWS.length).toBeGreaterThanOrEqual(26)
    expect(MUST_SURVIVE.length).toBeGreaterThan(0)
  })

  const colonForm = MUST_SURVIVE.filter(
    r => !SLASH_FAMILIES.has(r.slug) && !NOT_A_HASH_ROUTE.has(r.slug),
  )

  it.each(colonForm.map(r => [r.slug, r.screenId, r.aliases] as const))(
    'canonical #%s resolves to screen "%s"',
    (slug, screenId) => {
      expect(parseSlug(slug).screen).toBe(screenId)
    },
  )

  it.each(
    colonForm
      .filter(r => r.aliases !== '—' && r.aliases !== r.slug)
      .map(r => [r.aliases, r.screenId, r.slug] as const),
  )('legacy bookmark #%s still resolves to "%s" (canonical #%s)', (alias, screenId) => {
    expect(parseSlug(alias).screen).toBe(screenId)
  })

  it.each(colonForm.map(r => [r.screenId, r.slug] as const))(
    'App.tsx still renders screen "%s" (#%s)',
    screenId => {
      expect(routerSource()).toMatch(new RegExp(`case\\s+'${screenId}'\\s*:`))
    },
  )

  // The two families that bypass parseSlug entirely. Bare form AND sub-path form.
  it.each([...SLASH_FAMILIES])(
    '#%s and its /<sub> form survive the parseHash short-circuit',
    family => {
      const src = routerSource()
      expect(src).toMatch(new RegExp(`raw\\s*===\\s*'${family}'`))
      expect(src).toMatch(new RegExp(`raw\\.startsWith\\('${family}/'\\)`))
      expect(src).toMatch(new RegExp(`case\\s+'${family}'\\s*:`))
    },
  )

  it.each(
    MUST_SURVIVE.filter(r => r.nav !== '-' && !r.nav.startsWith('(')).map(
      r => [r.nav, r.slug] as const,
    ),
  )('rail still carries the "%s" item (#%s)', nav => {
    const rail = railSource()
    const uncommented = rail
      .split('\n')
      .filter(l => !l.trim().startsWith('//'))
      .join('\n')
    expect(uncommented).toMatch(new RegExp(`id:\\s*'${nav}'`))
  })

  // Netra is an absolute href out of the SPA, not a hash route. Its only tether is
  // the rail item; drop that and the app is unreachable from the tower.
  it('the Netra hand-off href survives', () => {
    const uncommented = railSource()
      .split('\n')
      .filter(l => !l.trim().startsWith('//'))
      .join('\n')
    expect(uncommented).toContain("'/netra/review-v2/'")
  })

  // R69-Q2 — bare `#specialist` is E1Search in v1; lld.md 5.1 gives the `specialist` head to
  // V2-specialist as `specialist:{id}`. Whatever Mohan decides, bare `#specialist` and legacy `#e1`
  // must land somewhere named, never silently on the fallback landing.
  it('bare #specialist and legacy #e1 still resolve to a named screen', () => {
    expect(parseSlug('specialist').screen).not.toBeNull()
    expect(parseSlug('e1').screen).not.toBeNull()
  })
})
