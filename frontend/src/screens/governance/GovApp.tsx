import { SummaryBullets } from '../../components/SummaryBullets'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
// GovApp.tsx — V2-GOV, the governance room (spec 217, pack/V2-GOV C2–C9).
//
// design-gate: ignore — this is NOT hand-rolled design. It is the pixel-faithful
// translation of the vendored pack specs/217-specialist-360-v2/design/V2-GOV.html
// (the gate only looks for a design/ folder up-tree of this file).
//
// Pixel-faithful translation of specs/217-specialist-360-v2/design/V2-GOV.html:
// dark chrome bar · context chips · verdict (locked first sentence, R43 slots)
// · five tabs (Access and export log · Data freshness · Audit trail · Scope
// assignments · Users and roles (existing)) · definitions accordion · write
// surfaces docked below so they cover nothing.
//
// Route #governance renders inside <V2Shell> (App.tsx). Rank gate: rbac_admin
// (rank 20) via useTier().isAdmin — below that the screen shows the empty state
// "not available at your tier", never a blank crash (C2 §4.3).
//
// Not scope-parameterised (R34 exception): no scope selector state here.
// Desktop 1440 only (R64): gov.css carries no @media (max-width) rule.
// No PNG (F2 carve-out): downloadElementAsPng is never imported in this folder.
// UsersRoles is embedded VERBATIM as tab 5 — a hand-off, not a redesign.
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { UsersRoles } from '../UsersRoles'
import { useTier } from '../../lib/tier'
import { fmtIST } from '../../lib/time'
import { apiDownload } from '../../api/client'
import {
  getAuditTrail, getBuildStatus, getFreshness, getLog, getScopes, getSummary,
  grantScope, logCsvUrl, postRebuildRequest, postReview, revokeScope,
  type AuditResponse, type BuildStatusResponse, type FreshnessResponse, type GovAction,
  type GrantRow, type LogFilters, type LogResponse, type LogRow, type PartitionRow,
  type PendingRow, type ReviewMark, type ScopeType, type ScopesResponse, type SummaryResponse,
} from '../../api/governance'
import {
  COPY, DASH, EMPTY_SLOTS, FEED_LABEL, FEED_NOTE, JOB_LABEL, PENDING_KIND_LABEL, REBUILD_FLOOR,
  composeGovBullets, composeGovHeadline, composeGovSentence, feedTone, fmtIstStamp, fmtIstTime, fmtMonth,
  jobTone, monthKey, n, partitionStateLabel, partitionTone, scopeLabel, tierLabel, unresolvedHmoSentence,
  type GovSentenceSlots, type Tone,
} from './govHelpers'
import './gov.css'

type TabKey = 'log' | 'fresh' | 'audit' | 'scope' | 'users'

const TABS: { key: TabKey; label: string }[] = [
  { key: 'log', label: 'Access and export log' },
  { key: 'fresh', label: 'Data freshness' },
  { key: 'audit', label: 'Audit trail' },
  { key: 'scope', label: 'Scope assignments' },
  { key: 'users', label: 'Users and roles (existing)' },
]

const ACTIONS: GovAction[] = ['exit-evidence view', 'exit-evidence download', 'joiner-list export', 'PII reveal', 'CSV export']

const DEFS: [string, string][] = [
  ['Exit-evidence view and download', 'Opening or downloading the evidence pack behind an exit decision. Both require a stated purpose; a view without one is itself a finding and is surfaced in the review queue.'],
  ['PII reveal', 'Unmasking a patient number on the raw-rows screen. Every reveal writes the user id, request id and timestamp, and is visible to the city head and to compliance.'],
  ['Reconciliation state', 'From the exit-code contract: green, known baseline, new failure, or blind. Blind means the check could not run and is never reported as green.'],
  ['Degraded partition', 'A month whose fact-table partition is stale or suspended. A suspended partition reads degraded, never as zero, so an absent month cannot be mistaken for a clean one.'],
  ['Dormant grant', 'A scope grant with no use in 60 days. Flagged for review, never revoked automatically: the flag prompts a person, it does not act.'],
]

type Sheet =
  | { kind: 'grant'; pending?: PendingRow | null }
  | { kind: 'revoke'; grant: GrantRow }
  | { kind: 'mark'; row: LogRow }
  | { kind: 'rebuild'; partition: PartitionRow }

interface Load<T> { data: T | null; error: string | null; loading: boolean }

function useLoad<T>(fn: () => Promise<T>, deps: unknown[]): Load<T> & { reload: () => void } {
  const [state, setState] = useState<Load<T>>({ data: null, error: null, loading: true })
  const [tick, setTick] = useState(0)
  useEffect(() => {
    let alive = true
    setState(s => ({ ...s, loading: true }))
    fn().then(data => { if (alive) setState({ data, error: null, loading: false }) })
      .catch(err => { if (alive) setState({ data: null, error: describeError(err), loading: false }) })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick])
  const reload = useCallback(() => setTick(t => t + 1), [])
  return { ...state, reload }
}

function describeError(err: unknown): string {
  const msg = (err as Error)?.message ?? String(err)
  if (/ 403:/.test(msg)) return 'not available at your tier (403)'
  if (/ 503:/.test(msg)) return `${NEEDS_LIVE_WIRE}: governance data (503)`
  return msg
}

function Pill({ tone, dashed, children }: { tone: Tone; dashed?: boolean; children: ReactNode }): React.JSX.Element {
  return <span className={`gov-pill gov-pill--${tone}${dashed ? ' gov-pill--dashed' : ''}`}>{children}</span>
}

