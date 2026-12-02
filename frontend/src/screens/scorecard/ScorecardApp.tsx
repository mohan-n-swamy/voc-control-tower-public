import { SummaryBullets } from '../../components/SummaryBullets'
/**
 * V2-SCORECARD — the nested three-duty scorecard, one screen at three scopes
 * (R29-R34). Mounts inside V2Shell at #scorecard. Implemented FROM the vendored
 * auteur design pack specs/217-specialist-360-v2/design/V2-SCORECARD.html (states
 * 1-6). design-gate: ignore
 *
 * Nationwide reads are available to every signed-in user. Shell scope is an
 * optional filter; personal metadata never blocks the national scorecard.
 * Missing values remain em dashes and source failures remain visible.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { downloadElementAsPng } from '../../lib/export-utils'
import { useTier } from '../../lib/tier'
import { useV2Shell, writeScopeHash } from '../../lib/v2shell'
import {
  scorecard,
  type Duty,
  type Grain,
  type ScopeResponse,
  type ScorecardQuery,
  type SummaryResponse,
  type TableQuery,
  type TableResponse,
} from '../../api/scorecard'
import {
  composeScorecardLines,
  drillHref,
  encodeFiltersVerbatim,
  fmtDate,
  fmtInt,
  LOCKED_PROBE_CAPTION,
  type DrillContext,
} from './scorecardHelpers'
import { DutyTable, StateLegend } from './DutyTable'
import './scorecard.css'

type LoadState = 'loading' | 'live' | 'fact_missing' | 'scope_denied' | 'error'

function isoWeekMonday(d: Date): string {
  const day = (d.getUTCDay() + 6) % 7
  const monday = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate() - day))
  return monday.toISOString().slice(0, 10) // ist-lint-exempt: non-display — serialize UTC calendar arithmetic as an API week key.
}

/** The week the screen OPENS on: the last COMPLETE one, never the running week.
 *
 * QA on 2026-08-31 (a Monday) found the scorecard defaulting to the week that
 * had barely started and reporting a false all-clear: "0 of 9 cities have an
 * HMO team persistently below their own city average", every figure a hard 0.
 * The same endpoint one week back returned 6 cities flagged, 39 flagged team
 * members, Bengaluru grooming-fatal 95 / needs_action.
 *
 * JOBS-TO-BE-DONE §J2.6 names a false all-clear as this screen's defining
 * failure, and §J2.4 asks for the last complete week — a screen that tells a
 * city head "nothing is wrong" because the week is one day old is worse than
 * one that fails to load.
 */
function lastCompleteWeekMonday(now: Date = new Date()): string {
  const thisMonday = new Date(`${isoWeekMonday(now)}T00:00:00Z`)
  thisMonday.setUTCDate(thisMonday.getUTCDate() - 7)
  return thisMonday.toISOString().slice(0, 10) // ist-lint-exempt: non-display — serialize date-only previous-week boundary.
}

function shiftPeriod(start: string, periodType: 'week' | 'month', dir: -1 | 1): string {
  const d = new Date(`${start}T00:00:00Z`)
  if (periodType === 'week') d.setUTCDate(d.getUTCDate() + 7 * dir)
  else d.setUTCMonth(d.getUTCMonth() + dir)
  return d.toISOString().slice(0, 10) // ist-lint-exempt: non-display — serialize date-only period navigation.
}

function grainFor(resolution: ScopeResponse['resolution']): Grain {
  return resolution === 'hubs' ? 'hmo' : resolution === 'city' ? 'city' : 'national'
}

function statusOf(message: string): number | null {
  const m = message.match(/\b(40[13]|422|500|503)\b/)
  return m ? Number(m[1]) : null
}

function dash(v: number | null | undefined): string {
  return v === null || v === undefined ? '—' : fmtInt(v)
}

