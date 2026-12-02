import { TIER_RANK, rankOf } from './v2shell'

export const REPORT_PROVISIONAL = 3210
export const REPORT_ACTIVE = 3220
export const REPORT_INACTIVE = 3230
export const REPORT_SUSPENDED = 3240
export const REPORT_ARCHIVED = 3250
export const REPORT_SUPERSEDED = 3260
export const REPORT_PURGED = 3270

export interface NavItem {
  slug: string
  label: string
  state: number
}

export interface NavGroup {
  id: string
  label: string
  governance?: boolean
  items: NavItem[]
}

export const NAV_REGISTRY: NavGroup[] = [
  // One FieldSpecialist first — the default landing and primary entry (Mohan 2026-08-31).
  { id: 'specialist', label: 'One FieldSpecialist', items: [
    { slug: '#specialist', label: 'Search', state: REPORT_ACTIVE },
    { slug: '#specialist:{id}', label: 'FieldSpecialist record', state: REPORT_INACTIVE },
  ] },
  { id: 'plan', label: 'Plan visits', items: [
    { slug: '#visit', label: 'Visit plan', state: REPORT_ACTIVE },
    { slug: '#log', label: 'Training log', state: REPORT_ACTIVE },
  ] },
  { id: 'score', label: 'My scorecard', items: [
    { slug: '#scorecard', label: 'Scorecard', state: REPORT_ACTIVE },
  ] },
  { id: 'hot', label: 'Hotspots', items: [
    { slug: '#hotspots', label: 'Heat map', state: REPORT_ACTIVE },
  ] },
  { id: 'effect', label: 'Is training working', items: [
    { slug: '#effectiveness', label: 'Training effectiveness', state: REPORT_ACTIVE },
    { slug: '#effectiveness#induction', label: 'Induction grid', state: REPORT_ACTIVE },
  ] },
  { id: 'waves', label: 'Cohorts', items: [
    { slug: '#waves', label: 'Waves', state: REPORT_ACTIVE },
  ] },
  { id: 'voc', label: 'Complaints -> source', items: [
    { slug: '#pipeline', label: 'VoC case pipeline', state: REPORT_ACTIVE },
  ] },
  { id: 'reports', label: 'Reports', items: [
    { slug: '#report', label: 'Weekly and monthly report', state: REPORT_ACTIVE },
    { slug: '#fleet', label: 'Fleet and certification', state: REPORT_ACTIVE },
  ] },
  { id: 'raw', label: 'Check a number', items: [
    { slug: '#rows', label: 'Raw rows', state: REPORT_ACTIVE },
    { slug: '#definitions', label: 'Definitions and reconciliation', state: REPORT_ACTIVE },
  ] },
  { id: 'governance', label: 'Governance', governance: true, items: [
    { slug: '#governance', label: 'Access and export log', state: REPORT_ACTIVE },
    { slug: '#users', label: 'Users and roles', state: REPORT_ACTIVE },
  ] },
]

/**
 * GOV-3 · nav visibility by rank.
 *
 * `visibleGroups()` filtered on report state only — it had no tier predicate at
 * all, so every role saw every active item. At `org_viewer` the rail still
 * offered Governance and both of its items dead-ended, and
 * `auth_gate/main.py` degrades to `org_viewer` on any DB miss, so real users
 * reached it (QA, 2026-08-31).
 *
 * Deliberately narrow: ONLY the `governance` group is gated, at rbac_admin.
 * That rank is grounded — GOV-4 reads "Actor: A8 only", and Users-and-roles is
 * unambiguously admin. Every other group stays visible to everyone, exactly as
 * today. Per-item ranks for the rest of the v2 rail are a product decision the
 * spec does not enumerate, and inventing them here would hide screens from
 * people who can currently use them.
 *
 * Fail-closed: no tier (shell context failed, or the field is absent) hides
 * governance. An rbac_admin caught by the degrade transiently loses the
 * governance nav and gets it back on refresh — strictly better than restoring
 * dead links for everyone.
 */
export const GOVERNANCE_MIN_RANK = TIER_RANK.rbac_admin

export function visibleGroups(tier?: string | null): NavGroup[] {
  const rank = rankOf(tier)
  return NAV_REGISTRY
    .filter(group => !group.governance || rank >= GOVERNANCE_MIN_RANK)
    .map(group => ({ ...group, items: group.items.filter(item => item.state === REPORT_ACTIVE) }))
    .filter(group => group.items.length > 0)
}
