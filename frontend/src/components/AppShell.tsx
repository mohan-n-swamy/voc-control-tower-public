import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Icon } from './Icon'
import { useTier } from '../lib/tier'

interface AppShellProps {
  children: ReactNode
  active?: string
  breadcrumbs?: ReactNode[]
  dense?: boolean
}

// Production nav — only items with live backends + honest UX surface.
// Hidden until wired:
//   Intel (S11)  — needs case-anchored entry; standalone cluster index = M23 v1.1.
//   Metrics (S9) — Mohan 2026-05-18: "hide metrics till we are ready". Route at
//                  #s9 still resolves for devs; just no nav tile. Restore the
//                  entry below when WBR data + UX are sign-off ready.
//   Admin tabs (S10) live now (routing + unmatched + notifications).
//   Search (S8) is the global ⌘K — primary entry to VOC case search.
// Dev-only screens (S3/S4/S5/S6/S7 standalone, E3 without request_id, E4 fallbacks)
// stay accessible via the `import.meta.env.DEV` screen-jumper in App.tsx.
//
// Nav visibility is RANK-based (minRank), higher tiers inherit lower views
// (2026-07-05). RBAC v1.1 matrix:
//   org_viewer (0)  → Search + FieldSpecialist 360 + Hotspots + Netra
//   voc_agent (10)     → + Kanban + Case Routing
//   rbac_admin (20)    → + Users & Roles
// Tier RANK — mirrors backend TIER_ORDER (src/shared/auth_gate.py). Nav visibility
// is rank-based (minRank), NOT per-tier lists: a higher tier sees EVERYTHING a lower
// tier sees (Mohan 2026-07-05: "rbac_admin and agent should also see the viewer's
// views, not just kanban"). This is robust to tier strings the frontend enum doesn't
// know (e.g. backend 'stakeholder'=10): an unknown-but-authed tier maps to the viewer
// floor (0) so it still sees the base views, never an EMPTY nav.
const TIER_RANK: Record<string, number> = {
  org_viewer: 0,
  trainer: 5,
  voc_agent: 10,
  stakeholder: 10,
  hmo: 12,
  logistic_manager: 14,
  city_head: 16,
  training_team: 18,
  rbac_admin: 20,
}
function rankOf(tier: string | null | undefined): number {
  if (tier == null) return 0
  return TIER_RANK[tier] ?? 0 // unknown authed tier → viewer floor, never hide everything
}

const NAV_ITEMS: {
  id: string
  href: string
  icon: string
  label: string
  minRank: number // lowest tier RANK that sees this item (0=viewer,10=agent,20=admin)
}[] = [
  // Canonical hash slugs (RBAC v1.1, 2026-05-19). App.tsx parseHash accepts BOTH new
  // slugs and legacy #sN forms via frontend/src/lib/hash.ts, so bookmarks still resolve.
  { id: 'kanban',  href: '#pipeline', icon: 'layout-grid', label: 'Case Pipeline', minRank: 10 },
  { id: 'search',  href: '#search',   icon: 'search',      label: 'Search',        minRank: 0 },
  { id: 'specialist',  href: '#specialist',   icon: 'stethoscope', label: 'FieldSpecialist 360',    minRank: 0 },
  { id: 'conc',    href: '#hotspots', icon: 'activity', label: 'Hotspots', minRank: 0 },
  { id: 'gf',      href: '#golden-flow', icon: 'trending-up', label: 'Golden Flow', minRank: 0 },
  { id: 'root-cause-trends', href: '#root-cause-trends', icon: 'bar-chart-3', label: 'Root cause trends in DPMO', minRank: 0 },
  { id: 'quality-signal', href: '#quality-signal', icon: 'newspaper', label: 'NSO Quality Signal', minRank: 0 },
  // TrainingAcademy — training visibility module (spec 068, v1 "SEE"). minRank 0: read-only
  // analytics visible to every logged-in tier (org_viewer+). Routes to S1 Dashboard
  // (#TrainingAcademy); sub-routes (#TrainingAcademy/trainings, #TrainingAcademy/learner/{code}, …) parsed in
  // App.tsx parseHash → academySub state → AcademyApp. ui-flow.md inventory + prd F1.
  { id: 'TrainingAcademy', href: '#TrainingAcademy', icon: 'graduation-cap', label: 'TrainingAcademy', minRank: 0 },
  // Phone Book — org directory on the Darwinbox people spine (spec 210).
  // minRank 0: every signed-in employee can search + view; writes are
  // owner-or-admin enforced server-side. Routes to #phonebook (own profile
  // via /me) and #phonebook/{person_id}; family parsed in App.tsx parseHash.
  { id: 'phonebook', href: '#phonebook', icon: 'phone', label: 'Phone Book', minRank: 0 },
  { id: 'admin',   href: '#routing',  icon: 'settings-2',  label: 'Case Routing',  minRank: 10 },
  { id: 'users',   href: '#users',    icon: 'user-cog',    label: 'Users & Roles', minRank: 20 },
  // Netra — grooming-audit review app (separate app, same auth gate).
  // ABSOLUTE href (not a #hash) → full navigation out of this SPA. 2026-06-26.
  // Lands on review-v2 (QualityLead UI). Old worklist remains at /netra/review.
  { id: 'netra',   href: '/netra/review-v2/',   icon: 'scan-eye',    label: 'Netra',         minRank: 0 },
]

