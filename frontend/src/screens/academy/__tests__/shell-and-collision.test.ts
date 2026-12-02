// G-guards for the two STRUCTURAL defects that reached prod on 2026-07-29.
//
// Both are invisible to the existing layout-entry-contract test, which asserts
// that classes exist but never that the right element carries them or that a
// competing stylesheet cannot win. That is precisely how a screen shipped with
// no navigation at all and dark mode painted white-on-white.
import { readFileSync, readdirSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

const screenDir = new URL('../', import.meta.url)
const read = (file: string, base = screenDir): string =>
  readFileSync(new URL(file, base), 'utf8')

describe('every screen renders inside the design shell', () => {
  it('wraps its section in AcademyShell — a screen without one has no rail', () => {
    // Course.tsx returned a bare <section id="course"> and so rendered with NO
    // rail: no nav, no theme toggle, no ladder legend, and none of the .app
    // grid the design's CSS lays out against. It was the only screen missing
    // the wrapper, and nothing failed.
    const screens = [
      'Dashboard.tsx',
      'Course.tsx',
      'Departments.tsx',
      'LearnerProfile.tsx',
      'ComplianceReport.tsx',
      'CourseConfig.tsx',
      'MyTeam.tsx',
    ]
    const missing = screens.filter((f) => !read(f).includes('<AcademyShell'))
    expect(missing).toEqual([])
  })

  it('never renders the same page title twice in one return', () => {
    // Departments carried two identical .head blocks, so prod showed
    // "Departments" twice with the freshness stamp between the copies.
    //
    // Counting raw `<h1` occurrences is too blunt in two ways, both of which
    // this codebase actually hits:
    //   · a comment explaining the removal mentions `<h1>Departments</h1>`
    //   · MyTeam legitimately has one <h1> per early-return branch (loading,
    //     error, loaded) — only ever one of which renders
    // So: strip comments, then flag only a DUPLICATED title string, which is
    // the real defect. Two different titles in two branches are fine; the same
    // literal twice is the bug.
    const offenders: string[] = []
    for (const file of readdirSync(screenDir).filter((f) => f.endsWith('.tsx'))) {
      const src = read(file)
        .replace(/\{?\/\*[\s\S]*?\*\/\}?/g, '') // JSX + block comments
        .replace(/^\s*\/\/.*$/gm, '') // line comments
      const titles = [...src.matchAll(/<h1[^>]*>([^<{]+)<\/h1>/g)].map((m) => m[1].trim())
      const seen = new Set<string>()
      for (const t of titles) {
        if (seen.has(t)) offenders.push(`${file}: "${t}" rendered twice`)
        seen.add(t)
      }
    }
    expect(offenders).toEqual([])
  })
})

describe('the VoC and TrainingAcademy design systems do not collide on .app', () => {
  it('scopes the VoC .app background by theme, not by DOM shape', () => {
    // `.app` means two different things here: the VoC shell and the TrainingAcademy
    // design's rail+main grid. tokens.css set a hardcoded light background
    // (--brand-bg-soft, no dark variant) and won, so in dark mode every near-white
    // token (--dark: #F2F4F5) rendered invisible — the <h1> on three screens
    // and every .kpi .v value.
    //
    // The FIRST fix scoped it structurally, `.app:not(:has(> aside.rail))`.
    // That fixed TrainingAcademy and broke everything else: data-theme stayed on <html>
    // after navigating away, so the 73 dark rules in the globally-bundled
    // academy-design.css repainted VoC's own triage queue and newsletter
    // archive. Scope the ATTRIBUTE, not the selector.
    const tokens = read('tokens.css', new URL('../../../styles/', import.meta.url))

    // Scan CSS only: the comment above this rule names the retired selectors on
    // purpose, and a raw substring check would flag its own documentation.
    const css = tokens.replace(/\/\*[\s\S]*?\*\//g, '')

    expect(css).toMatch(/html:not\(\[data-theme\]\)\s+\.app\s*\{[^}]*background/)
    // The bare rule must not come back — it is what painted over TrainingAcademy.
    expect(css).not.toMatch(/^\s*\.app\s*\{[^}]*background/m)
    // Nor the structural guard, which caused the cross-app regression.
    expect(css).not.toContain(':has(> aside.rail)')
  })

  it('removes data-theme when leaving TrainingAcademy, so its dark CSS cannot leak', () => {
    // academy-design.css carries 73 html[data-theme="dark"] rules and is
    // bundled globally (AcademyApp is a static import in App.tsx), while the
    // rest of VoC has NO dark theme. Leaving the attribute set therefore
    // repaints screens that were only ever designed light.
    const shell = read('AcademyShell.tsx')
    expect(shell).toContain('function clearTheme')
    expect(shell).toContain('delete document.documentElement.dataset.theme')
    // …and it must actually be wired as the effect's cleanup.
    expect(shell).toMatch(/applyTheme\(theme\)[\s\S]{0,400}return clearTheme/)

    // The pre-paint bootstrap must be route-gated for the same reason.
    const html = read('index.html', new URL('../../../../', import.meta.url))
    expect(html).toMatch(/indexOf\('#TrainingAcademy'\)\s*===\s*0/)
  })

  it('keeps the rail directly inside the TrainingAcademy app grid', () => {
    // Harmless root attributes must not break the grid contract. Check the
    // actual parent/child sequence rather than two independent substrings.
    const shell = read('AcademyShell.tsx')
    expect(shell).toMatch(/<div\b[^>]*className=\{collapsed \? 'app rc' : 'app'\}[^>]*>\s*<aside\b[^>]*className="rail"/)
  })
})

describe('the rail offers the design’s personal shortcuts', () => {
  it('passes `me` to the shell, or the My-team link does not exist', () => {
    // DesignShell renders the .mine block (My learning / My team) only when it
    // receives a `me`. No caller ever passed one, so the block was dead on all
    // seven screens and My team was unreachable from anywhere in the product,
    // despite GET /v1/TrainingAcademy/me returning 200 with a real profile.
    const kit = read('academyKit.tsx')
    expect(kit).toContain('meUrl()')
    expect(kit).toMatch(/me=\{mine\}/)
  })
})


describe('TrainingAcademy rail continuity', () => {
  it('My learning follows its personal href without discarding the employee code', () => {
    const link = read('AcademyShell.tsx').match(/<a\s+href=\{`#TrainingAcademy\/learner\/[\s\S]*?>([\s\S]*?)<\/a>/)?.[0]
    expect(link).toBeDefined()
    expect(link).toContain('encodeURIComponent(me.code)')
    expect(link).not.toContain('onClick')
    expect(link).toContain('aria-label')
  })

  it('dark mode does not override the sticky navigation position', () => {
    const css = read('academy-design.css')
    const darkRail = css.match(/html\[data-theme="dark"\] \.rail\{([^}]*)\}/)?.[1]
    expect(darkRail).toBeDefined()
    expect(darkRail).not.toMatch(/position:\s*(relative|static)/)
    expect(css).toMatch(/\.rail\{[^}]*position:sticky/)
  })
})
