import { useEffect, useState } from 'react'

import { useApi } from '../../api/client'
import { formatLastSynced } from '../../lib/academy-sync'
import {
  fmtPct,
  learnersSearchUrl,
  type LearnerSearchResponse,
  type LearnerSearchResult,
} from '../../lib/academy-api'
import {
  learnerProfileHref,
  normalizedLearnerQuery,
  shouldSearchLearners,
  getCities,
  getHubsByCity,
  getDeptsByCityHub,
  getManagersByCityHubDept,
  filterLearnersByCascade,
  type CascadeFilters,
} from './learnerProfileHelpers'
import { SearchSelect } from './SearchSelect'

export function LearnerSearchResults({
  query,
  results,
  loading,
  error,
  retry,
  selectedEmployeeCode,
  lastSyncedAt,
  filters,
  onFiltersChange,
}: {
  query: string
  results: LearnerSearchResult[]
  loading: boolean
  error: string | null
  retry: () => void
  selectedEmployeeCode: string | null
  lastSyncedAt?: string
  filters: CascadeFilters
  onFiltersChange: (filters: CascadeFilters) => void
}): JSX.Element {
  if (!shouldSearchLearners(query)) {
    return <div id="gk-learner-search-results" hidden />
  }

  if (loading) {
    return (
      <div id="gk-learner-search-results" className="lsres">
        <div className="none" role="status" aria-live="polite">Searching learners…</div>
      </div>
    )
  }

  if (error) {
    return (
      <div id="gk-learner-search-results" className="lsres">
        <div className="none" role="alert">
          Learner search is unavailable.{' '}
          <button type="button" className="btn" onClick={retry}>Retry</button>
        </div>
      </div>
    )
  }

  // Cascade filter options
  const cities = getCities(results)
  const hubs = filters.city ? getHubsByCity(results, filters.city) : []
  const depts = filters.city && filters.hub ? getDeptsByCityHub(results, filters.city, filters.hub) : []
  const managers = filters.city && filters.hub && filters.dept
    ? getManagersByCityHubDept(results, filters.city, filters.hub, filters.dept)
    : []

  // Filter results by cascade selections
  const filteredResults = filterLearnersByCascade(results, filters)

  const CascadeFilterControls = () => (
    <div className="cascade-filters">
      <SearchSelect
        label="City"
        allLabel="City"
        title="Filter by city"
        value={filters.city || ''}
        onChange={(v) => onFiltersChange({ ...filters, city: v || undefined, hub: undefined, dept: undefined, manager: undefined })}
        options={cities}
      />
      {filters.city && (
        <SearchSelect
          label="Hub"
          allLabel="Hub"
          title="Filter by hub"
          value={filters.hub || ''}
          onChange={(v) => onFiltersChange({ ...filters, hub: v || undefined, dept: undefined, manager: undefined })}
          options={hubs}
        />
      )}
      {filters.city && filters.hub && (
        <SearchSelect
          label="Department"
          allLabel="Department"
          title="Filter by department"
          value={filters.dept || ''}
          onChange={(v) => onFiltersChange({ ...filters, dept: v || undefined, manager: undefined })}
          options={depts}
        />
      )}
      {filters.city && filters.hub && filters.dept && (
        <SearchSelect
          label="Manager"
          allLabel="Manager"
          title="Filter by manager"
          value={filters.manager || ''}
          onChange={(v) => onFiltersChange({ ...filters, manager: v || undefined })}
          options={managers}
        />
      )}
    </div>
  )

  if (filteredResults.length === 0) {
    const hasFilters = filters.city || filters.hub || filters.dept || filters.manager
    const msg = hasFilters ? 'No learners match your filter selection.' : `No learner matches "${query}".`
    return (
      <div id="gk-learner-search-results" className="lsres">
        <CascadeFilterControls />
        <div className="none" role="status">{msg}</div>
      </div>
    )
  }

  // Design result row (design.js lsList): a <button> whose first child is the
  // name in <b>, followed by plain lines separated by <br>. The dropdown styles
  // `.lsres button` directly, so anything other than a button child is unstyled.
  return (
    <>
      <CascadeFilterControls />
      <div id="gk-learner-search-results" className="lsres" role="listbox" aria-label="Learner search results">
        {filteredResults.map((learner) => (
          // The mock uses a <button> here, but this app's results are real
          // addresses (#TrainingAcademy/learner/{code}). An anchor keeps middle-click,
          // copy-link and open-in-new-tab working, which a button silently
          // drops. `.lsres button` is the styling hook, so the anchor carries
          // no class of its own — the rule below re-points it at anchors too.
          <a
            key={learner.employee_code}
            href={learnerProfileHref(learner.employee_code)}
            role="option"
            aria-current={learner.employee_code === selectedEmployeeCode}
            aria-selected={learner.employee_code === selectedEmployeeCode}
          >
            <b>{learner.name}</b>
            {learner.employee_code}
            {learner.designation ? `, ${learner.designation}` : ''}
            <br />
            {learner.dept || 'Department unavailable'}
            <br />
            {learner.courses_assigned > 0
              ? `${fmtPct(learner.completion_pct)} complete of ${learner.courses_assigned} assigned`
              : 'No assignments'}
          </a>
        ))}
      </div>
      {lastSyncedAt && (
        <div className="cfgnote">Results as of {formatLastSynced(lastSyncedAt)}</div>
      )}
    </>
  )
}