// Grouped navigation (2026-07-18, Mohan) — the flat 11-item bar is regrouped into
// 5 dropdowns. Each group lists NAV_ITEMS ids; a group is shown only if the user's
// rank clears the group's own `minRank` (default 0) AND at least one child (per-item
// minRank still governs each entry). Group order = display order.
// `minRank` on a group is a HARD floor: VOC Workbench is agent-only (10) even though
// its Search child is minRank 0 — the whole workbench is hidden from viewers (Mohan).
const NAV_GROUPS: { id: string; label: string; icon: string; items: string[]; minRank?: number }[] = [
  { id: 'quality',    label: 'Quality',       icon: 'trending-up',    items: ['gf', 'root-cause-trends', 'quality-signal'] },
  { id: 'capability', label: 'Capability',    icon: 'graduation-cap', items: ['TrainingAcademy', 'specialist', 'conc'] },
  { id: 'people',     label: 'People',        icon: 'user',           items: ['phonebook'] },
  { id: 'workbench',  label: 'Cases', icon: 'layout-grid',    items: ['search', 'admin'], minRank: 10 },
  { id: 'audit',      label: 'Audit',         icon: 'scan-eye',       items: ['netra'] },
  { id: 'admin-grp',  label: 'Users & Admin', icon: 'user-cog',       items: ['users'] },
]

// QW-1 2026-05-19 — every page needs a semantic <h1> for a11y + SEO. Many
// screens have only styled-div heroes; this lookup is the single source of
// truth so screens don't have to hand-roll an sr-only <h1>. Derived from the
// `active` slug AppShell already takes; breadcrumbs override for nested pages
// (case detail / draw detail) where the first crumb names the page.
function pageTitleFromActive(active: string): string {
  switch (active) {
    case 'kanban': return 'Case Pipeline'
    case 'search': return 'Search'
    case 'specialist': return 'FieldSpecialist 360'
    case 'conc':   return 'Hotspots'
    case 'gf':     return 'Golden Flow'
    case 'root-cause-trends': return 'Root cause trends in DPMO'
    case 'quality-signal': return 'NSO Quality Signal'
    case 'TrainingAcademy': return 'TrainingAcademy'
    case 'phonebook': return 'Phone Book'
    case 'hubs':   return 'Hub Rankings'
    case 'admin':  return 'Case Routing'
    case 'users':  return 'Users & Roles'
    case 'metrics':return 'Metrics'
    case 'intel':  return 'Intelligence'
    default:       return 'VoC Control Tower'
  }
}

// Derive initials from the email's local-part (alex.r → AR, AuditLead → KH).
// We can't depend on a display-name field — auth_gate's /auth/whoami only
// returns the verified email (Google ID token payload, post-allowlist check).
function emailToInitials(email: string): string {
  const local = (email.split('@')[0] || '').trim()
  if (!local) return '?'
  const parts = local.split(/[._-]+/).filter(Boolean)
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase()
  return local.slice(0, 2).toUpperCase()
}

