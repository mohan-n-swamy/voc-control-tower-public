/**
 * UsersRoles — #users screen for the rbac_admin tier.
 *
 * RBAC v1.1 (2026-05-19). Backs the /admin/rbac/* routes added to
 * auth_gate. Only rendered when useTier().isAdmin is true; the route
 * is otherwise gated by both the deep-link toast guard (App.tsx) and
 * a backend 403 from require_rbac_admin.
 *
 * Surfaces:
 *  - Table of all grants (active + history) — read via GET /admin/rbac/users
 *  - Grant form (email + tier + expiry + notes) — POST /admin/rbac/grant
 *  - Revoke button per active row — POST /admin/rbac/revoke (asks for reason)
 *
 * Path note: routes live under /admin/rbac/* (NOT /api/orch/* or
 * /voc-complaints/*) because nginx routes that prefix straight to
 * auth_gate. apiFetch/apiPost wire credentials so the session cookie
 * + X-Auth-Email reach the upstream.
 */

import { useEffect, useState } from 'react'
import { AppShell } from '../components/AppShell'
import { Icon } from '../components/Icon'
import { ErrorBanner, EmptyState, SkeletonRows } from '../components/UXStates'
import { apiFetch, apiPost } from '../api/client'
import { useTier } from '../lib/tier'
import { fmtIST } from '../lib/time'

// VOC tiers + Netra review tiers (reviewer/adjudicator). Both are granted from
// this one panel and stored in rbac.user_role. See TIER_OPTIONS for grouping.
type Tier = 'voc_agent' | 'stakeholder' | 'rbac_admin' | 'reviewer' | 'adjudicator'

interface UserRoleRow {
  user_role_id: number
  email: string
  tier: Tier
  granted_at: string
  granted_by: string
  expires_at: string | null
  active: boolean
  notes: string | null
  inserted_at: string
  updated_at: string
}

interface GrantResponse {
  user_role_id: number
  email: string
  tier: string
  granted_at: string
  granted_by: string
}

interface RevokeResponse {
  email: string
  tier: string
  revoked_at: string
  revoked_by: string
}

// specs/203 (2026-07-22) — voc_complaints.TelephonyProvider_agent rows from
// /admin/rbac/TelephonyProvider-agents/*. agentID is case-sensitive (CloudAgent);
// email is the lowercase SSO identity the dial route resolves from.
interface TelephonyProviderAgentRow {
  email: string
  TelephonyProvider_agent_id: string
  display_name: string | null
  active: boolean
  created_at: string
  updated_at: string
  created_by: string | null
}

// Grouped so the one dropdown separates the two products that share
// rbac.user_role: VOC (Control Tower access) and Netra (grooming-audit review).
// An rbac_admin grants both from here. Netra reads reviewer/adjudicator via its
// own path; the VOC resolver ignores them (does not affect VOC nav/PII tier).
interface TierOption { value: Tier; label: string; hint: string }
const TIER_GROUPS: Array<{ group: string; options: TierOption[] }> = [
  {
    group: 'VOC — Control Tower',
    options: [
      { value: 'voc_agent',   label: 'VOC Agent',   hint: 'Full case-work + PII reveal + mutations' },
      { value: 'rbac_admin',  label: 'RBAC Admin',  hint: 'All VOC Agent rights PLUS Users & Roles management' },
      { value: 'stakeholder', label: 'Stakeholder', hint: 'v1.1 future tier — per-action scope (M21)' },
    ],
  },
  {
    group: 'Netra — Grooming Audit',
    options: [
      { value: 'reviewer',    label: 'Reviewer',    hint: 'Netra: blind-score the sampled review worklist' },
      { value: 'adjudicator', label: 'Adjudicator', hint: 'Netra: resolve reviewer-vs-model disagreements into truth labels' },
    ],
  },
]

function fmtDate(iso: string | null): string {
  return fmtIST(iso)
}

