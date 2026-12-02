// TrainingAcademy navigation inventory — the single source for both the desktop rail
// (AcademyRail) and the mobile select (AcademyShell in academyKit).
//
// This lives in its own module rather than beside either component because both
// render it. They used to keep separate copies, and the copies drifted: the rail
// was rebuilt to the locked design while the mobile list still offered Capability
// Shortlist and Follow-ups (screens the design does not contain) and omitted
// Compliance report and Course config. One array, one inventory, no drift.
//
// Order is the design's own (PORT-SPEC §1 / the locked mock's rail). `seg` must
// match a key in AcademyApp's SCREENS map, or the entry navigates to a hash that
// falls back to Dashboard.

export type AcademyNavItem = {
  seg: string
  icon: string
  label: string
  href: string
  /**
   * Rendered only for `rbac_admin` — NOT for anyone who merely `canMutate`.
   *
   * The distinction is load-bearing: `canMutate` is true for `voc_agent` too,
   * and a voc_agent hitting Course config gets a backend 403 ("Admin access
   * required" — routes.py checks an explicit email allowlist). Offering a nav
   * item that always errors is worse than not offering it, so the predicate
   * must be `isAdmin`, not `canMutate`.
   */
  adminOnly?: boolean
}

/**
 * Every hash segment AcademyApp can render, in the order the routing table
 * declares them. Lives here, next to NAV, so the two inventories can be checked
 * against each other without importing a component module (JSX exports and the
 * react-refresh rule do not mix).
 *
 * AcademyApp asserts its own SCREENS keys equal this list, so the two cannot
 * drift; a test then asserts every NAV seg appears here. Adding a screen means
 * touching this array on purpose.
 */
export const SCREEN_SEGMENTS = [
  'dashboard',
  'course',
  'departments',
  'learner',
  'team',
  'report',
  'people',
  'config',
] as const

export type ScreenSegment = (typeof SCREEN_SEGMENTS)[number]

/**
 * Rail inventory, in the locked design's own order
 * (specs/075-TrainingAcademy-lms-v3/design/design.body.html, nav.nav then div.navadm).
 *
 * `team` is deliberately absent: the design reaches My team from the rail's
 * .mine block, not from a nav button. It is still a routable segment.
 */
export const NAV: AcademyNavItem[] = [
  { seg: 'dashboard', icon: 'dash', label: 'Dashboard', href: '#TrainingAcademy' },
  { seg: 'departments', icon: 'dept', label: 'Departments', href: '#TrainingAcademy/departments' },
  { seg: 'report', icon: 'report', label: 'Compliance report', href: '#TrainingAcademy/report' },
  { seg: 'course', icon: 'course', label: 'Course detail', href: '#TrainingAcademy/course' },
  { seg: 'learner', icon: 'learner', label: 'Learner profile', href: '#TrainingAcademy/learner' },
  { seg: 'people', icon: 'learner', label: 'People Movements', href: '#TrainingAcademy/people', adminOnly: true },
  { seg: 'config', icon: 'config', label: 'Course config', href: '#TrainingAcademy/config', adminOnly: true },
]
