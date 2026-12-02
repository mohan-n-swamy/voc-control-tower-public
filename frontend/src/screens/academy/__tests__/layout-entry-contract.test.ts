// Layout and entry contracts for the TrainingAcademy surface.
//
// REWRITTEN for the v3 pixel port. The previous version asserted the internals
// of the app's OWN chrome — a .gk-root wrapper, a fixed 212px rail, a
// .gk-mobile-nav bar, a .crumb breadcrumb, a .pagehead block, a separate
// AcademyRail, and a desktop table beside a parallel mobile card list. None of
// that exists in the locked design mock, so those assertions pinned in place the
// very structure the port had to remove: a test that passes only while the
// product is wrong.
//
// What this file asserts now is the DESIGN's contract, read off
// specs/075-TrainingAcademy-lms-v3/design/design.body.html and design.js:
//   · the shell is .app > aside.rail + main, and each screen is its own
//     <section id="…"> with no extra chrome around it
//   · the screen inventory is the mock's seven sections
//   · the rail marks the active item with aria-current="page"
//   · theme is data-theme on <html>, persisted and restored
//   · the vendored CSS never regrows a bespoke gk-* class
//   · routing resolves by own property, so a prototype key cannot render
//   · every nav item has a screen (no menu entry silently lands on Dashboard)
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

import { NAV, SCREEN_SEGMENTS } from '../academyNav'

const read = (file: string): string =>
  readFileSync(new URL(`../${file}`, import.meta.url), 'utf8')

const cssSource = read('academy-design.css')
const kitSource = read('academyKit.tsx')
const appSource = read('AcademyApp.tsx')
const shellSource = read('AcademyShell.tsx')
const navSource = read('academyNav.ts')

const screenFiles = [
  'Dashboard.tsx',
  'Course.tsx',
  'Departments.tsx',
  'LearnerProfile.tsx',
  'ComplianceReport.tsx',
  'CourseConfig.tsx',
] as const
type ScreenFile = (typeof screenFiles)[number]
const screenSources = Object.fromEntries(
  screenFiles.map((file) => [file, read(file)]),
) as Record<ScreenFile, string>