function TierBadge({ tier }: { tier: Tier }) {
  // VOC tiers = warm/violet; Netra tiers = teal/green so the two products read
  // apart at a glance in a mixed grant list.
  const color =
    tier === 'rbac_admin'  ? '#7C3AED' :
    tier === 'voc_agent'   ? '#F7941D' :
    tier === 'stakeholder' ? '#0EA5E9' :
    tier === 'reviewer'    ? '#17A578' :
    tier === 'adjudicator' ? '#0F766E' :
                             '#0EA5E9'
  return (
    <span style={{
      display: 'inline-block', padding: '2px 8px', borderRadius: 999,
      background: `${color}1A`, color, fontWeight: 600, fontSize: 11,
      letterSpacing: '.02em',
    }}>{tier}</span>
  )
}

export function UsersRoles() {
  const { isAdmin, isLoading: tierLoading } = useTier()

  // Server state
  const [rows, setRows] = useState<UserRoleRow[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)

  // Grant form state
  const [showGrantForm, setShowGrantForm] = useState(false)
  const [grantEmail, setGrantEmail] = useState('')
  const [grantTier, setGrantTier] = useState<Tier>('voc_agent')
  const [grantExpiry, setGrantExpiry] = useState('')
  const [grantNotes, setGrantNotes] = useState('')
  const [grantSubmitting, setGrantSubmitting] = useState(false)
  const [grantError, setGrantError] = useState<string | null>(null)

  // Per-row revoke state. F-015 2026-05-19: native prompt() replaced with
  // an inline confirm dialog that matches the rest of the app's chrome.
  // `revokeTarget` is the row queued for revoke; null = no dialog open.
  const [revokingId, setRevokingId] = useState<number | null>(null)
  const [revokeTarget, setRevokeTarget] = useState<UserRoleRow | null>(null)
  const [revokeReason, setRevokeReason] = useState('')
  const [revokeError, setRevokeError] = useState<string | null>(null)

  // TelephonyProvider agents section state (specs/203 — mig-170 map CRUD)
  const [agentRows, setAgentRows] = useState<TelephonyProviderAgentRow[] | null>(null)
  const [agentError, setAgentError] = useState<string | null>(null)
  const [showAgentForm, setShowAgentForm] = useState(false)
  const [agentEmail, setAgentEmail] = useState('')
  const [agentId, setAgentId] = useState('')
  const [agentName, setAgentName] = useState('')
  const [agentSubmitting, setAgentSubmitting] = useState(false)
  const [agentFormError, setAgentFormError] = useState<string | null>(null)
  const [togglingEmail, setTogglingEmail] = useState<string | null>(null)

  const refresh = async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await apiFetch<UserRoleRow[]>('/admin/rbac/users')
      setRows(data)
    } catch (e) {
      console.error('[UsersRoles] list failed:', e)
      setError((e as Error)?.message ?? 'Failed to load Users & Roles')
    } finally {
      setLoading(false)
    }
  }

  const refreshAgents = async () => {
    setAgentError(null)
    try {
      const data = await apiFetch<TelephonyProviderAgentRow[]>('/admin/rbac/TelephonyProvider-agents')
      setAgentRows(data)
    } catch (e) {
      console.error('[UsersRoles] TelephonyProvider agents list failed:', e)
      setAgentError((e as Error)?.message ?? 'Failed to load TelephonyProvider agents')
    }
  }

  useEffect(() => {
    if (tierLoading) return
    if (!isAdmin) {
      setLoading(false)
      return
    }
    refresh()
    refreshAgents()
  }, [tierLoading, isAdmin])

  const onGrantSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!grantEmail.trim()) return
    setGrantSubmitting(true)
    setGrantError(null)
    try {
      await apiPost<unknown, GrantResponse>('/admin/rbac/grant', {
        email: grantEmail.trim().toLowerCase(),
        tier: grantTier,
        expires_at: grantExpiry ? new Date(grantExpiry).toISOString() : null, // ist-lint-exempt: non-display
        notes: grantNotes.trim() || null,
      })
      setGrantEmail('')
      setGrantNotes('')
      setGrantExpiry('')
      setShowGrantForm(false)
      await refresh()
    } catch (e) {
      console.error('[UsersRoles] grant failed:', e)
      setGrantError((e as Error)?.message ?? 'Grant failed')
    } finally {
      setGrantSubmitting(false)
    }
  }

  // Open the inline confirm dialog. Actual API call happens from the dialog's
  // Revoke button via `submitRevoke()` below.
  const onRevoke = (row: UserRoleRow) => {
    setRevokeReason('')
    setRevokeError(null)
    setRevokeTarget(row)
  }

  const closeRevokeDialog = () => {
    setRevokeTarget(null)
    setRevokeReason('')
    setRevokeError(null)
  }

  const submitRevoke = async () => {
    if (!revokeTarget) return
    setRevokingId(revokeTarget.user_role_id)
    setRevokeError(null)
    try {
      await apiPost<unknown, RevokeResponse>('/admin/rbac/revoke', {
        email: revokeTarget.email,
        tier: revokeTarget.tier,
        reason: revokeReason.trim() || null,
      })
      closeRevokeDialog()
      await refresh()
    } catch (e) {
      console.error('[UsersRoles] revoke failed:', e)
      setRevokeError((e as Error)?.message ?? 'unknown error')
    } finally {
      setRevokingId(null)
    }
  }

  // --- TelephonyProvider agents (specs/203) ------------------------------------------

  const resetAgentForm = () => {
    setAgentEmail('')
    setAgentId('')
    setAgentName('')
    setAgentFormError(null)
  }

  const onAgentSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!agentEmail.trim() || !agentId.trim()) return
    setAgentSubmitting(true)
    setAgentFormError(null)
    try {
      await apiPost<unknown, TelephonyProviderAgentRow>('/admin/rbac/TelephonyProvider-agents/upsert', {
        email: agentEmail.trim().toLowerCase(),
        TelephonyProvider_agent_id: agentId.trim(),
        display_name: agentName.trim() || null,
        active: true,
      })
      resetAgentForm()
      setShowAgentForm(false)
      await refreshAgents()
    } catch (e2) {
      console.error('[UsersRoles] agent upsert failed:', e2)
      setAgentFormError((e2 as Error)?.message ?? 'Save failed')
    } finally {
      setAgentSubmitting(false)
    }
  }

  const onAgentEdit = (row: TelephonyProviderAgentRow) => {
    setAgentEmail(row.email)
    setAgentId(row.TelephonyProvider_agent_id)
    setAgentName(row.display_name ?? '')
    setAgentFormError(null)
    setShowAgentForm(true)
  }

  const onAgentToggle = async (row: TelephonyProviderAgentRow) => {
    setTogglingEmail(row.email)
    setAgentError(null)
    try {
      if (row.active) {
        await apiPost<unknown, TelephonyProviderAgentRow>('/admin/rbac/TelephonyProvider-agents/deactivate', {
          email: row.email,
        })
      } else {
        // Re-activation = upsert with the row's existing values + active=true.
        await apiPost<unknown, TelephonyProviderAgentRow>('/admin/rbac/TelephonyProvider-agents/upsert', {
          email: row.email,
          TelephonyProvider_agent_id: row.TelephonyProvider_agent_id,
          display_name: row.display_name,
          active: true,
        })
      }
      await refreshAgents()
    } catch (e) {
      console.error('[UsersRoles] agent toggle failed:', e)
      setAgentError((e as Error)?.message ?? 'Toggle failed')
    } finally {
      setTogglingEmail(null)
    }
  }

  // Non-admin guard. Shouldn't fire (AppShell hides the nav + the
  // deep-link guard redirects), but defense-in-depth at the screen
  // boundary — backend will also 403 every call.
  if (!tierLoading && !isAdmin) {
    return (
      <AppShell active="users" dense>
        <div style={{ padding: 40 }}>
          <EmptyState
            icon="lock"
            title="Admin only"
            hint="Users & Roles is for the rbac_admin tier. Ask an existing admin to grant you the role."
          />
        </div>
      </AppShell>
    )
  }

  const activeRows = (rows ?? []).filter(r => r.active)
  const historyRows = (rows ?? []).filter(r => !r.active)

  return (
    <AppShell active="users" breadcrumbs={['Users & Roles']} dense>
      <div style={{ padding: 24, maxWidth: 1200, margin: '0 auto' }}>
        <header style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 24 }}>
          <div>
            <h1 style={{ font: '600 28px/1.2 var(--font, system-ui)', margin: 0 }}>
              Users &amp; Roles
            </h1>
            <p style={{ color: 'var(--brand-text-disabled, rgba(0,0,0,.55))', marginTop: 4, fontSize: 13 }}>
              Grant or revoke VOC tiers (Agent, RBAC Admin) and Netra tiers (Reviewer, Adjudicator) on{' '}
              <code>rbac.user_role</code>. Anyone at <code>@ops.example.net</code> who is NOT in this table
              has the <code>org_viewer</code> (read-only) tier by default.
            </p>
          </div>
          <button
            type="button"
            className="btn btn--primary"
            onClick={() => setShowGrantForm(v => !v)}
            disabled={loading}
          >
            <Icon name="user-plus" size={14} style={{ marginRight: 6 }} />
            {showGrantForm ? 'Cancel' : 'Grant role'}
          </button>
        </header>

        {showGrantForm && (
          <form
            onSubmit={onGrantSubmit}
            style={{
              padding: 16, marginBottom: 24,
              border: '1px solid var(--brand-border, rgba(0,0,0,.08))',
              borderRadius: 8,
              background: 'var(--brand-surface-subtle, rgba(0,0,0,.02))',
            }}
          >
            <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr 1fr', gap: 12, marginBottom: 12 }}>
              <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                <span style={{ fontSize: 12, fontWeight: 600 }}>Email</span>
                <input
                  type="email"
                  required
                  placeholder="user@ops.example.org"
                  value={grantEmail}
                  onChange={e => setGrantEmail(e.target.value)}
                  style={{ padding: '8px 10px', borderRadius: 6, border: '1px solid var(--brand-border, rgba(0,0,0,.12))' }}
                />
              </label>
              <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                <span style={{ fontSize: 12, fontWeight: 600 }}>Tier</span>
                <select
                  value={grantTier}
                  onChange={e => setGrantTier(e.target.value as Tier)}
                  style={{ padding: '8px 10px', borderRadius: 6, border: '1px solid var(--brand-border, rgba(0,0,0,.12))' }}
                >
                  {TIER_GROUPS.map(g => (
                    <optgroup key={g.group} label={g.group}>
                      {g.options.map(o => (
                        <option key={o.value} value={o.value} title={o.hint}>
                          {o.label}
                        </option>
                      ))}
                    </optgroup>
                  ))}
                </select>
              </label>
              <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                <span style={{ fontSize: 12, fontWeight: 600 }}>Expires (optional)</span>
                <input
                  type="datetime-local"
                  value={grantExpiry}
                  onChange={e => setGrantExpiry(e.target.value)}
                  style={{ padding: '8px 10px', borderRadius: 6, border: '1px solid var(--brand-border, rgba(0,0,0,.12))' }}
                />
              </label>
            </div>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 4, marginBottom: 12 }}>
              <span style={{ fontSize: 12, fontWeight: 600 }}>Notes (optional, recorded in audit log)</span>
              <textarea
                rows={2}
                value={grantNotes}
                onChange={e => setGrantNotes(e.target.value)}
                placeholder="e.g. 'New VOC associate hire — pilot user'"
                style={{ padding: '8px 10px', borderRadius: 6, border: '1px solid var(--brand-border, rgba(0,0,0,.12))', fontFamily: 'var(--font, system-ui)' }}
              />
            </label>
            {grantError && (
              <div style={{ color: 'var(--brand-error, #DC2626)', fontSize: 13, marginBottom: 8 }}>
                {grantError}
              </div>
            )}
            <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
              <button type="button" className="btn btn--ghost" onClick={() => setShowGrantForm(false)}>
                Cancel
              </button>
              <button type="submit" className="btn btn--primary" disabled={grantSubmitting || !grantEmail}>
                {grantSubmitting ? 'Granting…' : 'Grant'}
              </button>
            </div>
          </form>
        )}

        {error && (
          <ErrorBanner
            message="Could not load Users & Roles"
            detail={error}
            onRetry={refresh}
          />
        )}

        {/* Active grants */}
        <section style={{ marginBottom: 32 }}>
          <h2 style={{ font: '600 16px/1.2 var(--font, system-ui)', margin: '0 0 12px 0' }}>
            Active grants ({activeRows.length})
          </h2>
          {loading ? (
            <SkeletonRows count={4} />
          ) : activeRows.length === 0 ? (
            <EmptyState
              icon="users"
              title="No active grants"
              hint="Everyone at @ops.example.net is org_viewer by default. Grant a role above to promote someone."
            />
          ) : (
            <UserTable rows={activeRows} onRevoke={onRevoke} revokingId={revokingId} />
          )}
        </section>

        {/* History */}
        {historyRows.length > 0 && (
          <section>
            <h2 style={{ font: '600 16px/1.2 var(--font, system-ui)', margin: '0 0 12px 0', color: 'var(--brand-text-disabled, rgba(0,0,0,.55))' }}>
              Revoked / inactive ({historyRows.length})
            </h2>
            <UserTable rows={historyRows} onRevoke={onRevoke} revokingId={revokingId} historical />
          </section>
        )}

        {/* TelephonyProvider agents — specs/203. Click-to-call resolves the caller's
            email against voc_complaints.TelephonyProvider_agent (this table) before the
            TelephonyProvider_AGENT_ID_MAP env override and the email-prefix fallback. */}
        <section style={{ marginTop: 32 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 12 }}>
            <div>
              <h2 style={{ font: '600 16px/1.2 var(--font, system-ui)', margin: 0 }}>
                TelephonyProvider agents ({(agentRows ?? []).filter(a => a.active).length})
              </h2>
              <p style={{ color: 'var(--brand-text-disabled, rgba(0,0,0,.55))', marginTop: 4, fontSize: 13 }}>
                VOC email → CloudAgent agentID used by click-to-call. The agentID is case-sensitive —
                copy it exactly as it appears in the CloudAgent admin.
              </p>
            </div>
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => { resetAgentForm(); setShowAgentForm(v => !v) }}
            >
              <Icon name="user-plus" size={14} style={{ marginRight: 6 }} />
              {showAgentForm ? 'Cancel' : 'Add agent'}
            </button>
          </div>

          {showAgentForm && (
            <form
              onSubmit={onAgentSubmit}
              style={{
                padding: 16, marginBottom: 16,
                border: '1px solid var(--brand-border, rgba(0,0,0,.08))',
                borderRadius: 8,
                background: 'var(--brand-surface-subtle, rgba(0,0,0,.02))',
              }}
            >
              <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr 1fr', gap: 12, marginBottom: 12 }}>
                <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                  <span style={{ fontSize: 12, fontWeight: 600 }}>Email</span>
                  <input
                    type="email"
                    required
                    placeholder="agent@ops.example.org"
                    value={agentEmail}
                    onChange={e => setAgentEmail(e.target.value)}
                    style={{ padding: '8px 10px', borderRadius: 6, border: '1px solid var(--brand-border, rgba(0,0,0,.12))' }}
                  />
                </label>
                <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                  <span style={{ fontSize: 12, fontWeight: 600 }}>AgentID</span>
                  <input
                    type="text"
                    required
                    placeholder="e.g. Agent-2903"
                    value={agentId}
                    onChange={e => setAgentId(e.target.value)}
                    style={{ padding: '8px 10px', borderRadius: 6, border: '1px solid var(--brand-border, rgba(0,0,0,.12))' }}
                  />
                </label>
                <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                  <span style={{ fontSize: 12, fontWeight: 600 }}>Name (optional)</span>
                  <input
                    type="text"
                    placeholder="e.g. support agent a"
                    value={agentName}
                    onChange={e => setAgentName(e.target.value)}
                    style={{ padding: '8px 10px', borderRadius: 6, border: '1px solid var(--brand-border, rgba(0,0,0,.12))' }}
                  />
                </label>
              </div>
              {agentFormError && (
                <div style={{ color: 'var(--brand-error, #DC2626)', fontSize: 13, marginBottom: 8 }}>
                  {agentFormError}
                </div>
              )}
              <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
                <button type="button" className="btn btn--ghost" onClick={() => { resetAgentForm(); setShowAgentForm(false) }}>
                  Cancel
                </button>
                <button type="submit" className="btn btn--primary" disabled={agentSubmitting || !agentEmail || !agentId}>
                  {agentSubmitting ? 'Saving…' : 'Save'}
                </button>
              </div>
            </form>
          )}

          {agentError && (
            <ErrorBanner
              message="Could not load TelephonyProvider agents"
              detail={agentError}
              onRetry={refreshAgents}
            />
          )}

          {agentRows === null ? (
            <SkeletonRows count={3} />
          ) : agentRows.length === 0 ? (
            <EmptyState
              icon="users"
              title="No TelephonyProvider agents"
              hint="Add the CloudAgent roster above. Until an email is mapped, click-to-call falls back to the email prefix."
            />
          ) : (
            <AgentTable rows={agentRows} onEdit={onAgentEdit} onToggle={onAgentToggle} togglingEmail={togglingEmail} />
          )}
        </section>
      </div>

      {/* F-015 2026-05-19 — inline revoke confirm dialog. Replaces native
          window.prompt(); same audit-log reason field, dressed in app chrome. */}
      {revokeTarget && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="revoke-dialog-title"
          onClick={e => { if (e.target === e.currentTarget) closeRevokeDialog() }}
          onKeyDown={e => { if (e.key === 'Escape') closeRevokeDialog() }}
          style={{
            position: 'fixed', inset: 0, zIndex: 100,
            background: 'rgba(11,13,16,.45)', backdropFilter: 'blur(2px)',
            display: 'grid', placeItems: 'center', padding: 24,
          }}
        >
          <div
            style={{
              width: 480, maxWidth: '100%',
              background: 'var(--brand-bg, #fff)', borderRadius: 12,
              padding: '22px 24px 20px',
              boxShadow: '0 18px 40px rgba(20,24,29,.18), 0 6px 12px rgba(20,24,29,.10)',
              border: '1px solid var(--brand-border)',
            }}
          >
            <h2 id="revoke-dialog-title" className="ty-h2" style={{ marginBottom: 4 }}>
              Revoke {revokeTarget.tier.replace('_', ' ')}?
            </h2>
            <p style={{ font: '400 13px/1.5 var(--font)', color: 'var(--brand-text-soft)', margin: '0 0 14px' }}>
              <code>{revokeTarget.email}</code> will lose <code>{revokeTarget.tier}</code> access. They retain the
              default <code>org_viewer</code> tier if their email domain is allowed.
            </p>
            <label style={{ display: 'block', font: '600 11px/1 var(--font)', color: 'var(--brand-text-soft)', letterSpacing: '.04em', textTransform: 'uppercase', marginBottom: 6 }}>
              Reason · recorded in audit log
            </label>
            <textarea
              value={revokeReason}
              onChange={e => setRevokeReason(e.target.value)}
              placeholder="e.g. role change · offboarding · access scope reduced"
              autoFocus
              rows={3}
              style={{
                width: '100%', boxSizing: 'border-box',
                padding: '10px 12px', borderRadius: 8,
                border: '1px solid var(--brand-border)', font: 'inherit',
                resize: 'vertical', minHeight: 64,
              }}
            />
            {revokeError && (
              <div style={{ marginTop: 10, padding: '8px 12px', borderRadius: 8, background: '#FDECEA', color: 'var(--sla-red)', font: '500 12px/1.4 var(--font)' }}>
                Revoke failed: {revokeError}
              </div>
            )}
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                onClick={closeRevokeDialog}
                disabled={revokingId !== null}
              >
                Cancel
              </button>
              <button
                type="button"
                className="btn btn--primary btn--sm"
                style={{ background: 'var(--sla-red)', borderColor: 'var(--sla-red)' }}
                onClick={submitRevoke}
                disabled={revokingId !== null}
              >
                {revokingId !== null ? 'Revoking…' : 'Revoke'}
              </button>
            </div>
          </div>
        </div>
      )}
    </AppShell>
  )
}

