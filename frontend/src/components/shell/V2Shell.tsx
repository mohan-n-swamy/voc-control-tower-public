import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { Icon } from '../Icon'
import { loadAsOf, loadShellContext, resolveShellScope, V2ShellCtx, type AsOf, type ScopeValue, type ShellContext } from '../../lib/v2shell'
import { ShellRail } from './ShellRail'
import { useRailCollapsed } from './RailChrome'
import { ScopeSwitch } from './ScopeSwitch'
import { useSpecialistTheme } from '../../lib/specialistTheme'
import './app-ds-shell.css'
import './app-alias-overrides.css'
import './shell.css'

interface V2ShellProps {
  children: ReactNode
  showScope?: boolean
}

function fmtAsOf(asOf: AsOf | null): string {
  if (!asOf || asOf.unavailable || !asOf.as_of) return 'Data as of - (build run not wired)'
  return `Data as of ${new Intl.DateTimeFormat('en-IN', {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: 'Asia/Kolkata',
  }).format(new Date(asOf.as_of))}`
}

export function V2Shell({ children, showScope = true }: V2ShellProps): React.JSX.Element {
  const [shell, setShell] = useState<ShellContext | null>(null)
  const [asOf, setAsOf] = useState<AsOf | null>(null)
  const [scope, setScope] = useState<ScopeValue | null>('national')
  const [error, setError] = useState<string | null>(null)
  const [railCollapsed, toggleRail] = useRailCollapsed('v2')
  const [theme, toggleTheme] = useSpecialistTheme()

  useEffect(() => {
    let alive = true
    Promise.all([loadShellContext(), loadAsOf()])
      .then(([shellContext, asOfStamp]) => {
        if (!alive) return
        setShell(shellContext)
        setAsOf(asOfStamp)
        setScope(resolveShellScope(shellContext))
      })
      .catch(err => {
        if (alive) setError(String((err as Error)?.message ?? err))
      })
    return () => { alive = false }
  }, [])

  useEffect(() => {
    const onHash = () => setScope(resolveShellScope(shell))
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [shell])

  const value = useMemo(() => ({ shell, asOf, scope }), [shell, asOf, scope])
  const ident = shell?.identity

  return (
    <V2ShellCtx.Provider value={value}>
      <div className={railCollapsed ? 'v2-shell is-rail-collapsed' : 'v2-shell'} data-theme={theme}>
        <ShellRail collapsed={railCollapsed} onToggleCollapsed={toggleRail} />
        <div className="v2-main">
          <header className="v2-topbar">
            <label className="v2-search">
              <Icon name="search" size={16} />
              <input
                aria-label="Search FieldSpecialist"
                placeholder="Name, FieldSpecialist ID, emp ID, email handle, phone, hub"
                onKeyDown={event => {
                  if (event.key !== 'Enter') return
                  // Hand the typed query to the search screen — E1Search reads
                  // `?q=` off the hash. The old handler navigated and silently
                  // discarded the query (2026-09-01 audit: dead search).
                  const value = event.currentTarget.value.trim()
                  location.hash = value ? `#specialist?q=${encodeURIComponent(value)}` : '#specialist'
                }}
              />
            </label>
            {showScope && <ScopeSwitch />}
            <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm v2-theme-toggle"
              onClick={toggleTheme} aria-label="Dark theme" aria-pressed={theme === 'dark'}>
              {theme === 'dark' ? 'Light theme' : 'Dark theme'}
            </button>
            <div className="v2-asof" title="Newest FieldSpecialist WBR build run">{fmtAsOf(asOf)}</div>
            <span className="v2-topbar-sep" aria-hidden="true" />
            <div className="v2-identity">
              <strong>Signed in as {ident?.name ?? '-'}</strong>
              <span>{ident?.role_label ?? '-'}</span>
            </div>
          </header>
          {/* Identity and personal hub assignments never gate nationwide reads. */}
            <main className="v2-content">
              {error ? (
                <div className="v2-shell-degraded" role="status">
                  Shell context unavailable — identity, scope and data-as-of are not shown. {error}
                </div>
              ) : null}
              {children}
            </main>
          <nav className="v2-phonebar" aria-label="Phone">
            <a href="#visit">Visit plan</a>
            <a href="#log">Training log</a>
            <a href="#specialist">FieldSpecialist</a>
          </nav>
        </div>
      </div>
    </V2ShellCtx.Provider>
  )
}
