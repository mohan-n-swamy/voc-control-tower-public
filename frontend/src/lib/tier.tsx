/**
 * TierContext — single source of truth for the signed-in user's M24
 * RBAC tier (`org_viewer` | `voc_agent` | `rbac_admin`).
 *
 * 2026-05-19 RBAC v1.1 — added so AppShell can filter nav, screens
 * can hide mutation controls, and downstream views can render the
 * read-only banner without each component fetching /auth/whoami.
 *
 * Mechanism:
 *  - TierProvider fetches /auth/whoami once at mount.
 *  - useTier() exposes { email, tier, isLoading, canMutate, isViewer, isAdmin }.
 *  - Default tier while loading = 'org_viewer' (safer floor — buttons
 *    stay hidden during the fetch race; flip to 'voc_agent' only after
 *    the API confirms).
 *  - On fetch failure, stays 'org_viewer' (matches backend degrade
 *    contract in src/services/auth_gate/main.py /auth/whoami).
 *
 * Read in screens via:
 *    import { useTier } from '../lib/tier'
 *    const { canMutate, isViewer } = useTier()
 *    {canMutate && <button>Resolve</button>}
 */

import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'

// G-9 ladder (spec 217, decisions-G9-R6-R49-LOCKED.md). Ranks live in
// src/shared/auth_gate.py TIER_ORDER; the frontend mirror is
// screens/specialistRecord/recordHelpers.ts TIER_RANK.
export type Tier =
  | 'org_viewer' | 'trainer' | 'voc_agent' | 'stakeholder'
  | 'hmo' | 'logistic_manager' | 'city_head' | 'training_team' | 'rbac_admin'

interface TierContextValue {
  email: string | null
  tier: Tier
  isLoading: boolean
  /** True when tier has rights to perform mutations (voc_agent or rbac_admin). */
  canMutate: boolean
  /** True when tier is the read-only floor (org_viewer). */
  isViewer: boolean
  /** True when tier can manage rbac.user_role (rbac_admin only). */
  isAdmin: boolean
}

const DEFAULT_VALUE: TierContextValue = {
  email: null,
  tier: 'org_viewer',
  isLoading: true,
  canMutate: false,
  isViewer: true,
  isAdmin: false,
}

const TierContext = createContext<TierContextValue>(DEFAULT_VALUE)

interface WhoamiResponse {
  authed: boolean
  email?: string
  exp?: number
  tier?: Tier
}

function deriveValue(email: string | null, tier: Tier, isLoading: boolean): TierContextValue {
  return {
    email,
    tier,
    isLoading,
    canMutate: tier === 'voc_agent' || tier === 'rbac_admin',
    isViewer: tier === 'org_viewer',
    isAdmin: tier === 'rbac_admin',
  }
}

export function TierProvider({ children }: { children: ReactNode }) {
  const [value, setValue] = useState<TierContextValue>(DEFAULT_VALUE)

  useEffect(() => {
    let cancelled = false
    fetch('/auth/whoami', { credentials: 'same-origin' })
      .then(r => (r.ok ? r.json() : null))
      .then((data: WhoamiResponse | null) => {
        if (cancelled) return
        if (data && data.authed) {
          const tier: Tier = (data.tier as Tier) || 'org_viewer'
          setValue(deriveValue(data.email ?? null, tier, false))
        } else {
          // Not authed — keep the floor tier; the auth_request gate
          // upstream will already have redirected unauthed users.
          setValue(deriveValue(null, 'org_viewer', false))
        }
      })
      .catch(err => {
        console.error('[TierProvider] /auth/whoami failed:', err)
        if (!cancelled) setValue(deriveValue(null, 'org_viewer', false))
      })
    return () => {
      cancelled = true
    }
  }, [])

  return <TierContext.Provider value={value}>{children}</TierContext.Provider>
}

/* eslint-disable-next-line react-refresh/only-export-components */
export function useTier(): TierContextValue {
  return useContext(TierContext)
}
