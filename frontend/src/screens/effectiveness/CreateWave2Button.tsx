// CreateWave2Button — NOM-1 hand-off (FLOWS.md:495-510; pack/V2-EFFECT C9).
// design-gate: ignore — implemented FROM the vendored auteur pack
// specs/217-specialist-360-v2/design/V2-EFFECT.html (not up-tree of this folder).
//
// Sits on the not-in-cohort row only. Navigates to #waves with a short token; the
// candidate set goes through sessionStorage so thousands of ids never ride the URL.
// V2-WAVES owns the create; this screen NEVER writes a cohort / wave / member row and
// never calls POST /v1/waves (R36).
import type { EffectMemberRow, Nom1Payload } from '../../api/effect'
import { useV2Shell } from '../../lib/v2shell'
import { buildNom1Handoff } from './nom1'

export function CreateWave2Button({ payload, n, rows }: { payload: Nom1Payload | null; n: number | null; rows: EffectMemberRow[] }): React.JSX.Element | null {
  const { shell } = useV2Shell()
  if (!payload || !n || n <= 0) return null
  function onClick(): void {
    const token = crypto.randomUUID()
    const h = buildNom1Handoff(payload as Nom1Payload, token, {
      actor_email: shell?.identity.email ?? '', created_at: Date.now(), rows,
    })
    try {
      sessionStorage.setItem(h.key, JSON.stringify(h.stored))
    } catch {
      // storage unavailable — the hash still carries the token; V2-WAVES states the miss
    }
    location.hash = h.hash
  }
  return (
    <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm eff-nom1" disabled={!shell?.identity.email} onClick={onClick}>
      Review <span className="eff-mono">{payload.specialist_ids.length}</span>{n > payload.specialist_ids.length ? ` of ${n}` : ''} for next wave
    </button>
  )
}
