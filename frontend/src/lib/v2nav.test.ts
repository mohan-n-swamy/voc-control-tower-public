/**
 * GOV-3 · the rail is rank-aware.
 *
 * `visibleGroups()` had no tier predicate at all — it filtered on report state
 * only, so every role saw every active item. At `org_viewer` the rail still
 * offered Governance and both items dead-ended, and `auth_gate/main.py`
 * degrades to `org_viewer` on any DB miss, so real users reached it.
 */
import { describe, expect, it } from 'vitest'
import { visibleGroups } from './v2nav'

const ids = (tier?: string | null) => visibleGroups(tier).map(g => g.id)

describe('GOV-3 governance gate', () => {
  it('hides governance from a viewer', () => {
    expect(ids('org_viewer')).not.toContain('governance')
  })

  it('shows governance to rbac_admin', () => {
    expect(ids('rbac_admin')).toContain('governance')
  })

  it('fails closed when the tier is unknown or the context failed', () => {
    // The auth_gate DB-miss degrade makes this a real state, not a hypothetical.
    for (const t of [undefined, null, '', 'nonsense']) {
      expect(ids(t)).not.toContain('governance')
    }
  })

  it('hides governance from every tier below rbac_admin', () => {
    for (const t of ['trainer', 'voc_agent', 'stakeholder', 'hmo', 'logistic_manager', 'city_head', 'training_team']) {
      expect(ids(t), `${t} should not see governance`).not.toContain('governance')
    }
  })
})

describe('the gate is narrow by design', () => {
  // Per-item ranks for the rest of the rail are a product decision the spec does
  // not enumerate. Hiding more than governance would remove screens people can
  // use today, so every other group must stay visible at every tier.
  const NON_GOV = ['specialist', 'plan', 'score', 'hot', 'effect', 'waves', 'voc', 'reports', 'raw']

  it('leaves every non-governance group visible to a viewer', () => {
    expect(ids('org_viewer')).toEqual(NON_GOV)
  })

  it('keeps One FieldSpecialist first', () => {
    expect(ids('rbac_admin')[0]).toBe('specialist')
  })
})