export function LearnerSearchControl({
  selectedEmployeeCode = null,
}: {
  selectedEmployeeCode?: string | null
}): JSX.Element {
  const [query, setQuery] = useState('')
  const [settledQuery, setSettledQuery] = useState('')
  const [filters, setFilters] = useState<CascadeFilters>({})

  useEffect(() => {
    const timer = window.setTimeout(() => setSettledQuery(normalizedLearnerQuery(query)), 200)
    return () => window.clearTimeout(timer)
  }, [query])

  const searchUrl = shouldSearchLearners(settledQuery) ? learnersSearchUrl(settledQuery) : null
  const learnerSearch = useApi<LearnerSearchResponse>(searchUrl)

  // `.lsres` is display:none until `.lsrch` also carries `.open`
  // (design.css: `.lsrch.open .lsres{display:block}`), and the mock adds that
  // class on focus/input and drops it on outside-click. Without the toggle the
  // dropdown is permanently invisible, so `open` is real state here — and there
  // must be exactly ONE .lsrch element: nesting a second one puts the results
  // outside the element that carries `.open`, and the selector stops matching.
  const [open, setOpen] = useState(false)

  return (
    <section
      className={open ? 'lsrch open' : 'lsrch'}
      aria-labelledby="gk-learner-search-label"
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setOpen(false)
      }}
    >
      {/*
        The design's search is `<input class="chip" id="lpQ" type="search"
        placeholder="Find a learner by name or employee code" aria-label="Find a
        learner">` inside .lsrch — the accessible name comes from aria-label, and
        there is NO visible <label>. This rendered one anyway, so prod showed the
        words "Find a learner" jammed against an input that also had no class at
        all, so `.chip` never styled it (verified live: input.className === "").

        The label is kept for the a11y tree via sr-only rather than deleted, so
        the control still announces itself while matching the mock visually.
      */}
      <label id="gk-learner-search-label" htmlFor="gk-learner-search-input" className="sr-only">
        Find a learner
      </label>
      <input
        className="chip"
        id="gk-learner-search-input"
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
        placeholder="Name, employee code, or department"
        aria-label="Search learner by name, employee code, or department"
        role="combobox"
        aria-autocomplete="list"
        aria-controls="gk-learner-search-results"
        aria-expanded={open && shouldSearchLearners(settledQuery)}
        autoComplete="off"
      />
      <LearnerSearchResults
        query={settledQuery}
        results={learnerSearch.data?.results ?? []}
        loading={learnerSearch.loading}
        error={learnerSearch.error}
        retry={learnerSearch.retry}
        selectedEmployeeCode={selectedEmployeeCode}
        lastSyncedAt={learnerSearch.data?.last_synced_at}
        filters={filters}
        onFiltersChange={setFilters}
      />
    </section>
  )
}