// ---------------------------------------------------------------------------
// Screen
// ---------------------------------------------------------------------------

export default function GovApp(): React.JSX.Element {
  const { isAdmin, isLoading: tierLoading, email } = useTier()
  const [tab, setTab] = useState<TabKey>('log')
  const [sheet, setSheet] = useState<Sheet | null>(null)
  const [defsOpen, setDefsOpen] = useState(false)
  const [action, setAction] = useState<GovAction | 'all'>('all')

  if (tierLoading) return <section className="gov"><p className="gov-empty">Checking your tier…</p></section>
  if (!isAdmin) {
    return (
      <section className="gov">
        <p className="gov-empty">Governance is {COPY.notAvailable}. It needs the RBAC admin tier (rank 20) or the named reviewer.</p>
      </section>
    )
  }

  return (
    <GovRoom
      email={email}
      tab={tab} setTab={setTab}
      sheet={sheet} setSheet={setSheet}
      defsOpen={defsOpen} setDefsOpen={setDefsOpen}
      action={action} setAction={setAction}
    />
  )
}

interface RoomProps {
  email: string | null
  tab: TabKey; setTab: (t: TabKey) => void
  sheet: Sheet | null; setSheet: (s: Sheet | null) => void
  defsOpen: boolean; setDefsOpen: (v: boolean) => void
  action: GovAction | 'all'; setAction: (a: GovAction | 'all') => void
}

function GovRoom(p: RoomProps): React.JSX.Element {
  const summary = useLoad<SummaryResponse>(() => getSummary(30), [])
  const fresh = useLoad<FreshnessResponse>(() => getFreshness(), [])
  const [reloadKey, setReloadKey] = useState(0)
  const summaryReload = summary.reload
  const bump = useCallback(() => { setReloadKey(k => k + 1); summaryReload() }, [summaryReload])

  const slots: GovSentenceSlots = useMemo(() => {
    const s = summary.data?.sentence_slots
    const jobs = fresh.data?.jobs
    const notWired = fresh.data?.feeds.filter(f => f.state === 'not wired').map(f => f.feed.replace(/ /g, '-')) ?? []
    return {
      ...EMPTY_SLOTS,
      ...(s ?? {}),
      job_states: jobs && jobs.length === 3 ? jobs.map(j => j.state) : null,
      as_of_ist: fmtIstTime(jobs?.[0]?.as_of ?? null),
      not_wired_feed: fresh.data ? (notWired.length ? notWired.join(', ') : null) : null,
    }
  }, [summary.data, fresh.data])

  const testExcluded = fresh.data?.jobs[0]?.one_line_result?.test_excluded
  const asOf = fresh.data?.jobs[0]?.as_of ?? null
  const bullets = composeGovBullets(slots)

  const chips: { label: string; muted?: boolean }[] = [
    { label: 'Surface: governance, last on the rail' },
    { label: 'Window: last 30 days' },
    { label: 'Scope: not scope-parameterised, all cities and hubs' },
    { label: `Filters: ${p.action === 'all' ? 'all actions, all people' : `${p.action}, all people`}` },
    { label: 'Access: RBAC admin and named reviewer' },
    { label: `Test entities excluded: ${n(testExcluded?.specialist)} FieldSpecialist, ${n(testExcluded?.hubs)} hubs`, muted: true },
  ]

  return (
    <section className="gov" data-screen-label="V2-GOV">
      <div className="gov-chrome">
        <div className="gov-chrome-left">
          <span className="gov-chrome-brand">FieldSpecialist 360</span>
          <span className="gov-chrome-sep" />
          <span className="gov-chrome-title">Governance room</span>
          <span className="gov-chrome-code">V2-GOV</span>
          <span className="gov-chrome-badge">RBAC admin and named reviewer only</span>
        </div>
        <div className="gov-chrome-right">
          <span className="gov-chrome-asof">Data as of {fmtIstStamp(asOf)}</span>
          <span className="gov-chrome-scope">Not scope-parameterised</span>
        </div>
      </div>

      <div className="gov-context">
        <span className="gov-kicker">Context</span>
        {chips.map(c => <span key={c.label} className={`gov-chip${c.muted ? ' gov-chip--muted' : ''}`}>{c.label}</span>)}
        <a href="#definitions" className="gov-link">metric definitions</a>
      </div>

      <div className="gov-verdict">
        <div className="gov-verdict-main">
          <div title={composeGovSentence(slots)}><SummaryBullets items={[composeGovHeadline(slots), ...bullets]} /></div>
          <p className="gov-verdict-note">
            {summary.error
              ? `${summary.error}. An em dash means the count is unknown, not zero.`
              : 'Counts come from the access log, export log, build runs and hierarchy. An em dash means the count is unknown, not zero. Narrative sits outside this verdict and never restates a figure.'}
          </p>
        </div>
        <div className="gov-verdict-side">
          <button type="button" className="gov-btn gov-btn--secondary" onClick={() => void apiDownload(logCsvUrl({ action: p.action === 'all' ? null : p.action, days: 30 }), 'governance-log.csv').then(bump)}>
            ⤓ CSV
          </button>
          <p className="gov-verdict-csv">{COPY.csvOnly}</p>
        </div>
      </div>

      <div className="gov-tabs" role="tablist">
        {TABS.map(t => (
          <button key={t.key} type="button" role="tab" aria-selected={p.tab === t.key}
            className={`gov-tab${p.tab === t.key ? ' gov-tab--on' : ''}`} onClick={() => p.setTab(t.key)}>
            {t.label}
          </button>
        ))}
      </div>

      {p.tab === 'log' && <LogTab action={p.action} setAction={p.setAction} reloadKey={reloadKey} onMark={row => p.setSheet({ kind: 'mark', row })} />}
      {p.tab === 'fresh' && <FreshTab fresh={fresh} />}
      {p.tab === 'audit' && <AuditTab />}
      {p.tab === 'scope' && (
        <ScopeTab reloadKey={reloadKey}
          onGrant={pending => p.setSheet({ kind: 'grant', pending })}
          onRevoke={grant => p.setSheet({ kind: 'revoke', grant })}
          onRebuild={partition => p.setSheet({ kind: 'rebuild', partition })} />
      )}
      {p.tab === 'users' && <UsersTab />}

      <div id="definitions" className="gov-defs">
        <button type="button" className="gov-defs-toggle" onClick={() => p.setDefsOpen(!p.defsOpen)}>
          <span>Definitions</span>
          <span className="gov-defs-label">{p.defsOpen ? 'Hide' : 'Show'}</span>
        </button>
        {p.defsOpen && (
          <div className="gov-defs-grid">
            {DEFS.map(([term, body]) => (
              <div key={term}><p className="gov-def-term">{term}</p><p className="gov-def-body">{body}</p></div>
            ))}
            <div>
              <p className="gov-def-term">Test entities</p>
              <p className="gov-def-body">Excluded once at the fact table, not by a name pattern on any screen. Currently excluded: {n(testExcluded?.specialist)} FieldSpecialist, {n(testExcluded?.hubs)} hubs.</p>
            </div>
            <p className="gov-defs-more"><a href="#definitions" className="gov-link">Full registry, SQL and reconciliation → V2-DEFS</a></p>
          </div>
        )}
      </div>

      {p.sheet && (
        <SheetDock sheet={p.sheet} email={p.email} close={() => p.setSheet(null)} onWritten={() => { p.setSheet(null); bump() }} />
      )}
    </section>
  )
}

