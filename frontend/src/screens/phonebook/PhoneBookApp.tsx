// PhoneBookApp.tsx - routing hub for the Phone Book (#phonebook family).
//
// Sub-hash contract (App.tsx passes everything after '#phonebook', the same
// side-channel shape AcademyApp uses):
//   ''              → me-redirect: resolve GET /v1/people/me, then REPLACE the
//                     hash with #phonebook/{person_id} (no history entry, so
//                     Back never lands on the bare redirector).
//   '/{person_id}'  → that person's profile.
//   '/badges'       → achievement admin (break-glass).
//   '/badges/request' → request a badge.
//   anything else   → explicit invalid-link state, never a silent fallback.
//
// Theme: the existing app mechanism, html[data-theme] applied while a
// Phone Book screen is mounted and cleared on unmount (AcademyShell
// precedent: academy-design.css ships global html[data-theme="dark"] rules
// and the rest of the tower is light-only, so the attribute must not
// outlive this surface). Persisted under 'pb-theme' (the S1 mock's own
// localStorage key); index.html's pre-paint bootstrap covers first paint.
import { Component, useEffect, useState } from 'react'
import type { ReactNode } from 'react'

import { getMe, getPerson, resolveHandle } from '../../api/phonebook'
import type { PersonComposite } from '../../api/phonebook'
import { slugFor } from '../../lib/hash'
import { BadgeAdmin } from './BadgeAdmin'
import { BadgeRequest } from './BadgeRequest'
import { PersonProfile } from './PersonProfile'
import { PersonSearch } from './PersonSearch'
import { ToastHost } from './Toast'
import { PbStateCard } from './phonebookKit'
import { brandAsset, initialsOf, isApiNotFound, parsePhoneBookRoute, profileHref } from './phonebookHelpers'
import './phonebook.css'

const THEME_KEY = 'pb-theme'

// The Control Tower home screen. App.tsx's own handleBack uses slugFor('s1')
// (App.tsx:258), so the tower's home hash is whatever that emits: lib/hash.ts
// maps 's1' to the canonical slug 'pipeline', so this resolves to '#pipeline'.
// Derived rather than hard-coded so a future slug rename cannot leave a dead
// exit control behind. Leaving the #phonebook family entirely is the point:
// this is an exit, not an in-surface link.
const BACK_TO_VOC_HREF = `#${slugFor('s1')}`

type Theme = 'light' | 'dark'

function readTheme(): Theme {
  try {
    return localStorage.getItem(THEME_KEY) === 'dark' ? 'dark' : 'light'
  } catch {
    return 'light'
  }
}

type MeState =
  | { status: 'loading' }
  | { status: 'ready'; person: PersonComposite }
  | { status: 'not_found' }
  | { status: 'error'; message: string }

// App.tsx wraps this surface in Suspense but NOT an error boundary, so any
// render-time throw in a Phone Book screen would unmount the whole VOC control
// tower and white-screen unrelated work. AcademyApp carries the same guard
// (AcademyRouteErrorBoundary) and has a layout-entry contract test; phonebook
// shipped without one. Added after the adversarial pass 2026-08-06 showed a
// self-managing org row could throw RangeError on first render.
class PhoneBookErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    if (!this.state.failed) return this.props.children
    return (
      <section id="dash" role="alert">
        <div className="card">
          <h1>Phone Book could not load</h1>
          <p>Something went wrong rendering this page. Refresh to try again.</p>
          <button type="button" className="btn prim" onClick={() => window.location.reload()}>
            Refresh page
          </button>
        </div>
      </section>
    )
  }
}

/** specs/213b: the canonical profile URL carries an email local-part
 *  (#phonebook/alex.r), so resolve it to a person_id before the composite
 *  loads. Numeric URLs skip this entirely and go straight to PersonProfile.
 *
 *  A stale resolve must never paint the wrong person, so the same generation
 *  discipline the reporting line uses applies here: capture the handle this
 *  effect was started for and drop the result if it changed. */
function HandleProfile({ handle }: { handle: string }): JSX.Element {
  const [state, setState] = useState<
    { status: 'loading' } | { status: 'ready'; personId: number } | { status: 'not_found' } | { status: 'error'; message: string }
  >({ status: 'loading' })

  useEffect(() => {
    let stale = false
    setState({ status: 'loading' })
    resolveHandle(handle)
      .then((r) => {
        if (!stale) setState({ status: 'ready', personId: r.person_id })
      })
      .catch((e) => {
        if (stale) return
        const message = e instanceof Error ? e.message : String(e)
        setState(isApiNotFound(message) ? { status: 'not_found' } : { status: 'error', message })
      })
    return () => {
      stale = true
    }
  }, [handle])

  if (state.status === 'ready') return <PersonProfile personId={state.personId} />
  if (state.status === 'not_found') {
    return (
      <PbStateCard
        title="No one with that link"
        body={`No active colleague matches "${handle}". They may have left, or the link may be mistyped. Search for them above.`}
      />
    )
  }
  if (state.status === 'error') {
    return <PbStateCard title="Could not open that profile" body={state.message} />
  }
  return <PbStateCard title="Opening the profile" body="One moment." />
}

