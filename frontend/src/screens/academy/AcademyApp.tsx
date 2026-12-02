// AcademyApp.tsx — routing hub for the TrainingAcademy (training visibility) surface.
//
// Parses the `#TrainingAcademy[/segment][/param]` hash family and renders the matching
// screen. The inventory is the seven views in the locked design mock
// (specs/075-TrainingAcademy-lms-v3/design/PORT-SPEC.md §1): #TrainingAcademy (dash),
// /departments, /report, /course, /learner/{code}, /config, /me (team).
//
// Capability Shortlist and Follow-ups were removed 2026-07-28: neither exists
// in the locked design (zero occurrences in the mock), so they were routes the
// design does not have. Their API client functions survive in lib/academy-api.ts
// and the backend endpoints are untouched. Each screen is a separate
// React.lazy chunk (one bundle per surface) so the initial Dashboard load does
// not pull the heavyweight Explorer/Profile charts.
//
// The `/` separator is INTENTIONAL and differs from the rest of VOC CT's
// `:` separator (#case:4567). TrainingAcademy slugs are user-facing and read like paths
// (#TrainingAcademy/learner/OH1234); they never pass through lib/hash.parseSlug.
//
// Unknown #TrainingAcademy/<x> segments intentionally fall back to Dashboard (S1), not
// an error page. S1 is the documented TrainingAcademy landing and the surrounding app
// has no user-facing 404 route; Dashboard is the least surprising recovery.
//
// Each screen renders inside its own AcademyShell (left-rail nav from academyKit,
// styled by academy-design.css — the faithful port of the claude.ai/design mocks);
// the screens own their ≤640px layout. Degraded state: if the lazy chunk fails to
// load, Suspense fallback shows a spinner — never a blank page (ui-flow.md).
import { Component, Suspense, lazy, useEffect, useState, type ReactNode } from 'react'
import { AcademyLegendProvider } from './academyKit'
import { parseAcademy } from './academyRoute'
import type { ScreenSegment } from './academyNav'
import './academy-design.css'

// Screen inventory = the locked design's seven sections, nothing more:
// dash · dept · learner · course · report · team · config.
// (specs/075-TrainingAcademy-lms-v3/design/design.js showView() enumerates exactly
// these ids.) The old TrainingExplorer and MeMyTeam screens were this app's
// own inventions with no counterpart in the mock; `course` and `team` are the
// design's equivalents and replace them.
const Dashboard = lazy(() => import('./Dashboard'))
const Departments = lazy(() => import('./Departments'))
const LearnerProfile = lazy(() => import('./LearnerProfile'))
const Course = lazy(() => import('./Course'))
const ComplianceReport = lazy(() => import('./ComplianceReport'))
const CourseConfig = lazy(() => import('./CourseConfig'))
const MyTeam = lazy(() => import('./MyTeam'))
const PeopleMovements = lazy(() => import('./PeopleMovements'))

import { AcademyTour, TOUR_SEEN_KEY } from './AcademyTour'

// `sub` is everything after `#TrainingAcademy` (may be '' or start with '/').
// App.tsx passes academySub state here (from parseHash tab field).


const FALLBACK = (
  <div
    role="status"
    aria-live="polite"
    aria-label="Loading TrainingAcademy"
    style={{
      display: 'grid',
      gap: 10,
      padding: 24,
      maxWidth: 560,
    }}
  >
    {[100, 84, 62].map((width) => (
      <span
        key={width}
        aria-hidden="true"
        style={{
          display: 'block',
          width: `${width}%`,
          height: 14,
          borderRadius: 6,
          background: 'var(--brand-border, #E4E4E0)',
        }}
      />
    ))}
  </div>
)

class AcademyRouteErrorBoundary extends Component<
  { children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    if (!this.state.failed) return this.props.children
    return (
      <section id="dash" role="alert">
        <div className="card">
          <h1>TrainingAcademy was updated</h1>
          <p>This page could not load its latest files. Refresh to continue.</p>
          <button type="button" className="btn prim" onClick={() => window.location.reload()}>
            Refresh page
          </button>
        </div>
      </section>
    )
  }
}

