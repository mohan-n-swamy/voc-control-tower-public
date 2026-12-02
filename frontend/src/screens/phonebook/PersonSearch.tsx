// PersonSearch.tsx — Phone Book topbar search control.
//
// Mirrors the TrainingAcademy LearnerSearchControl pattern (raw query → 200ms settled
// query → fetch → dropdown; blur-outside/Escape closes) but talks to
// /v1/people/search through api/phonebook.ts and renders with the S1 mock's
// class vocabulary (.search / .sres). Results are real anchors
// (#phonebook/{person_id}) so middle-click, copy-link and open-in-new-tab
// keep working — same reasoning as the TrainingAcademy search results.
import { useEffect, useState } from 'react'

import { searchPeople } from '../../api/phonebook'
import type { SearchRow } from '../../api/phonebook'
import { initialsOf, normalizedQuery, profileHref, shouldSearch } from './phonebookHelpers'

const DEBOUNCE_MS = 200

/** The inside of one result anchor: avatar, name line, and the pack's two
 *  muted lines (designation/department/site, then mobile/Slack/plate).
 *
 *  Exported so the row contract is testable on its own: this repo's vitest has
 *  no DOM, so a full <PersonSearch /> render never reaches the results list.
 *
 *  `row.handle` already ends in '@' (the server builds it as
 *  split_part(email,'@',1)||'@') so it is rendered bare. `row.slack_handle` is
 *  stored WITHOUT '@' and gets one here, same as InfoCard. `row.matched_plate`
 *  is non-null ONLY when the row was reached by a plate match, so a name search
 *  never discloses anyone's vehicle. */
export function SearchRowBody({ row }: { row: SearchRow }): JSX.Element {
  const identity = [
    row.mobile,
    row.slack_handle ? `@${row.slack_handle}` : null,
    row.matched_plate,
  ].filter(Boolean)
  return (
    <>
      {row.photo_url ? (
        <img className="avatar xs" src={row.photo_url} alt="" />
      ) : (
        <span className="avatar xs" aria-hidden="true">{initialsOf(row.full_name)}</span>
      )}
      <span className="srmain">
        <b>{row.full_name}</b>
        {row.handle && <em>{row.handle}</em>}
      </span>
      <span className="srsub">
        {[row.designation, row.department, row.office_city].filter(Boolean).join(' · ')}
      </span>
      {identity.length > 0 && <span className="srsub">{identity.join(' · ')}</span>}
    </>
  )
}

type SearchState =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'ready'; rows: SearchRow[] }
  | { status: 'error'; message: string }

export function PersonSearch(): JSX.Element {
  const [query, setQuery] = useState('')
  const [settledQuery, setSettledQuery] = useState('')
  const [open, setOpen] = useState(false)
  const [state, setState] = useState<SearchState>({ status: 'idle' })
  const [retryToken, setRetryToken] = useState(0)

  useEffect(() => {
    const timer = window.setTimeout(() => setSettledQuery(normalizedQuery(query)), DEBOUNCE_MS)
    return () => window.clearTimeout(timer)
  }, [query])

  useEffect(() => {
    if (!shouldSearch(settledQuery)) {
      setState({ status: 'idle' })
      return
    }
    let stale = false
    setState({ status: 'loading' })
    searchPeople(settledQuery)
      .then((res) => {
        if (!stale) setState({ status: 'ready', rows: res.results })
      })
      .catch((e) => {
        if (stale) return
        setState({ status: 'error', message: e instanceof Error ? e.message : String(e) })
      })
    return () => {
      stale = true
    }
  }, [settledQuery, retryToken])

  const showResults = open && shouldSearch(settledQuery)

  return (
    <div
      className={open ? 'search open' : 'search'}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setOpen(false)
      }}
    >
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" strokeWidth="2.2" aria-hidden="true">
        <circle cx="11" cy="11" r="7"></circle>
        <path d="M20 20l-4.2-4.2"></path>
      </svg>
      <input
        type="search"
        value={query}
        onChange={(event) => {
          setQuery(event.target.value)
          setOpen(true)
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={(event) => {
          if (event.key === 'Escape') setOpen(false)
        }}
        placeholder="Search anyone at NorthstarOps"
        aria-label="Search anyone at NorthstarOps"
        role="combobox"
        aria-autocomplete="list"
        aria-controls="pb-search-results"
        aria-expanded={showResults}
        autoComplete="off"
      />
      {showResults && (
        <div id="pb-search-results" className="sres" role="listbox" aria-label="People search results">
          {state.status === 'loading' && (
            <div className="none" role="status" aria-live="polite">Searching…</div>
          )}
          {state.status === 'error' && (
            <div className="none" role="alert">
              Search is unavailable.{' '}
              <button type="button" className="ghost" onClick={() => setRetryToken((t) => t + 1)}>
                Retry
              </button>
            </div>
          )}
          {state.status === 'ready' && state.rows.length === 0 && (
            <div className="none" role="status">No one matches “{settledQuery}”.</div>
          )}
          {state.status === 'ready' &&
            state.rows.map((row) => (
              <a
                key={row.person_id}
                href={profileHref(row)}
                role="option"
                aria-selected={false}
                onMouseDown={(event) => {
                  // The input blurs on mousedown. relatedTarget is often null,
                  // so onBlur unmounts this list before click fires and the
                  // hash never changes. Holding focus until click navigates.
                  event.preventDefault()
                }}
                onClick={() => setOpen(false)}
              >
                <SearchRowBody row={row} />
              </a>
            ))}
        </div>
      )}
    </div>
  )
}
