// design-gate: ignore — implements the vendored artboard
// specs/217-specialist-360-v2/design/V2-SHELL-RAIL-CHROME.html (Claude Design
// project "217 FieldSpecialist 360 v2 — A", NorthstarOps kit, 2026-08-31). The pack is
// a sibling of frontend/, never up-tree, so the gate cannot see it.
import { useContext, useEffect, useState } from 'react'
import { visibleGroups } from '../../lib/v2nav'
import { V2ShellCtx } from '../../lib/v2shell'
import { BackToVoc, RailCollapseButton } from './RailChrome'
import { Search, Calendar, Clipboard, Target, LayoutGrid, TrendingUp, GraduationCap, Users, Inbox, FileText, List, BookOpen, ShieldCheck, UserCog, type LucideIcon } from 'lucide-react'

// Collapsed rail icons follow V2-SHELL-RAIL-CHROME; labels remain the accessible names.
const NAV_ICONS: Record<string, LucideIcon> = {
  '#specialist': Search, '#visit': Calendar, '#log': Clipboard,
  '#scorecard': Target, '#hotspots': LayoutGrid, '#effectiveness': TrendingUp,
  '#effectiveness#induction': GraduationCap, '#waves': Users, '#pipeline': Inbox,
  '#report': FileText, '#fleet': Users, '#rows': List,
  '#definitions': BookOpen, '#governance': ShieldCheck, '#users': UserCog,
}

export function ShellRail({
  collapsed = false,
  onToggleCollapsed,
}: {
  collapsed?: boolean
  onToggleCollapsed?: () => void
} = {}): React.JSX.Element {
  const [active, setActive] = useState(location.hash.split('?')[0])

  useEffect(() => {
    const onHash = () => setActive(location.hash.split('?')[0])
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  // GOV-3: the rail is rank-aware. No tier (context failed / field absent)
  // hides the governance group — fail closed, never restore dead links.
  const shellCtx = useContext(V2ShellCtx)
  const groups = visibleGroups(shellCtx?.shell?.identity?.tier)
  const ops = groups.filter(group => !group.governance)
  const gov = groups.filter(group => group.governance)

  const renderGroup = (group: (typeof groups)[number], extra?: string) => (
    <section key={group.id} className={extra ? `v2-rail-group ${extra}` : 'v2-rail-group'}>
      <h2>{group.label}</h2>
      <ul>
        {group.items.map(item => {
          const NavIcon = NAV_ICONS[item.slug] ?? List
          const current = item.slug === active || (item.slug === '#specialist' && /^#specialist[:/]/.test(active))
          return (
          <li key={item.slug}>
            <a
              href={item.slug}
              className={current ? 'active' : undefined}
              title={collapsed ? item.label : undefined}
              aria-label={item.label}
              aria-current={current ? 'page' : undefined}
            >
              {collapsed && <NavIcon size={16} strokeWidth={1.5} aria-hidden="true" />}
              <span>{item.label}</span>
            </a>
          </li>
        )})}
      </ul>
    </section>
  )

  return (
    <nav className="v2-rail" aria-label="Primary">
      <div className="v2-rail-head">
        <img src={`${import.meta.env.BASE_URL}design/brand/logo-horizontal-color.png`} alt="Northstar Operations" />
        <span className="v2-rail-brandsep" aria-hidden="true" />
        <strong>FieldSpecialist 360</strong>
        {onToggleCollapsed ? (
          <RailCollapseButton collapsed={collapsed} onToggle={onToggleCollapsed} />
        ) : null}
      </div>
      <BackToVoc />
      {ops.map(group => renderGroup(group))}
      <hr className="v2-rail-sep" aria-hidden="true" />
      {gov.map(group => renderGroup(group, 'v2-rail-gov'))}
    </nav>
  )
}