// One place that maps a hash segment to its screen. A lookup rather than a
// chain of `screen === 'x' &&` guards: the old shape repeated every segment
// name twice (once to render, once to exclude from the fallback), so removing
// a screen meant editing both lists and a missed edit rendered two screens at
// once. Here an unlisted segment simply has no entry and falls through.
// Typed as Record<ScreenSegment, …> rather than Record<string, …>: the compiler
// now rejects a missing screen AND an unlisted one, so the routing table cannot
// drift from the segment inventory in academyNav without failing the build.
const SCREENS: Record<ScreenSegment, (param: string | null) => JSX.Element> = {
  dashboard: () => <Dashboard />,
  departments: (param) => <Departments initialDeptCode={param} />,
  learner: (param) => <LearnerProfile employeeCode={param} />,
  course: (param) => <Course initialTrainingId={param} />,
  report: () => <ComplianceReport />,
  config: () => <CourseConfig />,
  people: () => <PeopleMovements />,
  // Reached from the rail's .mine block, not a nav button — the design has no
  // "My team" nav item (design.body.html: nav.nav lists six, .mine links here).
  team: () => <MyTeam />,
}

// Retired hash segments kept as redirects, not routes. #TrainingAcademy/trainings and
// #TrainingAcademy/me were this app's own screens; the design's equivalents are
// `course` and `team`. Old links stay alive instead of silently 404-ing to the
// dashboard with no explanation.
const RETIRED_SEGMENTS: Record<string, ScreenSegment> = {
  trainings: 'course',
  me: 'team',
}

// Unknown #TrainingAcademy/<x> segment → Dashboard (the documented landing). The
// surrounding app has no user-facing 404 route, so this is the least
// surprising recovery. Retired segments (capability, followups) land here too.
function renderScreen(screen: string, param: string | null): JSX.Element {
  // Own-property lookup only. A hash like #TrainingAcademy/constructor must not reach an
  // inherited Object.prototype member and be called as if it were a screen.
  const resolved = Object.prototype.hasOwnProperty.call(RETIRED_SEGMENTS, screen)
    ? RETIRED_SEGMENTS[screen]
    : screen
  const render = Object.prototype.hasOwnProperty.call(SCREENS, resolved)
    ? SCREENS[resolved as ScreenSegment]
    : undefined
  return (render ?? SCREENS.dashboard)(param)
}

export function AcademyApp({ sub }: { sub: string }) {
  const { screen, param } = parseAcademy(sub)
  // Guided tour lives HERE, not in the shell: every screen remounts its own
  // AcademyShell on navigation, so shell-held tour state died the moment a
  // step crossed screens (caught live 2026-07-31). AcademyApp survives hash
  // changes, so steps can walk the real screens. The rail button reaches us
  // via a window event because the shell is many mounts away.
  const [tourOpen, setTourOpen] = useState(false)
  useEffect(() => {
    const open = () => setTourOpen(true)
    window.addEventListener('TrainingAcademy:open-tour', open)
    try {
      if (!localStorage.getItem(TOUR_SEEN_KEY)) setTourOpen(true)
    } catch { /* private mode: no auto-open */ }
    return () => window.removeEventListener('TrainingAcademy:open-tour', open)
  }, [])
  return (
    <>
      {/* Outside the keyed boundary: key={sub} remounts everything below on
          every hash change, and the tour must keep its step across screens. */}
      {tourOpen && <AcademyTour onClose={() => setTourOpen(false)} />}
      <AcademyRouteErrorBoundary key={sub}>
        <AcademyLegendProvider>
          <Suspense fallback={FALLBACK}>{renderScreen(screen, param)}</Suspense>
        </AcademyLegendProvider>
      </AcademyRouteErrorBoundary>
    </>
  )
}
