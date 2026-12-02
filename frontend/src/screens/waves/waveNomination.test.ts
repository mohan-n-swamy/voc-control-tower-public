import { describe, expect, it } from 'vitest'
import { buildNom1Handoff } from '../effectiveness/nom1'
import { NOMINATION_TTL_MS, readWaveNomination } from './waveNomination'

const email = 'fixture@example.test'
const h = buildNom1Handoff({ cohort_type: 'hematoma', source_wave_id: 7, specialist_ids: [101], selection_rule: 'reviewed criterion' }, 'fixture', {
  actor_email: email, created_at: 1000,
  rows: [{ specialist_id: 101, name: 'Fixture', emp_id: 'EMP101', hub_name: null, city_code: 'BLR', baseline_n: 0, baseline_rate: null }],
})
const storage = (payload: unknown = h.stored) => ({ getItem: () => JSON.stringify(payload) })

describe('candidate handoff validation', () => {
  it('reads an account-bound snapshot, preserving zero versus unavailable', () => {
    const result = readWaveNomination(h.hash, email, storage(), 2000)
    expect(result.error).toBeNull()
    expect(result.nomination?.candidates).toEqual([{ specialist_id: 101, name: 'Fixture', emp_id: 'EMP101', hub: null, city: 'BLR', draws_n: 0, baseline_rate: null }])
    expect(result.nomination?.cohort_type).toBe('hematoma')
  })
  it('rejects missing, expired, future and foreign-account lists', () => {
    expect(readWaveNomination(h.hash, email, { getItem: () => null }).error).toContain('missing')
    expect(readWaveNomination(h.hash, email, { getItem: () => { throw new Error('disabled') } }).error).toContain('storage is unavailable')
    expect(readWaveNomination(h.hash, email, storage(), 1000 + NOMINATION_TTL_MS).error).toContain('expired')
    expect(readWaveNomination(h.hash, email, storage(), 999).nomination).toBeNull()
    expect(readWaveNomination(h.hash, 'other@example.test', storage(), 2000).error).toContain('another session')
  })
  it('rejects malformed, duplicated, invalid or mismatched canonical IDs', () => {
    for (const override of [{ specialist_ids: [101, 101] }, { specialist_ids: ['101'] }, { specialist_ids: [-1] },
      { specialist_ids: [9007199254740992] }, { specialist_ids: [202] }, { cohort_type: 'unknown' }, { rows: [null] }]) {
      expect(readWaveNomination(h.hash, email, storage({ ...h.stored, ...override }), 2000).nomination).toBeNull()
    }
    expect(readWaveNomination(h.hash, email, { getItem: () => '{' }, 2000).error).toContain('invalid')
  })
  it('reads a Heatmap ID and reason without inventing identity, rate or cohort type', () => {
    const result = readWaveNomination('#waves?source=heatmap&specialist=101&reason=Review+VPP', email, storage())
    expect(result.nomination?.selection_rule).toBe('Review VPP')
    expect(result.nomination?.cohort_type).toBeNull()
    expect(result.nomination?.candidates[0].name).toBeNull()
    for (const id of ['0', '-1', '1.2', 'NaN', '1e3', '9007199254740992']) {
      expect(readWaveNomination(`#waves?source=heatmap&specialist=${id}`, email, storage()).nomination).toBeNull()
    }
    expect(readWaveNomination('#waves?source=unknown&specialist=101', email, storage()).nomination).toBeNull()
    expect(readWaveNomination('#waves:7', email, storage())).toEqual({ nomination: null, error: null })
  })
})
