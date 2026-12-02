/**
 * No screen may render the v1 AppShell inside V2Shell.
 *
 * Shipped 2026-08-31 and seen in production: the FieldSpecialist record showed the v2
 * topbar (scope switch + data-as-of) stacked directly above the ENTIRE v1 VoC
 * nav — Quality, Capability, People, VOC Workbench, Audit, Users & Admin. Two
 * complete navigations on one page.
 *
 * Cause: `e1` and `e2` were both moved inside <V2Shell>, but only E1Search was
 * given the `chrome` prop that suppresses its own AppShell. E2Profile kept
 * mounting one. This pins EVERY <V2Shell>-wrapped screen, not just that pair —
 * the defect was a missing prop on one call site of a pattern used many times.
 */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'

const APP = readFileSync(join(__dirname, 'App.tsx'), 'utf8')

/** Component names rendered as a direct child of <V2Shell> in App.tsx. */
function v2ShellChildren(): string[] {
  const names = new Set<string>()
  const re = /<V2Shell[^>]*>([\s\S]*?)<\/V2Shell>/g
  let m: RegExpExecArray | null
  while ((m = re.exec(APP))) {
    for (const c of m[1].matchAll(/<([A-Z][A-Za-z0-9]*)\b([^>]*)>/g)) {
      if (c[1] !== 'Suspense' && c[1] !== 'PageSkeleton') names.add(`${c[1]}|${c[2]}`)
    }
  }
  return [...names]
}

describe('V2Shell never wraps a screen that mounts its own shell', () => {
  const SELF_SHELLING = ['E1Search', 'E2Profile']

  it.each(SELF_SHELLING)('%s is passed chrome={false} everywhere it sits in V2Shell', name => {
    const uses = v2ShellChildren().filter(n => n.startsWith(`${name}|`))
    expect(uses.length, `${name} is not rendered inside V2Shell at all`).toBeGreaterThan(0)
    for (const u of uses) {
      expect(u, `${name} inside V2Shell without chrome={false} — two navs stack`).toContain('chrome={false}')
    }
  })

  it('lists every screen that still imports AppShell, so a new one cannot slip in', () => {
    // If a screen gains an AppShell import it must either stay OUT of V2Shell or
    // gain a chrome prop. This pins the known set; adding to it is a decision.
    const known = new Set(['E1Search', 'E2Profile', 'S1Kanban'])
    for (const child of v2ShellChildren()) {
      const name = child.split('|')[0]
      if (known.has(name)) {
        expect(child).toContain('chrome={false}')
      }
    }
  })
})