describe('TrainingAcademy layout and entry contracts', () => {
  it('renders the design shell: .app > aside.rail + main, nothing invented around it', () => {
    expect(shellSource).toContain("'app rc'")
    expect(shellSource).toContain('<aside className="rail"')
    expect(shellSource).toContain('<main>{children}</main>')

    // The chrome the design does not have must stay gone. Matched as rendered
    // class names, not bare substrings, so a comment explaining WHY a wrapper
    // was removed does not read as the wrapper coming back.
    for (const invented of [
      'gk-root',
      'gk-app',
      'gk-mobile-nav',
      'crumb',
      'pagehead',
    ]) {
      expect(kitSource).not.toContain(`className="${invented}`)
      expect(shellSource).not.toContain(`className="${invented}`)
    }
  })

  it('gives every screen its own <section id> matching the design', () => {
    const expected: Record<ScreenFile, string> = {
      'Dashboard.tsx': 'dash',
      'Course.tsx': 'course',
      'Departments.tsx': 'dept',
      'LearnerProfile.tsx': 'learner',
      'ComplianceReport.tsx': 'report',
      'CourseConfig.tsx': 'config',
    }
    for (const file of screenFiles) {
      expect(screenSources[file]).toContain(`<section id="${expected[file]}"`)
    }
  })

  it('keeps the screen inventory to the design’s seven sections plus spec-207 People Movements', () => {
    // 'people' added 2026-07-31 by specs/207-people-substrate (PRD locked by
    // Mohan): joiner/offboard queues + MPLE download files. Deliberate
    // inventory change — this test is the required touch-point.
    expect([...SCREEN_SEGMENTS]).toEqual([
      'dashboard',
      'course',
      'departments',
      'learner',
      'team',
      'report',
      'people',
      'config',
    ])
    // Screens the mock does not contain must not come back as live imports or
    // routes. Checked as code, not prose: the file explains the removal.
    for (const retired of ['TrainingExplorer', 'MeMyTeam', 'CapabilityShortlist', 'Followups']) {
      expect(appSource).not.toContain(`import('./${retired}')`)
      expect(appSource).not.toContain(`<${retired}`)
    }
  })

  it('offers a rail button for every nav item, and routes each one', () => {
    // The design's rail lists six buttons; `team` is routable but reached from
    // the .mine block, not from nav.nav (design.body.html).
    const segHrefs = [...navSource.matchAll(/seg:\s*'([^']+)'[^}]*href:\s*'([^']+)'/g)].map(
      ([, segment, href]) => [href, segment],
    )
    expect(segHrefs).toEqual([
      ['#TrainingAcademy', 'dashboard'],
      ['#TrainingAcademy/departments', 'departments'],
      ['#TrainingAcademy/report', 'report'],
      ['#TrainingAcademy/course', 'course'],
      ['#TrainingAcademy/learner', 'learner'],
      ['#TrainingAcademy/people', 'people'],
      ['#TrainingAcademy/config', 'config'],
    ])

    // G-guard for the fallback's blind spot: a nav item whose seg has no screen
    // would silently render Dashboard — the menu works, the destination is
    // wrong, and nothing fails. That must break this test, not surprise a user.
    const segments = new Set<string>(SCREEN_SEGMENTS)
    const missing = NAV.filter((item) => !segments.has(item.seg)).map((item) => item.seg)
    expect(missing).toEqual([])
  })

  it('resolves the route by own property, so a prototype key cannot render', () => {
    // #TrainingAcademy/constructor must fall back, not call an inherited member. The
    // check runs on the RESOLVED segment, which covers the raw case too.
    expect(appSource).toContain('Object.prototype.hasOwnProperty.call(SCREENS, resolved)')
    expect(appSource).toContain('Object.prototype.hasOwnProperty.call(RETIRED_SEGMENTS, screen)')
    expect(appSource).toContain('render ?? SCREENS.dashboard')
  })

  it('keeps retired hashes alive as explicit redirects', () => {
    // #TrainingAcademy/trainings and #TrainingAcademy/me were this app's own screens. Old links
    // should reach the design's equivalents, not silently land on Dashboard.
    expect(appSource).toContain("trainings: 'course'")
    expect(appSource).toContain("me: 'team'")
  })

  it('passes the URL parameter to every screen that takes one', () => {
    expect(appSource).toContain('course: (param) => <Course initialTrainingId={param} />')
    expect(appSource).toContain('departments: (param) => <Departments initialDeptCode={param} />')
    expect(appSource).toContain('learner: (param) => <LearnerProfile employeeCode={param} />')
    // And the screen must honour it — a deep link that silently opens the wrong
    // course is worse than one that errors.
    expect(screenSources['Course.tsx']).toContain('initialTrainingId')
    expect(screenSources['Departments.tsx']).toContain('initialDeptCode')
  })

  it('marks the active rail item and gates admin behind adminOnly', () => {
    expect(shellSource).toContain("aria-current={view === item.view ? 'page' : undefined}")
    expect(shellSource).toContain('className="navadm"')
    // canMutate is also true for voc_agent, and Course config returns 403 for
    // that role — a nav item that always errors is worse than a hidden one.
    expect(navSource).toContain('adminOnly')
  })

  it('owns theme as data-theme on <html>, persisted and restored', () => {
    expect(shellSource).toContain('document.documentElement.dataset.theme')
    expect(shellSource).toContain('localStorage.setItem(THEME_KEY, theme)')
    expect(shellSource).toContain('data-theme-set="light"')
    expect(shellSource).toContain('data-theme-set="dark"')
    expect(shellSource).toContain('aria-pressed={theme === ')
    // Both themes must exist in the vendored CSS, or the toggle is decorative.
    expect(cssSource).toContain('html[data-theme="dark"]')
  })

  it('keeps the rail-collapse contract the design’s CSS keys off', () => {
    // Many rules in the vendored CSS hang off `.rc`; the class and its
    // persistence key are the contract.
    expect(shellSource).toContain('RAIL_KEY')
    expect(cssSource).toContain('.rc ')
  })

  it('never regrows an invented class in the vendored CSS', () => {
    // The defect five earlier ports died on: renaming the design's tokens and
    // inventing .gk-* names, leaving most of the design's vocabulary
    // unimplemented. The vendored CSS is the design's, verbatim.
    expect([...new Set(cssSource.match(/gk-[a-z-]+/g) ?? [])].sort()).toEqual(['gk-export', 'gk-learner-search-input'])
    // And the design's own token names must survive.
    for (const token of ['--o:', '--g:', '--grey:', '--dark:', '--assigned:']) {
      expect(cssSource).toContain(token)
    }
  })

  it('recovers from a stale lazy chunk instead of showing a blank page', () => {
    expect(appSource).toContain('getDerivedStateFromError')
    expect(appSource).toContain('TrainingAcademy was updated')
    expect(appSource).toContain('window.location.reload()')
  })
})