export function AppShell({
  children,
  active = 'kanban',
  breadcrumbs,
  dense = false,
}: AppShellProps) {
  const base = import.meta.env.BASE_URL
  const ctx = useTier()
  // Single source of truth — TierProvider fetches /auth/whoami once at mount.
  // Pre-RBAC-v1.1 callers used to pass `tier` as a prop; that override path
  // silently masked rbac_admin as AGENT in the topbar (default 'voc_agent'
  // from S1Kanban/S2CasePage props won the ?? chain). Prop removed 2026-05-19.
  const tier = ctx.tier
  const email = ctx.email
  const isViewer = tier === 'org_viewer'
  const [menuOpen, setMenuOpen] = useState(false)
  const [signingOut, setSigningOut] = useState(false)
  const [openGroup, setOpenGroup] = useState<string | null>(null)
  const menuWrapRef = useRef<HTMLDivElement | null>(null)
  const navWrapRef = useRef<HTMLElement | null>(null)

  // Filter the nav by tier RANK: a tier sees every item at or below its rank, so a
  // higher tier inherits all lower-tier views (agent/admin see the viewer's Search +
  // FieldSpecialist 360, not just kanban). An unknown authed tier maps to the viewer floor, so
  // the nav is never empty for a logged-in user.
  const myRank = rankOf(tier)
  const itemById = (id: string) => NAV_ITEMS.find(i => i.id === id)

  // Resolve each group to its rank-visible child items (per-item minRank preserved).
  // A group with zero visible children is dropped entirely.
  const visibleGroups = NAV_GROUPS
    .filter(g => myRank >= (g.minRank ?? 0)) // group-level floor (VOC Workbench = agent-only)
    .map(g => ({
      ...g,
      children: g.items
        .map(itemById)
        .filter((i): i is (typeof NAV_ITEMS)[number] => !!i && myRank >= i.minRank),
    }))
    .filter(g => g.children.length > 0)

  // The group that owns the currently-active item — used to highlight its header.
  const activeGroupId = visibleGroups.find(g => g.children.some(c => c.id === active))?.id ?? null

  // Close account menu + nav dropdown on outside-click + Escape.
  useEffect(() => {
    if (!menuOpen && openGroup === null) return
    const onMouseDown = (e: MouseEvent) => {
      const t = e.target as Node
      if (menuWrapRef.current && !menuWrapRef.current.contains(t)) setMenuOpen(false)
      if (navWrapRef.current && !navWrapRef.current.contains(t)) setOpenGroup(null)
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { setMenuOpen(false); setOpenGroup(null) }
    }
    document.addEventListener('mousedown', onMouseDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onMouseDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [menuOpen, openGroup])

  const handleSignOut = async () => {
    if (signingOut) return
    setSigningOut(true)
    try {
      // redirect:'manual' so fetch doesn't auto-follow the 303 → /auth/login
      // (which would land us on an HTML page we'd then throw away). We drive
      // the nav ourselves below. credentials:'same-origin' so the session
      // cookie travels with the POST — auth_gate uses it to delete itself.
      await fetch('/auth/logout', {
        method: 'POST',
        credentials: 'same-origin',
        redirect: 'manual',
      })
    } catch (err) {
      console.error('[AppShell] /auth/logout POST failed:', err)
      // Fall through — at worst the cookie is still set; the next auth_check
      // will redirect to login anyway. Don't strand the user inside the menu.
    }
    window.location.assign('/auth/login')
  }

  const initials = email ? emailToInitials(email) : '?'

  return (
    <div className="app" style={{ minHeight: '100%', display: 'flex', flexDirection: 'column' }}>
      <header className="topbar">
        <div className="topbar__brand">
          <img src={`${base}assets/emblem-brand.png`} alt="NorthstarOps logo" style={{ width: 28, height: 28, display: 'block' }} />
          <div>
            <div className="topbar__title">VoC Control Tower<em>v2</em></div>
            {breadcrumbs && (
              <nav aria-label="Breadcrumb" className="ty-caption" style={{ marginTop: 1 }}>
                {breadcrumbs.map((b, i) => (
                  <span key={i}>
                    {i > 0 && <span style={{ color: 'var(--brand-text-disabled)', margin: '0 6px' }} aria-hidden="true">/</span>}
                    {b}
                  </span>
                ))}
              </nav>
            )}
          </div>
        </div>

        <nav className="topbar__nav" aria-label="Primary" ref={navWrapRef}>
          {visibleGroups.map(group => {
            const isOpen = openGroup === group.id
            const isActiveGroup = activeGroupId === group.id
            return (
              <div key={group.id} style={{ position: 'relative' }}>
                <button
                  type="button"
                  className={isActiveGroup ? 'is-active' : ''}
                  aria-haspopup="menu"
                  aria-expanded={isOpen}
                  onClick={() => setOpenGroup(isOpen ? null : group.id)}
                  style={{
                    display: 'inline-flex', alignItems: 'center', gap: 6,
                    background: 'none', border: 'none', cursor: 'pointer',
                    font: 'inherit', color: 'inherit', padding: '6px 10px',
                  }}
                >
                  <Icon name={group.icon} size={15} />{group.label}
                  <span style={{ display: 'inline-flex', transition: 'transform 0.15s', transform: isOpen ? 'rotate(180deg)' : 'none' }}>
                    <Icon name="chevron-down" size={13} />
                  </span>
                </button>
                {isOpen && (
                  <div
                    role="menu"
                    aria-label={group.label}
                    style={{
                      position: 'absolute', top: '100%', left: 0, marginTop: 4,
                      minWidth: 200, zIndex: 50,
                      background: 'var(--brand-surface, #fff)',
                      color: 'var(--brand-text, #0b0d10)',
                      border: '1px solid var(--brand-border, #e5e7eb)',
                      borderRadius: 8,
                      boxShadow: '0 8px 24px rgba(0,0,0,0.12)',
                      padding: 4,
                    }}
                  >
                    {group.children.map(item => (
                      <a
                        key={item.id}
                        role="menuitem"
                        href={item.href}
                        className={active === item.id ? 'is-active' : ''}
                        aria-current={active === item.id ? 'page' : undefined}
                        onClick={() => setOpenGroup(null)}
                        style={{
                          display: 'flex', alignItems: 'center', gap: 8,
                          padding: '8px 10px', borderRadius: 6,
                          textDecoration: 'none', color: 'inherit',
                          fontWeight: active === item.id ? 600 : 400,
                        }}
                      >
                        <Icon name={item.icon} size={15} />{item.label}
                      </a>
                    ))}
                  </div>
                )}
              </div>
            )
          })}
        </nav>

        <div className="topbar__search">
          <Icon name="search" size={15} />
          {/* Topbar search jumps to the dedicated S8 modal — keeps the
              header light and routes through the same backend search
              endpoints (case / request_id / mobile_last4 / name). */}
          <input
            placeholder="Search · VOC-id · request_id · customer name · mobile last-4"
            aria-label="Open search"
            onClick={() => { location.hash = 'search' }}
            onKeyDown={e => { if (e.key === 'Enter') location.hash = 'search' }}
            readOnly
            style={{ cursor: 'pointer' }}
          />
          <kbd>⌘K</kbd>
        </div>

        <div className="topbar__me">
          <span
            className={`topbar__tier${isViewer ? ' is-viewer' : ''}`}
            role="status"
            aria-label={`Role: ${
              tier === 'rbac_admin' ? 'Admin'
                : tier === 'org_viewer' ? 'Viewer'
                : 'Agent'
            }`}
          >
            {tier === 'rbac_admin' ? 'Admin' : tier === 'org_viewer' ? 'Viewer' : 'Agent'}
          </span>
          {/* Notification bell deep-links to S10 Admin's Notifications tab
              (M20 stakeholder routing notification log). The `:notifications`
              suffix is parsed by parseHash() in App.tsx and passed down to
              S10Admin via the initialTab prop. Hidden for org_viewer
              (the routing log is not in scope for general viewers). */}
          {!isViewer && (
            <a
              href="#routing:notifications"
              className="btn btn--ghost btn--sm"
              style={{ width: 32, padding: 0, justifyContent: 'center', display: 'inline-flex', alignItems: 'center' }}
              aria-label="Open notification log"
              title="Notifications · routing dispatch log"
            >
              <Icon name="bell" size={15} />
            </a>
          )}

          {/* Avatar → click-menu with real email (from /auth/whoami) + Sign out.
              Replaces the static MN role="img" that pilot users couldn't act on. */}
          <div ref={menuWrapRef} style={{ position: 'relative' }}>
            <button
              type="button"
              className="avatar avatar--ink"
              aria-label={email ? `Account menu — signed in as ${email}` : 'Account menu'}
              aria-haspopup="menu"
              aria-expanded={menuOpen}
              onClick={() => setMenuOpen(v => !v)}
              style={{ cursor: 'pointer', border: 'none', font: 'inherit', padding: 0 }}
            >
              {initials}
            </button>
            {menuOpen && (
              <div
                role="menu"
                aria-label="Account"
                style={{
                  position: 'absolute',
                  top: 'calc(100% + 6px)',
                  right: 0,
                  minWidth: 240,
                  padding: '4px 0',
                  background: 'var(--brand-surface, #fff)',
                  color: 'var(--brand-text, #0b0d10)',
                  border: '1px solid var(--brand-border, rgba(0,0,0,.08))',
                  borderRadius: 8,
                  boxShadow: '0 8px 32px rgba(0,0,0,.18)',
                  zIndex: 50,
                }}
              >
                <div style={{ padding: '10px 14px', borderBottom: '1px solid var(--brand-border, rgba(0,0,0,.08))' }}>
                  <div className="ty-caption" style={{ color: 'var(--brand-text-disabled, rgba(0,0,0,.55))' }}>Signed in as</div>
                  <div className="ty-body-sm" style={{ wordBreak: 'break-all', marginTop: 2 }}>{email ?? '…'}</div>
                </div>
                <button
                  type="button"
                  role="menuitem"
                  onClick={handleSignOut}
                  disabled={signingOut}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: 10,
                    width: '100%',
                    padding: '10px 14px',
                    background: 'none',
                    border: 'none',
                    color: 'var(--brand-text, #0b0d10)',
                    cursor: signingOut ? 'wait' : 'pointer',
                    font: 'inherit',
                    textAlign: 'left',
                    opacity: signingOut ? 0.6 : 1,
                  }}
                  onMouseEnter={e => { (e.currentTarget as HTMLButtonElement).style.background = 'var(--brand-bg-subtle, rgba(0,0,0,.04))' }}
                  onMouseLeave={e => { (e.currentTarget as HTMLButtonElement).style.background = 'none' }}
                >
                  <Icon name="log-out" size={15} />
                  {signingOut ? 'Signing out…' : 'Sign out'}
                </button>
              </div>
            )}
          </div>
        </div>
      </header>

      {/* RBAC v1.1 — read-only banner for general viewers (org_viewer).
          Keeps the visual signal persistent so the user knows why
          mutation controls are missing. Hidden for voc_agent + rbac_admin. */}
      {isViewer && (
        <div
          role="status"
          aria-live="polite"
          style={{
            padding: '8px 24px',
            background: 'var(--brand-warning-bg, #FEF3C7)',
            color: 'var(--brand-warning-text, #78350F)',
            borderBottom: '1px solid var(--brand-warning-border, #FCD34D)',
            font: '500 13px/1.4 var(--font, system-ui)',
            display: 'flex',
            alignItems: 'center',
            gap: 8,
          }}
        >
          <Icon name="eye" size={14} />
          Read-only view. You have general NorthstarOps access — case mutations and PII reveal are limited to VOC associates.
        </div>
      )}

      {/* Single page-title <h1> per route. Visually hidden — the visible
          hero is whatever the screen renders. QW-1 2026-05-19. */}
      <h1 className="sr-only">{pageTitleFromActive(active)}</h1>
      <main style={{ flex: 1, padding: dense ? 0 : 24 }}>{children}</main>
    </div>
  )
}