// ---------------------------------------------------------------------------
// Tab 1 — Access and export log (C4b + C5)
// ---------------------------------------------------------------------------

function LogTab({ action, setAction, reloadKey, onMark }: {
  action: GovAction | 'all'; setAction: (a: GovAction | 'all') => void; reloadKey: number; onMark: (row: LogRow) => void
}): React.JSX.Element {
  const [person, setPerson] = useState<string>('')
  const filters: LogFilters = { action: action === 'all' ? null : action, person: person || null, days: 30 }
  const log = useLoad<LogResponse>(() => getLog(filters), [action, person, reloadKey])
  // Filter options must survive a person/action selection. Use the same log API's
  // unfiltered 30-day snapshot; the table retains server-side filtering.
  const peopleLog = useLoad<LogResponse>(() => getLog({ days: 30 }), [reloadKey])
  const people = useMemo(() => Array.from(new Set((peopleLog.data?.rows ?? []).map(r => r.viewer))).sort(), [peopleLog.data])

  return (
    <div className="gov-tabbody">
      <div className="gov-filters">
        <div>
          <p className="gov-kicker gov-kicker--field">Action</p>
          <div className="gov-seg">
            {(['all', ...ACTIONS] as (GovAction | 'all')[]).map(a => (
              <button key={a} type="button" className={`gov-seg-btn${action === a ? ' gov-seg-btn--on' : ''}`} onClick={() => setAction(a)}>
                {a === 'all' ? 'All' : a}
              </button>
            ))}
          </div>
        </div>
        <div>
          <p className="gov-kicker gov-kicker--field">Person</p>
          <select className="gov-select" value={person} onChange={e => setPerson(e.target.value)} aria-label="Person">
            <option value="">All people</option>
            {people.map(v => <option key={v} value={v}>{v}</option>)}
          </select>
        </div>
        <div>
          <p className="gov-kicker gov-kicker--field">Window</p>
          <div className="gov-field-static">Last 30 days</div>
        </div>
      </div>
      <p className="gov-body">An exit-evidence view without a purpose is itself a finding, so the purpose column is never blank in the live log. Denied requests appear as rows, never silently absent.</p>

      <div className="gov-scroll">
        <table className="gov-table">
          <thead>
            <tr>
              {['Time', 'Viewer', 'Action', 'Subject or export', 'Purpose', 'Scope', 'Review'].map(h => <th key={h}>{h}</th>)}
            </tr>
          </thead>
          <tbody>
            {log.loading && <tr><td colSpan={7} className="gov-td-muted">Loading the log…</td></tr>}
            {log.error && <tr><td colSpan={7} className="gov-td-muted">{log.error}</td></tr>}
            {log.data && log.data.rows.length === 0 && <tr><td colSpan={7} className="gov-td-muted">No log rows in the last 30 days for these filters.</td></tr>}
            {log.data?.rows.map(r => (
              <tr key={r.access_id} className={r.denied ? 'gov-row--denied' : undefined}>
                <td className="gov-mono gov-td-faint">{fmtIST(r.accessed_at)}</td>
                <td className="gov-td-strong">{r.viewer}</td>
                <td>{r.action}{r.denied ? ' · denied' : ''}</td>
                <td className={`gov-mono${r.subject_or_export ? '' : ' gov-td-faint'}`}>{r.subject_or_export ?? DASH}</td>
                <td className={r.purpose ? undefined : 'gov-td-faint'}>{r.purpose ?? DASH}</td>
                <td className={r.scope ? undefined : 'gov-td-faint'}>{r.scope ?? DASH}</td>
                <td className="gov-td-review">
                  {r.review ? (
                    <span className="gov-mark">
                      <Pill tone={r.review.mark === 'legitimate' ? 'green' : r.review.mark === 'breach' ? 'red' : 'accent'}>{r.review.mark}</Pill>
                      <span className="gov-mark-by">reviewed by {r.review.reviewer}</span>
                    </span>
                  ) : (
                    <button type="button" className="gov-btn gov-btn--row" onClick={() => onMark(r)}>Mark reviewed</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="gov-caption">
        {log.data ? `${log.data.n} rows` : `${DASH} rows`} · {COPY.noPng}. Marked rows carry the mark and the reviewer; a re-mark supersedes, the row itself is never edited.
      </p>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Tab 2 — Data freshness (C6)
// ---------------------------------------------------------------------------

const JOB_KEYS = ['fact build', 'sheet render', 'reconciliation'] as const

function FreshTab({ fresh }: { fresh: Load<FreshnessResponse> }): React.JSX.Element {
  const jobs = fresh.data?.jobs ?? null
  const feeds = fresh.data?.feeds ?? null
  const one = jobs?.[0]?.one_line_result ?? null
  const resultLine = (job: string): string => {
    if (job === 'fact build') {
      return `Orders ${n(one?.orders)} · surveys ${n(one?.surveys)} · attribution ${n(one?.attribution_pct)}% · test excluded ${n(one?.test_excluded.specialist)} FieldSpecialist / ${n(one?.test_excluded.hubs)} hubs · active-30d ${n(one?.active_30d)}.`
    }
    if (job === 'sheet render') {
      return `Registry version ${DASH} · definitions hash matches app: ${DASH}. A mismatch means the sheet and the app are computing different rules. No runner writes an observable run row yet; orphan scripts: ${(jobs?.[1]?.orphan_scripts ?? []).join(', ') || DASH}.`
    }
    return 'State from the exit-code contract: green · known baseline · new failure · blind. Blind is not green: the check could not run, so nothing is confirmed.'
  }
  const jobRows = jobs ?? JOB_KEYS.map(j => ({ job: j, state: 'blind' as const, last_run_at: null, as_of: null, run_status: null }))
  const feedRows = feeds ?? Object.keys(FEED_LABEL).map(f => ({ feed: f, state: null, last_success_at: null, as_of: null, source_status: null }))

  return (
    <div className="gov-tabbody">
      <p className="gov-h2">Nightly jobs</p>
      <p className="gov-body gov-body--lead">Three jobs run before any screen is trustworthy. Reconciliation reports its state from the exit-code contract: green, known baseline, new failure, or blind. Blind is not green: it means the check could not run.</p>
      <div className="gov-jobs">
        {fresh.error && <p className="gov-td-muted gov-pad">{fresh.error}</p>}
        {jobRows.map((j, i) => {
          const tone = jobTone(fresh.data ? j.state : null)
          return (
            <div key={j.job} className={`gov-job gov-rail--${tone}${i % 2 ? ' gov-alt' : ''}`}>
              <div className="gov-job-head">
                <p className="gov-job-name">{JOB_LABEL[j.job] ?? j.job}</p>
                <div className="gov-job-meta">
                  <Pill tone={tone}>{fresh.data ? j.state : DASH}</Pill>
                  <span className="gov-mono gov-td-faint">{fresh.data ? (fmtIstTime(j.as_of) ?? DASH) : DASH}</span>
                </div>
              </div>
              <p className="gov-job-result">{resultLine(j.job)}</p>
            </div>
          )
        })}
      </div>

      <p className="gov-h2 gov-h2--gap">Feeds</p>
      <p className="gov-body gov-body--lead">One row per feed. A dashed row marked {NEEDS_LIVE_WIRE} has unknown values, not zero or empty results.</p>
      <div className="gov-scroll">
        <table className="gov-table">
          <thead><tr>{['Feed', 'State', 'Last successful run', 'As of', 'Note'].map(h => <th key={h}>{h}</th>)}</tr></thead>
          <tbody>
            {feedRows.map((f, i) => {
              const tone = feedTone(f.state)
              return (
                <tr key={f.feed} className={`gov-rail--${tone}${i % 2 ? ' gov-alt' : ''}`}>
                  <td className="gov-td-strong">{FEED_LABEL[f.feed] ?? f.feed}</td>
                  <td><Pill tone={tone} dashed={f.state === 'not wired'}>{f.state === 'not wired' ? NEEDS_LIVE_WIRE : f.state ?? DASH}</Pill></td>
                  <td className="gov-mono gov-td-faint">{f.last_success_at ? fmtIST(f.last_success_at) : DASH}</td>
                  <td className="gov-mono gov-td-faint">{f.as_of ? fmtIST(f.as_of) : DASH}</td>
                  <td className="gov-td-note">{FEED_NOTE[f.feed] ?? ''}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {fresh.data?.blocked_on?.length ? (
        <p className="gov-caption">Blocked on: {fresh.data.blocked_on.join(' · ')}</p>
      ) : null}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Tab 3 — Audit trail (C7, read-only)
// ---------------------------------------------------------------------------

function AuditTab(): React.JSX.Element {
  const audit = useLoad<AuditResponse>(() => getAuditTrail(90), [])
  return (
    <div className="gov-tabbody">
      <p className="gov-h2">Append-only audit trail</p>
      <p className="gov-body gov-body--lead">Interventions, cohorts and event attributions. Nothing is edited in place: a correction appends a new record and the superseded one stays visible with its correction line.</p>
      <div className="gov-trail">
        {audit.loading && <p className="gov-td-muted gov-pad">Loading the trail…</p>}
        {audit.error && <p className="gov-td-muted gov-pad">{audit.error}</p>}
        {audit.data && audit.data.rows.length === 0 && (
          <p className="gov-td-muted gov-pad">{audit.data.blocked_on?.length ? audit.data.blocked_on.join(' · ') : 'No trail rows in the last 90 days.'}</p>
        )}
        {audit.data?.rows.map((r, i) => (
          <div key={`${r.kind}-${r.id}`} className={`gov-trail-row${i % 2 ? ' gov-alt' : ''}`}>
            <div className="gov-trail-head">
              <span className="gov-mono gov-td-faint">{fmtIST(r.occurred_on)}</span>
              <span className="gov-td-strong">{r.summary}</span>
              <span className="gov-td-muted">subject {r.subject ?? DASH}</span>
              <span className="gov-td-muted">by {r.actor ?? DASH}</span>
              {r.superseded_by !== null && <span className="gov-pill gov-pill--neutral">superseded</span>}
            </div>
            {r.superseded_by !== null && (
              <p className="gov-trail-correction">corrected on {r.corrected_on ? fmtIST(r.corrected_on) : DASH} by {r.corrected_by ?? DASH}, reason {r.correction_note ?? DASH}</p>
            )}
          </div>
        ))}
      </div>
      {audit.data && audit.data.rows.length > 0 && audit.data.blocked_on?.length ? (
        <p className="gov-caption">{audit.data.blocked_on.join(' · ')}</p>
      ) : null}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Tab 4 — Scope assignments (C8a) + build status (C6 panel, C9 action)
// ---------------------------------------------------------------------------

function ScopeTab({ reloadKey, onGrant, onRevoke, onRebuild }: {
  reloadKey: number
  onGrant: (pending: PendingRow | null) => void
  onRevoke: (grant: GrantRow) => void
  onRebuild: (partition: PartitionRow) => void
}): React.JSX.Element {
  const scopes = useLoad<ScopesResponse>(() => getScopes(), [reloadKey])
  const build = useLoad<BuildStatusResponse>(() => getBuildStatus(), [reloadKey])
  const s = scopes.data

  return (
    <div className="gov-tabbody">
      <div className="gov-panel-head">
        <div>
          <p className="gov-h2">Scope grants</p>
          <p className="gov-body gov-body--lead gov-body--tight">{unresolvedHmoSentence(s?.unresolved_hmos_note_count ?? null, s?.unresolved_hmos_note_total ?? null)}</p>
        </div>
        <button type="button" className="gov-btn gov-btn--accent" onClick={() => onGrant(null)}>Grant scope</button>
      </div>
      <div className="gov-scroll">
        <table className="gov-table">
          <thead><tr>{['Person', 'Role', 'Scope', 'Granted on', 'Last used', 'Flag', ''].map((h, i) => <th key={i}>{h}</th>)}</tr></thead>
          <tbody>
            {scopes.loading && <tr><td colSpan={7} className="gov-td-muted">Loading grants…</td></tr>}
            {scopes.error && <tr><td colSpan={7} className="gov-td-muted">{scopes.error}</td></tr>}
            {s && s.grants.length === 0 && <tr><td colSpan={7} className="gov-td-muted">No scope grants yet. Grants are made from the pending-from-Darwinbox list.</td></tr>}
            {s?.grants.map((g, i) => (
              <tr key={g.scope_id} className={i % 2 ? 'gov-alt' : undefined}>
                <td className="gov-td-strong">{g.email}</td>
                <td>{tierLabel(g.tier)}</td>
                <td>{scopeLabel(g.scope_type, g.scope_value)}</td>
                <td className="gov-mono gov-td-faint">{g.granted_at ? fmtIST(g.granted_at) : DASH}</td>
                <td className="gov-mono gov-td-faint">{g.last_used ? fmtIST(g.last_used) : DASH}</td>
                <td>{g.dormant ? <Pill tone="red">{COPY.dormantFlag}</Pill> : <span className="gov-td-faint">{DASH}</span>}</td>
                <td><button type="button" className="gov-btn gov-btn--row" onClick={() => onRevoke(g)}>Revoke</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="gov-two">
        <div className="gov-card">
          <p className="gov-card-title">Pending from Darwinbox</p>
          <p className="gov-body gov-body--tight">Joins, moves and leavers with an active grant. A leaver keeps their grant until it is revoked here, so this list is the queue that closes that gap.</p>
          <table className="gov-table gov-table--card">
            <thead><tr><th>Change</th><th>Person</th><th>Current grant</th><th /></tr></thead>
            <tbody>
              {s?.pending_blocked && <tr><td colSpan={4} className="gov-td-muted">{s.pending_blocked}</td></tr>}
              {s && !s.pending_blocked && s.pending_from_darwinbox.length === 0 && <tr><td colSpan={4} className="gov-td-muted">Nothing pending.</td></tr>}
              {s?.pending_from_darwinbox.map(r => (
                <tr key={`${r.kind}-${r.email}`}>
                  <td className="gov-td-strong">{PENDING_KIND_LABEL[r.kind] ?? r.kind}</td>
                  <td>{r.email}</td>
                  <td className={r.current_scope ? undefined : 'gov-td-faint'}>{r.current_scope ?? DASH}</td>
                  <td><button type="button" className="gov-btn gov-btn--row" onClick={() => onGrant(r)}>Resolve</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="gov-card">
          <p className="gov-card-title">Unresolved HMO ids</p>
          <p className="gov-body gov-body--tight">{n(s?.unresolved_hmos_note_count)} of {n(s?.unresolved_hmos_note_total)} HMO ids do not resolve against the hub register, so their hubs fall back to the city scope and read "no HMO, ServiceHub" on the raw-rows screen. Owner: the hub register, not this screen.</p>
          <table className="gov-table gov-table--card">
            <thead><tr><th>HMO emp id</th><th>Hub</th><th>City</th><th>Rows</th></tr></thead>
            <tbody>
              {s?.unresolved_blocked && <tr><td colSpan={4} className="gov-td-muted">hub register unavailable: {s.unresolved_blocked}</td></tr>}
              {s && !s.unresolved_blocked && s.unresolved_hmos.length === 0 && <tr><td colSpan={4} className="gov-td-muted">Every HMO id resolves.</td></tr>}
              {s?.unresolved_hmos.map(h => (
                <tr key={h.hub_id}>
                  <td className="gov-mono gov-td-faint">{h.hmo_specialist_id}</td>
                  <td>{h.hub_name}</td>
                  <td>{h.city}</td>
                  <td><a className="gov-link" href={`#rows/hub:${h.hub_id}`}>→ rows</a></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <p className="gov-h2 gov-h2--gap">Build status by fact-table partition</p>
      <p className="gov-body gov-body--lead">One panel per month. A suspended partition reads degraded, never as zero: a screen must not show an absent month as a clean month. The affected-period list holds periods a known correction touches that the nightly build has not yet recomputed.</p>
      {build.error && <p className="gov-td-muted">{build.error}{/ 503/.test(build.error) ? ' — fact table not built (R7 pending)' : ''}</p>}
      {build.data && build.data.partitions.length === 0 && <p className="gov-td-muted">No fact-table partitions yet — fact table not built (R7 pending).</p>}
      <div className="gov-parts">
        {build.data?.partitions.map(part => {
          const label = partitionStateLabel(part.state)
          const tone = partitionTone(part.state)
          return (
            <div key={part.partition_month} className={`gov-part gov-rail--${tone}`}>
              <div className="gov-part-head">
                <p className="gov-part-month">{fmtMonth(part.partition_month)}</p>
                <Pill tone={tone}>{label}</Pill>
              </div>
              <p className="gov-part-line">Last built <span className="gov-mono gov-td-faint">{part.last_built ? fmtIST(part.last_built) : DASH}</span></p>
              <p className="gov-part-sub">Rows {n(part.fact_rows)}{part.state === 'suspended' ? ' (last known)' : ''}</p>
              <p className="gov-part-sub">Affected periods awaiting recompute: <span className="gov-td-faint">{part.pending_correction_periods.length ? part.pending_correction_periods.join(', ') : DASH}</span></p>
              <button type="button" className="gov-btn gov-btn--ghost" onClick={() => onRebuild(part)}>Request rebuild</button>
            </div>
          )
        })}
      </div>
      {build.data ? <p className="gov-caption">{build.data.open_rebuild_requests} open rebuild request{build.data.open_rebuild_requests === 1 ? '' : 's'}.</p> : null}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Tab 5 — Users and roles (existing screen, embedded verbatim)
// ---------------------------------------------------------------------------

function UsersTab(): React.JSX.Element {
  return (
    <div className="gov-tabbody">
      <div className="gov-handoff">
        <span className="gov-handoff-icon" aria-hidden="true">↗</span>
        <div>
          <p className="gov-card-title">Existing screen, embedded as a tab</p>
          <p className="gov-body gov-body--tight">Users and roles is a hand-off to the surface that already exists, not a redesign. It is embedded here unchanged so the reviewer can see the seam, not a replacement. It also opens standalone at <a className="gov-link" href="#users">#users</a>.</p>
        </div>
      </div>
      <div className="gov-embed">
        <UsersRoles />
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Write surfaces — docked below, cover nothing
// ---------------------------------------------------------------------------

function SheetDock({ sheet, email, close, onWritten }: { sheet: Sheet; email: string | null; close: () => void; onWritten: () => void }): React.JSX.Element {
  const title = sheet.kind === 'grant' ? 'Grant scope' : sheet.kind === 'revoke' ? 'Revoke scope' : sheet.kind === 'mark' ? 'Access review' : 'Request rebuild'
  return (
    <div className="gov-dock">
      <div className="gov-sheet">
        <p className="gov-kicker">Write surface, docked so it covers nothing</p>
        <div className="gov-sheet-head">
          <p className="gov-h2">{title}</p>
          <button type="button" className="gov-link-btn" onClick={close}>Close</button>
        </div>
        {sheet.kind === 'grant' && <GrantSheet pending={sheet.pending ?? null} close={close} onWritten={onWritten} />}
        {sheet.kind === 'revoke' && <RevokeSheet grant={sheet.grant} close={close} onWritten={onWritten} />}
        {sheet.kind === 'mark' && <MarkSheet row={sheet.row} email={email} close={close} onWritten={onWritten} />}
        {sheet.kind === 'rebuild' && <RebuildSheet partition={sheet.partition} close={close} onWritten={onWritten} />}
      </div>
    </div>
  )
}

function Radio({ on }: { on: boolean }): React.JSX.Element {
  return <span className={`gov-radio${on ? ' gov-radio--on' : ''}`} aria-hidden="true" />
}

function useWrite(): { busy: boolean; error: string | null; run: (fn: () => Promise<unknown>, done: () => void) => void } {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const run = (fn: () => Promise<unknown>, done: () => void) => {
    setBusy(true); setError(null)
    fn().then(() => { setBusy(false); done() }).catch(err => { setBusy(false); setError(describeError(err)) })
  }
  return { busy, error, run }
}

const TIER_OPTIONS: [string, string][] = [['city_head', 'City head'], ['logistic_manager', 'Logistic Manager'], ['hmo', 'HMO'], ['training_team', 'Training lead'], ['trainer', 'Trainer']]

function GrantSheet({ pending, close, onWritten }: { pending: PendingRow | null; close: () => void; onWritten: () => void }): React.JSX.Element {
  const [personEmail, setPersonEmail] = useState(pending?.email ?? '')
  const [tier, setTier] = useState(pending?.suggested_tier ?? 'logistic_manager')
  const [scopeType, setScopeType] = useState<ScopeType>(pending?.suggested_scope?.scope_type ?? 'city')
  const [scopeValue, setScopeValue] = useState(pending?.suggested_scope?.scope_value ?? '')
  const [reason, setReason] = useState('')
  const w = useWrite()
  const canGrant = personEmail.trim() !== '' && reason.trim() !== '' && (scopeType === 'national' || scopeValue.trim() !== '')

  return (
    <div className="gov-sheet-body">
      <p className="gov-body gov-body--tight">Grants are made from the pending-from-Darwinbox list so a grant always traces to a personnel change. Every grant is written to the log with your user id.</p>
      <div>
        <p className="gov-field-label">Person (from pending)</p>
        <input className="gov-input" value={personEmail} onChange={e => setPersonEmail(e.target.value)} placeholder="company email" aria-label="Person" />
      </div>
      <div>
        <p className="gov-field-label">Role</p>
        <select className="gov-input" value={tier} onChange={e => setTier(e.target.value)} aria-label="Role">
          {TIER_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </div>
      <div>
        <p className="gov-field-label">Scope</p>
        <div className="gov-radios">
          {([['national', 'National'], ['city', 'A city'], ['hubs', 'A set of hubs']] as [ScopeType, string][]).map(([v, l]) => (
            <button key={v} type="button" className="gov-radio-label" onClick={() => setScopeType(v)}><Radio on={scopeType === v} />{l}</button>
          ))}
        </div>
        {scopeType !== 'national' && (
          <input className="gov-input gov-input--gap" value={scopeValue} onChange={e => setScopeValue(e.target.value)}
            placeholder={scopeType === 'city' ? 'city code from the hub register, e.g. BLR' : 'hub ids, comma-separated, e.g. 12, 37'} aria-label="Scope value" />
        )}
      </div>
      <div>
        <p className="gov-field-label">Reason</p>
        <textarea className="gov-textarea" value={reason} onChange={e => setReason(e.target.value)}
          placeholder="Which personnel change this grant follows. Required: a grant without a reason cannot be reviewed later." aria-label="Reason" />
      </div>
      {w.error && <p className="gov-error">{w.error}</p>}
      <div className="gov-sheet-actions">
        <button type="button" className="gov-btn gov-btn--primary" disabled={!canGrant || w.busy} onClick={() => w.run(() => grantScope({
          email: personEmail.trim(),
          scope_type: scopeType,
          scope_value: scopeType === 'national' ? null : scopeType === 'city' ? scopeValue.trim() : scopeValue.split(',').map(x => x.trim()).filter(Boolean),
          reason: reason.trim(),
          tier,
        }), onWritten)}>Grant</button>
        <button type="button" className="gov-btn gov-btn--ghost" onClick={close}>Cancel</button>
      </div>
    </div>
  )
}

function RevokeSheet({ grant, close, onWritten }: { grant: GrantRow; close: () => void; onWritten: () => void }): React.JSX.Element {
  const w = useWrite()
  const scope = grant.scope_type === 'national' ? 'National' : grant.scope_type
  return (
    <div className="gov-sheet-body">
      <p className="gov-h2">Revoke {scope} scope from {tierLabel(grant.tier)} {grant.email}?</p>
      <p className="gov-body">{COPY.revokeStays} {COPY.revokeSecond}</p>
      <div className="gov-kv">
        <span className="gov-kv-k">Role</span><span className="gov-kv-v">{tierLabel(grant.tier)}</span>
        <span className="gov-kv-k">Scope</span><span className="gov-kv-v">{scopeLabel(grant.scope_type, grant.scope_value)}</span>
        <span className="gov-kv-k">Granted on</span><span className="gov-td-faint">{grant.granted_at ? fmtIST(grant.granted_at) : DASH}</span>
        <span className="gov-kv-k">Last used</span><span className="gov-td-faint">{grant.last_used ? fmtIST(grant.last_used) : DASH}</span>
      </div>
      {w.error && <p className="gov-error">{w.error}</p>}
      <div className="gov-sheet-actions">
        <button type="button" className="gov-btn gov-btn--primary" disabled={w.busy} onClick={() => w.run(() => revokeScope({ scope_id: grant.scope_id }), onWritten)}>Confirm</button>
        <button type="button" className="gov-btn gov-btn--ghost" onClick={close}>Cancel</button>
      </div>
    </div>
  )
}

const MARKS: [ReviewMark, string][] = [['legitimate', 'Legitimate'], ['needs a conversation', 'Needs a conversation'], ['breach', 'Breach']]

function MarkSheet({ row, email, close, onWritten }: { row: LogRow; email: string | null; close: () => void; onWritten: () => void }): React.JSX.Element {
  const [mark, setMark] = useState<ReviewMark>('legitimate')
  const [note, setNote] = useState('')
  const w = useWrite()
  const breachNeedsNote = mark === 'breach' && note.trim() === ''
  return (
    <div className="gov-sheet-body">
      <p className="gov-body gov-body--tight">Access review on one log row. The mark and your name{email ? ` (${email})` : ''} stay on the row; the row itself is never edited or removed.</p>
      <div className="gov-kv gov-kv--narrow">
        <span className="gov-kv-k">Time</span><span className="gov-mono gov-td-faint">{fmtIST(row.accessed_at)}</span>
        <span className="gov-kv-k">Viewer</span><span className="gov-kv-v">{row.viewer}</span>
        <span className="gov-kv-k">Action</span><span className="gov-kv-v">{row.action}</span>
        <span className="gov-kv-k">Purpose</span><span className={row.purpose ? 'gov-kv-v' : 'gov-td-faint'}>{row.purpose ?? DASH}</span>
      </div>
      <div>
        <p className="gov-field-label gov-field-label--gap">Judgement</p>
        <div className="gov-radios">
          {MARKS.map(([v, l]) => (
            <button key={v} type="button" className={`gov-choice${mark === v ? ' gov-choice--on' : ''}`} onClick={() => setMark(v)}><Radio on={mark === v} />{l}</button>
          ))}
        </div>
      </div>
      <div>
        <p className="gov-field-label">Note</p>
        <textarea className="gov-textarea" value={note} onChange={e => setNote(e.target.value)}
          placeholder="What you checked and what you concluded. A breach mark without a note cannot be actioned." aria-label="Note" />
      </div>
      {w.error && <p className="gov-error">{w.error}</p>}
      <div className="gov-sheet-actions">
        <button type="button" className="gov-btn gov-btn--primary" disabled={w.busy || breachNeedsNote} onClick={() => w.run(() => postReview(row.access_id, { mark, note: note.trim() || null }), onWritten)}>Save</button>
        <button type="button" className="gov-btn gov-btn--ghost" onClick={close}>Cancel</button>
      </div>
    </div>
  )
}

function RebuildSheet({ partition, close, onWritten }: { partition: PartitionRow; close: () => void; onWritten: () => void }): React.JSX.Element {
  const [month, setMonth] = useState(monthKey(partition.partition_month))
  const [periods, setPeriods] = useState<string[]>(partition.pending_correction_periods)
  const [extra, setExtra] = useState('')
  const [reason, setReason] = useState('')
  const w = useWrite()
  const monthOk = /^\d{4}-\d{2}$/.test(month) && month >= REBUILD_FLOOR
  return (
    <div className="gov-sheet-body">
      <p className="gov-h2">Request rebuild of {fmtMonth(`${month}-01`)}?</p>
      <p className="gov-body">Request rebuild — {COPY.rebuildConfirm}</p>
      <div>
        <p className="gov-field-label">Partition (month, floor {REBUILD_FLOOR})</p>
        <input className="gov-input" type="month" min={REBUILD_FLOOR} value={month} onChange={e => setMonth(e.target.value)} aria-label="Partition month" />
        {!monthOk && <p className="gov-error">Month must be {REBUILD_FLOOR} or later (R5).</p>}
      </div>
      <div className="gov-card gov-card--flat">
        <p className="gov-kicker">Affected periods</p>
        <div className="gov-periods">
          {periods.length === 0 && <span className="gov-mono gov-td-faint">{DASH}</span>}
          {periods.map(pp => (
            <label key={pp} className="gov-period"><input type="checkbox" defaultChecked onChange={e => { if (!e.target.checked) setPeriods(ps => ps.filter(x => x !== pp)) }} /><span className="gov-mono">{pp}</span></label>
          ))}
        </div>
        <div className="gov-period-add">
          <input className="gov-input" value={extra} onChange={e => setExtra(e.target.value)} placeholder="add a period the panel does not know, e.g. 2026-W18" aria-label="Add period" />
          <button type="button" className="gov-btn gov-btn--ghost" onClick={() => { if (extra.trim()) { setPeriods(ps => [...ps, extra.trim()]); setExtra('') } }}>Add</button>
        </div>
        <p className="gov-caption gov-caption--tight">Periods a known correction touches that the nightly build has not recomputed. Empty is allowed when the request is prophylactic.</p>
      </div>
      <div>
        <p className="gov-field-label">Reason</p>
        <textarea className="gov-textarea" value={reason} onChange={e => setReason(e.target.value)} placeholder="Why this partition must be recomputed." aria-label="Reason" />
      </div>
      {w.error && <p className="gov-error">{w.error}</p>}
      <div className="gov-sheet-actions">
        <button type="button" className="gov-btn gov-btn--primary" disabled={w.busy || !monthOk || reason.trim() === ''} onClick={() => w.run(() => postRebuildRequest({ partition_month: month, affected_periods: periods, reason: reason.trim() }), onWritten)}>Confirm</button>
        <button type="button" className="gov-btn gov-btn--ghost" onClick={close}>Cancel</button>
      </div>
    </div>
  )
}
