import type { CohortType } from '../../api/waves'
import { NOM1_STORAGE_PREFIX } from '../effectiveness/nom1'

export const NOMINATION_TTL_MS = 30 * 60 * 1000
export interface WaveCandidate {
  specialist_id: number
  name: string | null
  emp_id: string | null
  hub: string | null
  city: string | null
  draws_n: number | null
  baseline_rate: number | null
}
export interface WaveNomination {
  source: 'effectiveness' | 'heatmap'
  cohort_type: CohortType | null
  source_wave_id: number | null
  selection_rule: string
  candidates: WaveCandidate[]
  expires_at: number | null
  storage_key: string | null
}
const TYPES = new Set(['hematoma', 'painful_prick_vpp', 'paediatric', 'difficult_vein', 'geriatric', 'post_induction_refresher'])
const validId = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v > 0
const text = (v: unknown): string | null => typeof v === 'string' ? v : null
const number = (v: unknown): number | null => typeof v === 'number' && Number.isFinite(v) ? v : null

/** Read-only proposal. The write endpoints revalidate every canonical ID. */
export function readWaveNomination(hash: string, email: string, storage: Pick<Storage, 'getItem'>, now = Date.now()): {
  nomination: WaveNomination | null; error: string | null
} {
  const q = new URLSearchParams(hash.includes('?') ? hash.slice(hash.indexOf('?') + 1) : '')
  if (!q.has('nom1') && !q.has('specialist') && !q.has('from') && !q.has('source')) return { nomination: null, error: null }
  try {
    if (q.get('from') === 'effectiveness' && q.get('nom1')) {
      const key = `${NOM1_STORAGE_PREFIX}${q.get('nom1')}`
      let raw: string | null
      try { raw = storage.getItem(key) } catch { throw new Error('Candidate storage is unavailable. Allow browser storage and send the list again.') }
      if (!raw) throw new Error('Candidate list is missing. Return to Training effectiveness and send it again.')
      const p = JSON.parse(raw)
      if (!p || p.from !== 'effectiveness' || !email || p.actor_email !== email) {
        throw new Error('Candidate list belongs to another session. Return to Training effectiveness and send it again.')
      }
      if (typeof p.created_at !== 'number' || !Number.isFinite(p.created_at) || p.created_at > now || now - p.created_at >= NOMINATION_TTL_MS) {
        throw new Error('Candidate list expired. Return to Training effectiveness and send a fresh list.')
      }
      if (!TYPES.has(p.cohort_type) || typeof p.selection_rule !== 'string' ||
          !(p.source_wave_id === null || validId(p.source_wave_id)) ||
          !Array.isArray(p.specialist_ids) || !p.specialist_ids.length || !p.specialist_ids.every(validId) ||
          new Set(p.specialist_ids).size !== p.specialist_ids.length || !Array.isArray(p.rows)) throw new Error('Invalid candidate list.')
      const byId = new Map<number, WaveCandidate>()
      for (const r of p.rows) {
        if (!r || !validId(r.specialist_id) || byId.has(r.specialist_id)) throw new Error('Invalid candidate identities.')
        byId.set(r.specialist_id, { specialist_id: r.specialist_id, name: text(r.name), emp_id: text(r.emp_id),
          hub: text(r.hub_name), city: text(r.city_code), draws_n: number(r.baseline_n), baseline_rate: number(r.baseline_rate) })
      }
      if (byId.size !== p.specialist_ids.length || !p.specialist_ids.every((id: number) => byId.has(id))) throw new Error('Candidate rows do not match the proposed IDs.')
      return { nomination: { source: 'effectiveness', cohort_type: p.cohort_type, source_wave_id: p.source_wave_id,
        selection_rule: p.selection_rule, candidates: p.specialist_ids.map((id: number) => byId.get(id)!),
        expires_at: p.created_at + NOMINATION_TTL_MS, storage_key: key }, error: null }
    }
    if (q.get('source') === 'heatmap' && /^[1-9][0-9]*$/.test(q.get('specialist') ?? '')) {
      const id = Number(q.get('specialist'))
      if (!validId(id)) throw new Error('Invalid FieldSpecialist ID in candidate link.')
      return { nomination: { source: 'heatmap', cohort_type: null, source_wave_id: null,
        selection_rule: q.get('reason') ?? '', expires_at: null, storage_key: null,
        candidates: [{ specialist_id: id, name: null, emp_id: null, hub: null, city: null, draws_n: null, baseline_rate: null }] }, error: null }
    }
    throw new Error('Candidate link is invalid. Return to its source and send it again.')
  } catch (e) {
    return { nomination: null, error: e instanceof SyntaxError ? 'Candidate list is invalid. Send it again from its source.' : (e as Error).message }
  }
}
