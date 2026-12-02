/** C9 — NOM-1 hand-off payload/keys/hash pin (pure fn; no DOM needed). */
import { describe, expect, it } from 'vitest'
import { buildNom1Handoff, NOM1_STORAGE_PREFIX } from './nom1'

describe('buildNom1Handoff', () => {
  const payload = { cohort_type: 'hematoma', source_wave_id: 7, specialist_ids: [1, 2, 3], selection_rule: 'hematoma_rate_gt_4' }
  const context = { actor_email: 'fixture@example.test', created_at: 1000, rows: [] }

  it('navigates to #waves with from=effectiveness and a token, never a POST', () => {
    const h = buildNom1Handoff(payload, 'tok-1', context)
    expect(h.hash).toMatch(/^#waves\?.*from=effectiveness/)
    expect(h.hash).toContain('nom1=tok-1')
    expect(h.key).toBe(`${NOM1_STORAGE_PREFIX}tok-1`)
  })

  it('keeps nomination keys and binds the source snapshot to account and time', () => {
    const h = buildNom1Handoff(payload, 'tok-2', context)
    expect(Object.keys(h.stored).sort()).toEqual(['actor_email', 'cohort_type', 'created_at', 'from', 'rows', 'selection_rule', 'source_wave_id', 'specialist_ids'])
    expect(h.stored.actor_email).toBe(context.actor_email)
    expect(h.stored.created_at).toBe(1000)
    expect(h.stored.specialist_ids).toEqual([1, 2, 3])
  })
})