function UserTable({
  rows, onRevoke, revokingId, historical = false,
}: {
  rows: UserRoleRow[]
  onRevoke: (row: UserRoleRow) => void
  revokingId: number | null
  historical?: boolean
}) {
  return (
    <div style={{
      border: '1px solid var(--brand-border, rgba(0,0,0,.08))',
      borderRadius: 8,
      overflow: 'hidden',
      opacity: historical ? 0.65 : 1,
    }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
        <thead>
          <tr style={{ background: 'var(--brand-surface-subtle, rgba(0,0,0,.03))' }}>
            <th style={th}>Email</th>
            <th style={th}>Tier</th>
            <th style={th}>Granted at</th>
            <th style={th}>Granted by</th>
            <th style={th}>Expires</th>
            <th style={th}>Notes</th>
            <th style={{ ...th, width: 80 }}></th>
          </tr>
        </thead>
        <tbody>
          {rows.map(r => (
            <tr key={r.user_role_id} style={{ borderTop: '1px solid var(--brand-border, rgba(0,0,0,.06))' }}>
              <td style={td}><code>{r.email}</code></td>
              <td style={td}><TierBadge tier={r.tier} /></td>
              <td style={td}>{fmtDate(r.granted_at)}</td>
              <td style={td}>{r.granted_by}</td>
              <td style={td}>{fmtDate(r.expires_at)}</td>
              <td style={{ ...td, maxWidth: 240, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {r.notes || '—'}
              </td>
              <td style={{ ...td, textAlign: 'right' }}>
                {!historical && (
                  <button
                    type="button"
                    className="btn btn--ghost btn--sm"
                    onClick={() => onRevoke(r)}
                    disabled={revokingId === r.user_role_id}
                    title="Soft-delete this grant"
                  >
                    {revokingId === r.user_role_id ? '…' : 'Revoke'}
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

const th: React.CSSProperties = { padding: '10px 12px', textAlign: 'left', fontWeight: 600, fontSize: 12, color: 'var(--brand-text-disabled, rgba(0,0,0,.55))' }
const td: React.CSSProperties = { padding: '10px 12px', verticalAlign: 'top' }

function AgentTable({
  rows, onEdit, onToggle, togglingEmail,
}: {
  rows: TelephonyProviderAgentRow[]
  onEdit: (row: TelephonyProviderAgentRow) => void
  onToggle: (row: TelephonyProviderAgentRow) => void
  togglingEmail: string | null
}) {
  return (
    <div style={{
      border: '1px solid var(--brand-border, rgba(0,0,0,.08))',
      borderRadius: 8,
      overflow: 'hidden',
    }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
        <thead>
          <tr style={{ background: 'var(--brand-surface-subtle, rgba(0,0,0,.03))' }}>
            <th style={th}>Email</th>
            <th style={th}>AgentID</th>
            <th style={th}>Name</th>
            <th style={th}>Updated</th>
            <th style={th}>Active</th>
            <th style={{ ...th, width: 80 }}></th>
          </tr>
        </thead>
        <tbody>
          {rows.map(r => (
            <tr key={r.email} style={{ borderTop: '1px solid var(--brand-border, rgba(0,0,0,.06))', opacity: r.active ? 1 : 0.65 }}>
              <td style={td}><code>{r.email}</code></td>
              <td style={td}><code>{r.TelephonyProvider_agent_id}</code></td>
              <td style={td}>{r.display_name || '—'}</td>
              <td style={td}>{fmtDate(r.updated_at)}</td>
              <td style={td}>
                <button
                  type="button"
                  className="btn btn--ghost btn--sm"
                  onClick={() => onToggle(r)}
                  disabled={togglingEmail === r.email}
                  title={r.active ? 'Deactivate — dial resolution falls through to env/prefix' : 'Re-activate this mapping'}
                >
                  {togglingEmail === r.email ? '…' : r.active ? 'Active' : 'Inactive'}
                </button>
              </td>
              <td style={{ ...td, textAlign: 'right' }}>
                <button
                  type="button"
                  className="btn btn--ghost btn--sm"
                  onClick={() => onEdit(r)}
                  title="Edit agentID / name"
                >
                  Edit
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
