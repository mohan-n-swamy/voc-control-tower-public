// AcademyShell.tsx — the locked design's app shell, rebuilt in React.
//
// This is a STRUCTURAL PORT, not an interpretation. Every element, class name
// and aria attribute below comes from the mock's own markup:
//   specs/075-TrainingAcademy-lms-v3/design/design.body.html   (the <div class="app"> aside)
//   specs/075-TrainingAcademy-lms-v3/design/design.js          (railtog / setTheme / showView)
//
// The previous five attempts wrapped the design's views inside the app's own
// chrome (page wrapper, breadcrumb, pagehead, mobile nav, filter panel). None of
// that exists in the mock, so the container itself made pixel-exactness
// unreachable no matter how the inner markup was fixed. That chrome is gone.
// The design's shell is: .app > aside.rail + main > section#<view>.
//
// Contract details that are easy to get wrong, all taken from design.js:
//   - localStorage keys are 'lms-theme' and 'lms-rail' (NOT app-prefixed).
//   - Collapsed rail = class 'rc' on .app (design.css keys ~30 rules off it).
//   - The active nav button carries aria-current="page".
//   - Theme buttons carry aria-pressed and a data-short letter that the
//     collapsed rail renders via `content: attr(data-short)`.
//   - There are SEVEN sections (dash, dept, learner, course, report, team,
//     config). 'team' has no nav button — it is reached from the .mine block.
import { useCallback, useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { useTier } from '../../lib/tier'
import { Icon } from '../../components/Icon'
import { RailCollapseButton } from '../../components/shell/RailChrome'
import { VOC_HOME_HASH, VOC_HOME_LABEL } from '../../lib/vocHome'
import './academy-design.css'

export type AcademyView =
  | 'dash'
  | 'dept'
  | 'learner'
  | 'course'
  | 'report'
  | 'team'
  | 'people'
  | 'config'

const THEME_KEY = 'lms-theme'
const RAIL_KEY = 'lms-rail'
const NARROW_RAIL_QUERY = '(max-width: 900px)'

export type Theme = 'light' | 'dark'

function readTheme(): Theme {
  try {
    return localStorage.getItem(THEME_KEY) === 'dark' ? 'dark' : 'light'
  } catch {
    return 'light'
  }
}

function readRailCollapsed(): boolean {
  try {
    return localStorage.getItem(RAIL_KEY) === '1'
  } catch {
    return false
  }
}

/**
 * Applies the theme the way the mock does — a data-theme attribute on <html>,
 * which is what every `html[data-theme="dark"]` rule in the vendored CSS keys
 * off — but ONLY while a TrainingAcademy screen is mounted.
 *
 * The scoping is load-bearing. academy-design.css contains 73
 * `html[data-theme="dark"]` rules and is bundled globally (AcademyApp is a
 * static import in App.tsx), while the rest of VoC Control Tower has NO dark
 * theme at all — zero data-theme rules in tokens.css or index.css. So leaving
 * data-theme="dark" on <html> after navigating away repainted VoC's own
 * screens with TrainingAcademy's dark palette: the triage queue's KPI cards went
 * dark-on-dark and the newsletter archive lost its headings (reported
 * 2026-07-29, caused by the first version of this function).
 *
 * The preference itself still persists in localStorage, so returning to
 * TrainingAcademy restores the user's choice — only the DOM attribute is scoped.
 */
function applyTheme(theme: Theme): void {
  document.documentElement.dataset.theme = theme
  try {
    localStorage.setItem(THEME_KEY, theme)
  } catch {
    // A browser with storage disabled still gets a working toggle for the
    // session; only persistence is lost. Never let this throw into render.
  }
}

/**
 * Removes the TrainingAcademy theme attribute so the rest of the app renders in its
 * own (light-only) palette. Called on unmount — see applyTheme's note.
 */
function clearTheme(): void {
  delete document.documentElement.dataset.theme
}

// Nav inventory, in the mock's order. The SVG for each is copied from
// design.body.html verbatim — these are the design's icons, not substitutes.
const NAV: ReadonlyArray<{ view: AcademyView; label: string; icon: ReactNode }> = [
  {
    view: 'dash',
    label: 'Dashboard',
    icon: (
      <>
        <rect x="1.8" y="1.8" width="5" height="5" rx="1.2" />
        <rect x="9.2" y="1.8" width="5" height="5" rx="1.2" />
        <rect x="1.8" y="9.2" width="5" height="5" rx="1.2" />
        <rect x="9.2" y="9.2" width="5" height="5" rx="1.2" />
      </>
    ),
  },
  {
    view: 'dept',
    label: 'Departments',
    icon: (
      <>
        <path d="M1.6 14.4h12.8" />
        <path d="M2.6 14.4V2.4h6.2v12" />
        <path d="M8.8 14.4V6.2h4.6v8.2" />
        <path d="M4.4 4.8h2.6M4.4 7.4h2.6M4.4 10h2.6M10.6 8.6h1.2M10.6 11.2h1.2" />
      </>
    ),
  },
  {
    view: 'report',
    label: 'Compliance report',
    icon: (
      <>
        <path d="M4.2 1.9h5l3 3v9.2H4.2z" />
        <path d="M9 1.9v3.2h3.2" />
        <path d="M6.3 8.4h4M6.3 11h2.6" />
      </>
    ),
  },
  {
    view: 'course',
    label: 'Course detail',
    icon: (
      <>
        <path d="M2.4 3.2h4.2c.9 0 1.4.5 1.4 1.3v8.3c0-.8-.5-1.3-1.4-1.3H2.4z" />
        <path d="M13.6 3.2H9.4c-.9 0-1.4.5-1.4 1.3v8.3c0-.8.5-1.3 1.4-1.3h4.2z" />
      </>
    ),
  },
  {
    view: 'learner',
    label: 'Learner profile',
    icon: (
      <>
        <circle cx="8" cy="5" r="2.8" />
        <path d="M2.6 13.6c0-2.7 2.4-4.4 5.4-4.4s5.4 1.7 5.4 4.4" />
      </>
    ),
  },
]

const CONFIG_ICON = (
  <>
    <circle cx="8" cy="8" r="2.3" />
    <path d="M8 1.6v1.8M8 12.6v1.8M14.4 8h-1.8M3.4 8H1.6M12.5 3.5l-1.3 1.3M4.8 11.2l-1.3 1.3M12.5 12.5l-1.3-1.3M4.8 4.8L3.5 3.5" />
  </>
)

function NavIcon({ children }: { children: ReactNode }) {
  return (
    <svg
      className="ni"
      viewBox="0 0 16 16"
      width="15"
      height="15"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      aria-hidden="true"
    >
      {children}
    </svg>
  )
}

// The certification ladder legend, straight from the mock's .legend block.
// Colours are the brand ladder (GOLDEN-RULES.md §Brand) and are theme-invariant
// on purpose: a status colour that changed between themes would break the
// shared vocabulary these screens rely on.
const LADDER: ReadonlyArray<{ label: string; color: string }> = [
  { label: 'Expert Certified', color: '#17A578' },
  { label: 'Completed', color: '#F7941D' },
  { label: 'Incomplete', color: '#F57C00' },
  { label: 'Not Started', color: '#98A0A6' },
]

export interface AcademyShellProps {
  view: AcademyView
  onNavigate: (view: AcademyView) => void
  /** Rendered inside <main>. Each screen supplies its own <section id="…">. */
  children: ReactNode
  /** From GET /v1/TrainingAcademy/sync-status. Null while loading or unavailable. */
  lastSynced?: string | null
  /** Display name + code for the .mine block, from GET /v1/TrainingAcademy/me. */
  me?: { name: string; code: string; initials: string } | null
  onOpenTour?: () => void
}

export function AcademyShell({
  view,
  onNavigate,
  children,
  lastSynced,
  me,
  onOpenTour,
}: AcademyShellProps) {
  const [desktopCollapsed, setDesktopCollapsed] = useState<boolean>(readRailCollapsed)
  const [narrow, setNarrow] = useState(() => typeof window !== 'undefined' && window.matchMedia(NARROW_RAIL_QUERY).matches)
  const [mobileCollapsed, setMobileCollapsed] = useState(true)
  const collapsed = narrow ? mobileCollapsed : desktopCollapsed
  const [theme, setTheme] = useState<Theme>(readTheme)
  const railRef = useRef<HTMLElement | null>(null)
  // Admin rail block is rbac_admin-only (academyNav.ts contract: predicate is
  // isAdmin, NOT canMutate). Server already 403s these routes; this closes
  // the cosmetic leak where every learner saw the admin buttons (2026-08-02
  // incident). Note isAdmin is false while /auth/whoami is loading — the
  // block pops in for admins after resolve, which is the safe direction.
  const { isAdmin } = useTier()

  useEffect(() => {
    const media = window.matchMedia(NARROW_RAIL_QUERY)
    const resizeRail = (event: MediaQueryListEvent) => {
      setNarrow(event.matches)
      setMobileCollapsed(true)
    }
    media.addEventListener('change', resizeRail)
    return () => media.removeEventListener('change', resizeRail)
  }, [])

  // Keep <html data-theme> authoritative. index.html sets it pre-paint; this
  // effect owns every change after mount so the DOM and React state cannot
  // disagree (a mismatch would show as a half-themed page).
  useEffect(() => {
    applyTheme(theme)
    // Strip it on unmount: the attribute is TrainingAcademy's, and the 73 dark rules in
    // the globally-bundled academy-design.css would otherwise repaint every
    // other VoC screen the moment the user navigates away.
    return clearTheme
  }, [theme])

  const toggleRail = useCallback(() => {
    if (narrow) {
      setMobileCollapsed(prev => !prev)
      return
    }
    setDesktopCollapsed((prev) => {
      const next = !prev
      try {
        localStorage.setItem(RAIL_KEY, next ? '1' : '0')
      } catch {
        // Session-only collapse is an acceptable degradation.
      }
      return next
    })
  }, [narrow])

  return (
    <div className={collapsed ? 'app rc' : 'app'} data-TrainingAcademy-shell>
      <aside className="rail" ref={railRef}>
        {/* Standard rail chrome, shared with the FieldSpecialist 360 v2 rail. Was a
            hand-drawn '◀' glyph; the design system mandates Lucide only, and
            two hand-rolled toggles is how the two rails drifted apart.
            Keeps the .railtog class so TrainingAcademy's own CSS still applies. */}
        <RailCollapseButton collapsed={collapsed} onToggle={toggleRail} className="railtog" />

        <div className="brand">
          <img
            className="lgc"
            src={`${import.meta.env.BASE_URL}assets/TrainingAcademy-brand/logo-horizontal-color.png`}
            alt="Northstar Operations"
          />
          <img
            className="lgw"
            src={`${import.meta.env.BASE_URL}assets/TrainingAcademy-brand/logo-horizontal-white.png`}
            alt="Northstar Operations"
          />
          <img
            className="emb"
            src={`${import.meta.env.BASE_URL}assets/TrainingAcademy-brand/emblem.png`}
            alt="Northstar Operations"
          />
          <span>Learning</span>
        </div>

        {/* The exit pointed at #pipeline — the agent-only case pipeline, which a
            viewer may not be allowed to open — while the tower's front door is
            Golden Flow. Both rails now use one constant (lib/vocHome.ts), so the
            landing and every "back" link cannot drift apart again. Keeps the
            .backvoc class so TrainingAcademy's own CSS still applies. */}
        <a className="backvoc" href={VOC_HOME_HASH} title={`Back to ${VOC_HOME_LABEL}`}>
          <span className="bva" aria-hidden="true">
            <Icon name="arrow-left" size={14} />
          </span>
          <span className="bvt">
            <b>Back to VoC</b>Control Tower
          </span>
        </a>

        <nav className="nav" aria-label="TrainingAcademy sections">
          {NAV.map((item) => (
            <button
              key={item.view}
              type="button"
              data-view={item.view}
              title={item.label}
              aria-label={item.label}
              aria-current={view === item.view ? 'page' : undefined}
              onClick={() => onNavigate(item.view)}
            >
              <NavIcon>{item.icon}</NavIcon>
              <b>{item.label}</b>
            </button>
          ))}
        </nav>

        {isAdmin && (
        <div className="navadm">
          <button
            type="button"
            data-view="people"
            title="People Movements, admin only"
            aria-current={view === 'people' ? 'page' : undefined}
            onClick={() => onNavigate('people')}
          >
            <NavIcon>
              <>
                <circle cx="5.5" cy="5" r="2.4" />
                <path d="M1.8 13.4c0-2.3 1.7-3.8 3.7-3.8s3.7 1.5 3.7 3.8" />
                <circle cx="11.4" cy="5.6" r="1.9" />
                <path d="M9.8 12.6c.3-1.9 1.6-3 3-3 1.2 0 2.3.8 2.8 2.2" />
              </>
            </NavIcon>
            <b>People Movements</b>
            <span className="admtag">Admin</span>
          </button>
          <button
            type="button"
            data-view="config"
            title="Course config, admin only"
            aria-current={view === 'config' ? 'page' : undefined}
            onClick={() => onNavigate('config')}
          >
            <NavIcon>{CONFIG_ICON}</NavIcon>
            <b>Course config</b>
            <span className="admtag">Admin</span>
          </button>
        </div>
        )}

        {/*
          .mine — the design's personal shortcuts. Rendered only when GET /me
          resolves: showing "My learning" for an unidentified user would be a
          dead link, and the mock's own copy carries the person's name and code.
        */}
        {me && (
          <div className="mine">
            <h4>TrainingAcademy</h4>
            <a
              href={`#TrainingAcademy/learner/${encodeURIComponent(me.code)}`}
              data-me="learner"
              aria-label={`My learning: ${me.name}`}
            >
              <span className="mav">{me.initials}</span>
              <span className="mtx">
                <b>My learning</b>
                {me.name}, {me.code}. Full profile
              </span>
            </a>
            <a
              href="#TrainingAcademy/team"
              data-me="team"
              onClick={(e) => {
                e.preventDefault()
                onNavigate('team')
              }}
            >
              <span className="mav tm">TM</span>
              <span className="mtx">
                <b>My team</b>
                Team roster and module completion. Full view
              </span>
            </a>
          </div>
        )}

        <div className="legend">
          <h4>Certification ladder</h4>
          {LADDER.map((band) => (
            <div key={band.label}>
              <i className="sw" style={{ background: band.color }} />
              {band.label}
            </div>
          ))}
        </div>

        {onOpenTour && (
          <button
            className="tourbtn"
            type="button"
            aria-label="Take the tour"
            onClick={onOpenTour}
            data-tip="Replay the guided tour of TrainingAcademy"
            data-tipdir="right"
          >
            <span className="tqm">?</span>
            <span className="ttx">Take the tour</span>
          </button>
        )}

        <div className="themetog">
          <button
            type="button"
            data-theme-set="light"
            data-short="L"
            aria-label="Light"
            aria-pressed={theme === 'light'}
            onClick={() => setTheme('light')}
          >
            Light
          </button>
          <button
            type="button"
            data-theme-set="dark"
            data-short="D"
            aria-label="Dark"
            aria-pressed={theme === 'dark'}
            onClick={() => setTheme('dark')}
          >
            Dark
          </button>
        </div>

        {/*
          Only rendered once a real timestamp arrives. The mock hardcodes one;
          inventing a "last synced" the backend did not report would be a
          fabricated freshness claim on a compliance surface.
        */}
        {lastSynced && (
          <div className="synced">
            Last synced
            <br />
            {lastSynced}
          </div>
        )}

        <div className="builtby">
          Designed, engineered and built with <span className="hrt">{'♥'}</span>{' '}
          by the (Non Tech) Training team at Northstar Operations, July 2026
        </div>
      </aside>

      <main>{children}</main>
    </div>
  )
}
