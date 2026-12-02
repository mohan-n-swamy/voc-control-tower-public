// nom1.ts — pure NOM-1 hand-off builder (C9), split from CreateWave2Button.tsx so the
// component file exports only components (react-refresh rule). No DOM, no network.
// The four NOM-1 keys travel with an account-bound, dated display snapshot.
// Navigation never changes membership.
import type { EffectMemberRow, Nom1Payload } from '../../api/effect'

export const NOM1_STORAGE_PREFIX = 'effect:nom1:'

export interface Nom1Context {
  actor_email: string
  created_at: number
  rows: Pick<EffectMemberRow, 'specialist_id' | 'emp_id' | 'name' | 'hub_name' | 'city_code' | 'baseline_n' | 'baseline_rate'>[]
}

export interface Nom1Handoff {
  key: string
  hash: string
  stored: Nom1Payload & Nom1Context & { from: 'effectiveness' }
}

/** Pure: builds the storage key, the stored payload and the target hash. */
export function buildNom1Handoff(payload: Nom1Payload, token: string, context: Nom1Context): Nom1Handoff {
  return {
    key: `${NOM1_STORAGE_PREFIX}${token}`,
    hash: `#waves?from=effectiveness&nom1=${encodeURIComponent(token)}`,
    stored: {
      cohort_type: payload.cohort_type,
      source_wave_id: payload.source_wave_id,
      specialist_ids: payload.specialist_ids,
      selection_rule: payload.selection_rule,
      from: 'effectiveness',
      actor_email: context.actor_email,
      created_at: context.created_at,
      rows: context.rows.map(({ specialist_id, emp_id, name, hub_name, city_code, baseline_n, baseline_rate }) =>
        ({ specialist_id, emp_id, name, hub_name, city_code, baseline_n, baseline_rate })),
    },
  }
}