function PhoneBookAppInner({ sub }: { sub: string }): JSX.Element {
  const route = parsePhoneBookRoute(sub)
  const [theme, setTheme] = useState<Theme>(readTheme)
  const [me, setMe] = useState<MeState>({ status: 'loading' })
  const [meRetryToken, setMeRetryToken] = useState(0)

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    try {
      localStorage.setItem(THEME_KEY, theme)
    } catch {
      // Storage disabled: the toggle still works for this session.
    }
    return () => {
      delete document.documentElement.dataset.theme
    }
  }, [theme])

  // /me serves BOTH the topbar identity and the #phonebook → #phonebook/{id}
  // redirect; one composite fetch covers the name, photo and person_id.
  useEffect(() => {
    let stale = false
    setMe({ status: 'loading' })
    getMe()
      .then((r) => getPerson(r.person_id))
      .then((person) => {
        if (!stale) setMe({ status: 'ready', person })
      })
      .catch((e) => {
        if (stale) return
        const message = e instanceof Error ? e.message : String(e)
        setMe(isApiNotFound(message) ? { status: 'not_found' } : { status: 'error', message })
      })
    return () => {
      stale = true
    }
  }, [meRetryToken])

  useEffect(() => {
    if (route.kind === 'me' && me.status === 'ready') {
      window.location.replace(profileHref(me.person))
    }
  }, [route.kind, me])

  let body: JSX.Element
  if (route.kind === 'person') {
    body = <PersonProfile personId={route.personId} />
  } else if (route.kind === 'handle') {
    body = <HandleProfile handle={route.handle} />
  } else if (route.kind === 'badges') {
    body = <BadgeAdmin />
  } else if (route.kind === 'badges-request') {
    body = <BadgeRequest />
  } else if (route.kind === 'invalid') {
    body = (
      <PbStateCard
        title="Not a valid Phone Book link"
        body="This link does not point to a person. Search for a colleague above, or open your own profile from the Phone Book nav item."
      />
    )
  } else if (me.status === 'not_found') {
    body = (
      <PbStateCard
        title="Profile not found"
        body="Your NorthstarOps account is not in the people spine yet. If you joined recently, the daily Darwinbox sync may not have picked you up. Contact People Ops if this persists."
      />
    )
  } else if (me.status === 'error') {
    body = (
      <PbStateCard
        title="Could not load your profile"
        body={me.message}
        retry={() => setMeRetryToken((t) => t + 1)}
        role="alert"
      />
    )
  } else {
    // loading, or ready-with-redirect-in-flight
    body = <PbStateCard title="Opening your profile…" body="Finding you in the Phone Book." />
  }

  return (
    <ToastHost>
      <div className="pb">
        <header className="topbar">
          <div className="stripe"></div>
          <div className="wrap row">
            <a className="home" href="#phonebook" aria-label="Phone Book home">
              <img className="logo logo-c" src={brandAsset('logo-horizontal-color.png')} alt="Northstar Operations" />
              <img className="logo logo-w" src={brandAsset('logo-horizontal-white.png')} alt="Northstar Operations" />
            </a>
            <PersonSearch />
            <div className="me">
              {/* D1 - the pack's top bar has logo / search / theme / name /
                  avatar and no return link. Phone Book is reached from inside
                  the VoC Control Tower, so without this the only way back is
                  the browser button (specs/213 prd.md, Deviations).

                  Same pill treatment as the theme toggle: no new visual
                  language, no invented icon. Two words, so it cannot wrap at
                  900px where the bar is tightest (risks.md R26). */}
              <a className="tgl" href={BACK_TO_VOC_HREF}>Back to VoC</a>
              <button
                type="button"
                className="tgl"
                onClick={() => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))}
                aria-label="Switch theme"
                aria-pressed={theme === 'dark'}
              >
                {theme === 'dark' ? 'Light' : 'Dark'}
              </button>
              {me.status === 'ready' && (
                <>
                  <span className="name">{me.person.full_name}</span>
                  {me.person.photo_url ? (
                    <img className="avatar sm" src={me.person.photo_url} alt="" />
                  ) : (
                    <span className="avatar sm" aria-hidden="true">{initialsOf(me.person.full_name)}</span>
                  )}
                </>
              )}
            </div>
          </div>
        </header>
        {body}
      </div>
    </ToastHost>
  )
}

// Exported surface = inner screen wrapped in the route error boundary, keyed by
// `sub` so navigating away from a failed route clears the failure state.
export function PhoneBookApp({ sub }: { sub: string }): JSX.Element {
  return (
    <PhoneBookErrorBoundary key={sub}>
      <PhoneBookAppInner sub={sub} />
    </PhoneBookErrorBoundary>
  )
}

// Default export so App.tsx may register this surface either statically or via
// React.lazy(() => import(...)) without an interop shim.
export default PhoneBookApp