export default function ScorecardApp() {
  const { email } = useTier()
  const { scope: selectedScope, shell } = useV2Shell()
  const scopeKind = selectedScope ?? 'national'
  const captureRef = useRef<HTMLDivElement | null>(null)
  const [scope, setScope] = useState<ScopeResponse | null>(null)
  const [summary, setSummary] = useState<SummaryResponse | null>(null)
  const [table, setTable] = useState<TableResponse | null>(null)
  const [state, setState] = useState<LoadState>('loading')
  const [errorText, setErrorText] = useState<string | null>(null)
  const [periodType, setPeriodType] = useState<'week' | 'month'>('week')
  const [periodStart, setPeriodStart] = useState<string>(() => lastCompleteWeekMonday())
  const [rankBy, setRankBy] = useState<Duty | null>(null)
  const [expanded, setExpanded] = useState<string | null>(null)
  const [capturing, setCapturing] = useState(false)

  useEffect(() => {
    const ac = new AbortController()
    scorecard
      .scope(ac.signal)
      .then(s => {
        if (ac.signal.aborted) return
        setScope(s)
      })
      .catch(() => { /* Personal metadata is optional; nationwide reads continue. */ })
    return () => ac.abort()
  }, [])

  const grain: Grain = grainFor(scopeKind)
  const city = scope?.city ?? shell?.scope.city ?? null
  const scopeValue = scopeKind === 'city' ? city : scopeKind === 'hubs' ? (scope?.hub_ids[0] != null ? String(scope.hub_ids[0]) : null) : null

  const query: TableQuery | null = useMemo(() => {
    if (scopeKind !== 'national' && !scopeValue) return null
    const base: ScorecardQuery = {
      scope: scopeKind,
      scope_value: scopeValue,
      period_type: periodType,
      period_start: periodStart,
    }
    return { ...base, grain: grainFor(scopeKind), rank_by: rankBy, expand: expanded }
  }, [scopeKind, scopeValue, periodType, periodStart, rankBy, expanded])

  useEffect(() => {
    if (!query) {
      setSummary(null)
      setTable(null)
      setState('error')
      setErrorText('This personal filter is unavailable. Choose National to view all records.')
      return
    }
    const ac = new AbortController()
    setSummary(null)
    setTable(null)
    setState('loading')
    Promise.all([scorecard.summary(query, ac.signal), scorecard.table(query, ac.signal)])
      .then(([nextSummary, nextTable]) => {
        if (ac.signal.aborted) return
        setSummary(nextSummary)
        setTable(nextTable)
        setErrorText(null)
        setState('live')
      })
      .catch(e => {
        if (ac.signal.aborted) return
        const message = (e as Error).message
        const status = statusOf(message)
        setErrorText(message)
        if (status === 503) setState('fact_missing')
        else if (status === 403) setState('scope_denied')
        else setState('error')
      })
    return () => ac.abort()
  }, [query])

  const drill: DrillContext = useMemo(
    () => ({
      scope: scopeKind,
      scope_value: query?.scope_value ?? null,
      period_type: periodType,
      period_start: periodStart,
    }),
    [scopeKind, query?.scope_value, periodType, periodStart],
  )

  const periodEndLabel = useMemo(() => {
    const nextStart = shiftPeriod(periodStart, periodType, 1)
    const d = new Date(`${nextStart}T00:00:00Z`)
    d.setUTCDate(d.getUTCDate() - 1)
    return fmtDate(d.toISOString()) // ist-lint-exempt: non-display — intermediate ISO value; fmtDate renders the IST date.
  }, [periodStart, periodType])

  const onPng = useCallback(async () => {
    const el = captureRef.current
    if (!el) return
    setCapturing(true)
    await new Promise(resolve => requestAnimationFrame(() => resolve(null)))
    try {
      // PNG footer contract (PUB-2): scope · as-of · duty · provisional — rendered
      // by the .sc-pngfoot strip while data-capturing is set.
      await downloadElementAsPng(el, `scorecard-${grain}-${periodStart}`, {
        asOf: table?.as_of ?? summary?.as_of ?? null,
        footer: false,
      })
    } finally {
      setCapturing(false)
    }
  }, [grain, periodStart, table?.as_of, summary?.as_of])

  const coverage = scope?.coverage ?? {}
  const testExcluded = summary?.test_excluded ?? table?.test_excluded ?? {}
  const provisional = table?.is_provisional ?? summary?.is_provisional ?? true
  const asOf = table?.as_of ?? summary?.as_of ?? null
  const asOfLabel = asOf
    ? new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata' }).format(new Date(asOf))
    : '—'
  const scopeLabel = scopeKind === 'national' ? 'Scope: National' : scopeKind === 'city' ? `Scope: ${scope?.city_name ?? city ?? 'your city'}` : `Scope: your ${scope?.hub_count ?? '—'} hubs`
  const lines = summary ? composeScorecardLines(summary.slots) : null

  const numeratorCount = grain === 'hmo' ? summary?.slots.painful_prick_count : null
  const denominatorCount = grain === 'hmo' ? summary?.slots.team_orders : null

  const scopeButtons = (
    <div className="sc-scope" role="group" aria-label="Scope">
      {(
        [
          ['national', 'Scope: National'],
          ['city', city ? `Scope: ${scope?.city_name ?? city} (your city)` : 'Scope: your city'],
          ['hubs', scope?.hub_count ? `Scope: your ${scope.hub_count} hubs` : 'Scope: your hubs'],
        ] as const
      ).map(([value, label]) => {
        const enabled = value === 'national' || (value === 'city' ? !!city : !!scope?.hub_ids.length)
        return (
          <button
            key={value}
            type="button"
            disabled={!enabled}
            aria-pressed={scopeKind === value}
            onClick={() => writeScopeHash(value)}
            title={enabled ? undefined : 'No personal assignment is available for this filter. National remains available.'}
          >
            {label}
          </button>
        )
      })}
    </div>
  )


  return (
    <div className="sc-root sc-page">
      <div className="sc-card" ref={captureRef} data-capturing={capturing || undefined} data-sc-capture>
        <header className="sc-chrome">
          {scopeButtons}
          <span className="sc-caption sc-period">
            <button type="button" className="sc-btn" aria-label="Previous period" onClick={() => setPeriodStart(s => shiftPeriod(s, periodType, -1))}>
              ←
            </button>
            {periodType === 'week' ? 'Week to' : 'Month to'} {periodEndLabel}
            {provisional && <span className="sc-chip">provisional</span>}
            <button type="button" className="sc-btn" aria-label="Next period" onClick={() => setPeriodStart(s => shiftPeriod(s, periodType, 1))}>
              →
            </button>
            <button
              type="button"
              className="sc-btn"
              onClick={() => setPeriodType(t => (t === 'week' ? 'month' : 'week'))}
              title="Toggle week / month period"
            >
              {periodType === 'week' ? 'Week' : 'Month'}
            </button>
          </span>
          <span className="sc-caption">
            <span className="sc-muted">Filters</span>{' '}
            {grain === 'national' ? 'all channels · all cities' : grain === 'city' ? 'all channels · all FieldSpecialist' : 'channel At-Home · all FieldSpecialist'} · min n{' '}
            <span className="sc-mono">—</span>
          </span>
          {grain !== 'hmo' && (
            <span className="sc-caption">
              <span className="sc-muted">Rank by duty</span>
              <span className="sc-rankby">
                {(['performance', 'discipline', 'learning'] as const).map(duty => (
                  <button key={duty} type="button" aria-pressed={rankBy === duty} onClick={() => setRankBy(r => (r === duty ? null : duty))}>
                    {duty.charAt(0).toUpperCase() + duty.slice(1)}
                  </button>
                ))}
              </span>
            </span>
          )}
          <div className="sc-right">
            <span className="sc-caption sc-muted">
              Data as of <span className="sc-mono">{asOfLabel}</span> IST
            </span>
            <a className="sc-btn" href="#definitions">
              Definitions
            </a>
            {query && state === 'live' ? (
              <a className="sc-btn" href={scorecard.exportUrl(query)}>
                CSV
              </a>
            ) : (
              <button type="button" className="sc-btn" disabled>
                CSV
              </button>
            )}
            <button type="button" className="sc-btn" onClick={onPng} disabled={state !== 'live'}>
              PNG
            </button>
          </div>
        </header>

        <section className="sc-verdict">
          {lines ? (
            <SummaryBullets items={[lines.headline, ...lines.bullets]} />
          ) : state === 'loading' ? (
            <SummaryBullets items={['Loading the scorecard…']} />
          ) : null}
          {state === 'fact_missing' && <div className="sc-blocked">fact table not built</div>}
          {state === 'scope_denied' && (
            <div className="sc-blocked" title={errorText ?? undefined}>
              The scorecard request was denied. Retry National or ask an administrator to check the service.
            </div>
          )}
          {state === 'error' && <div className="sc-blocked">{errorText}</div>}
          <div className="sc-links">
            <a href={drillHref(grain === 'hmo' ? 'vpp-per-1000' : 'orders-completed', 'numerator', drill)}>
              → <span className="sc-mono">{dash(numeratorCount)}</span> rows, numerator
            </a>
            <a href={drillHref('orders-completed', 'denominator', drill)}>
              → <span className="sc-mono">{dash(denominatorCount)}</span> rows, denominator
            </a>
            {grain === 'hmo' && (
              <span className="sc-muted">
                Active: drew at least one completed order in the window. Rostered FieldSpecialist with no draws stay as a greyed &ldquo;no
                draws&rdquo; row.
              </span>
            )}
            {grain === 'city' && (
              <span className="sc-muted">
                Hub register coverage: <span className="sc-mono">{dash(coverage.hubs_with_hmo)}</span> of{' '}
                <span className="sc-mono">{dash(coverage.hubs_total)}</span> hubs carry an HMO id.
              </span>
            )}
            {grain === 'national' && (
              <span className="sc-muted">Comparator at this scope is each team&rsquo;s own city average, never the national mean.</span>
            )}
          </div>
        </section>

        {state === 'live' && table ? (
          <>
            <DutyTable
              rows={table.rows}
              grain={table.grain}
              learningHeaderTag={table.learning_header_tag}
              dvTag={table.dv_columns_tag}
              rankBy={rankBy}
              scopeLabel={scopeLabel}
              requestedBy={email}
              drill={drill}
              expanded={expanded}
              onExpand={setExpanded}
            />
            <StateLegend />
          </>
        ) : state === 'fact_missing' ? (
          <section className="sc-unresolved">
            <p className="sc-unresolved-note">
              No metrics render until <span className="sc-mono">specialist_wbr.order_fact</span> is built (entity 30, MEA-1 slice). The
              503 above is the designed contract — this screen never falls back to roster denominators or 90-day precomputes.
            </p>
          </section>
        ) : state === 'scope_denied' ? (
          <section className="sc-unresolved">
            <p className="sc-unresolved-note">
              Nationwide reads are available to signed-in users. This denial is a service error; no fallback data is shown.
            </p>
          </section>
        ) : null}

        <section className="sc-below" aria-label="Below the fold">
          <div>
            <div className="sc-below-head">
              <h2>Heat map, {scopeLabel.replace(/^Scope: /, '')}</h2>
              <span className="sc-caption sc-muted">
                V2-HEATMAP grid at reduced height, restricted to this scope. Your own row carries the HMO chip.
              </span>
            </div>
            <div className="sc-below-card">
              {/* C7 STOP: the V2-HEATMAP grid contract is not on this branch — no
                  one-off heat grid with demo cells is drawn in its place. */}
              <p className="sc-muted">The scope-restricted heat map lands with V2-HEATMAP; this branch draws no substitute grid.</p>
            </div>
          </div>
          <div>
            <h2>
              Interventions logged on your people, {periodType} to {periodEndLabel}
            </h2>
            <div className="sc-below-card">
              {summary?.interventions?.state === 'live' && summary.interventions.items.length > 0 ? (
                <table className="sc-itv-table">
                  <thead>
                    <tr>
                      <th>FieldSpecialist</th>
                      <th>Type</th>
                      <th>Date</th>
                      <th>Remark</th>
                      <th>Logged by</th>
                    </tr>
                  </thead>
                  <tbody>
                    {summary.interventions.items.map(item => (
                      <tr key={item.intervention_id}>
                        <td>
                          <a href={`#specialist:${item.specialist_id}`}>{item.specialist_name ?? item.specialist_id}</a>
                        </td>
                        <td>{item.type}</td>
                        <td className="sc-mono">{item.occurred_on}</td>
                        <td>{item.remark ?? '—'}</td>
                        <td>{item.logged_by}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : summary?.interventions?.state === 'blocked' ? (
                <p className="sc-muted">{summary.interventions.blocked_reason ?? 'interventions land with V2-WAVES'}</p>
              ) : (
                <p>
                  No interventions are logged on your people in this window. Log one from any FieldSpecialist row above; the record appears
                  here and on that FieldSpecialist&rsquo;s record.
                </p>
              )}
            </div>
          </div>
          <p className="sc-check-number">
            Check a number: <a href={`#rows/${encodeFiltersVerbatim({ ...drill })}`}>→ raw rows for this scope and window</a> ·{' '}
            <a href="#definitions">→ definitions and reconciliation</a> · test entities excluded:{' '}
            <span className="sc-mono">{dash(testExcluded.specialist)}</span> FieldSpecialist,{' '}
            <span className="sc-mono">{dash(testExcluded.hubs)}</span> hubs. Active fleet:{' '}
            <span className="sc-mono">{dash(coverage.drew_30d)}</span> FieldSpecialist drew in the last 30 days,{' '}
            <span className="sc-mono">{dash(coverage.rostered_idle_30d)}</span> did not.
            {testExcluded.specialist === null && coverage.drew_30d === null && (
              <span className="sc-muted"> Counts land with the first fact build ({LOCKED_PROBE_CAPTION} values stay in the pack, not on screen).</span>
            )}
          </p>
        </section>

        <div className="sc-pngfoot">
          {scopeLabel} · data as of {asOfLabel} IST · duty: {rankBy ?? 'all three'} · {provisional ? 'provisional' : 'settled'}
        </div>
      </div>
    </div>
  )
}
