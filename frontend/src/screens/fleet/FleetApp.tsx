import { SummaryBullets } from '../../components/SummaryBullets'
import { summaryPoints } from '../../lib/summary'
/**
 * FleetApp.tsx — V2-FLEET, fleet and certification (#fleet), spec 217 W9.
 *
 * Pixel-faithful port of the locked artboard specs/217-specialist-360-v2/design/V2-FLEET.html
 * (design-gate: ignore — the vendored auteur artboard lives under specs/, not up-tree of
 * this folder; structure, order and copy come from it, data comes from /v1/fleet/*).
 *
 * Order (prompt §ABOVE/BELOW THE FOLD): verdict sentence (C3) · Block 1 active fleet with
 * the explicit rostered-idle row and 8-period series · Block 2 new joiners · Block 3
 * certification coverage with two stream columns per line (R52) · joiner list with the
 * gated export (C5b) · age-cohort split (tab S7) · definitions.
 *
 * Honesty rules carried into pixels: a 503 renders the server's own absence sentence;
 * a 403 renders inline and the readable table stays; null renders an em dash, never 0;
 * the e-Clinic cell renders the literal "channel not yet split" (C8); no figure on this
 * screen is a literal — every number arrives from the API.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  blockCsvUrl,
  DeniedError,
  downloadJoinerListCsv,
  fetchAgeCohort,
  fetchFleetActive,
  fleetActiveRowsHref,
  fetchFleetCoverage,
  fleetCoverageRowsHref,
  fetchFleetJoiners,
  fetchJoinerList,
  NotBuiltError,
  type BlockExport,
  type CoverageLine,
  type FleetActiveResponse,
  type FleetAgeCohortResponse,
  type FleetCoverageResponse,
  type FleetJoinersResponse,
  type FleetQuery,
  type FleetSeriesPoint,
  type JoinerListResponse,
} from '../../api/fleet'
import { definitionHref } from '../../lib/definitionsLink'
import { downloadElementAsPng } from '../../lib/export-utils'
import { useV2Shell } from '../../lib/v2shell'
import {
  AGE_SEGMENT_LABEL,
  CHANNEL_LABEL,
  composeFleetSentence,
  COVERAGE_LINE_LABEL,
  currentPeriod,
  DASH,
  fmtAsOfIST,
  fmtDate,
  fmtN,
  fmtPct,
  formatChannelCell,
  grainOf,
  readPeriodHash,
  rowsLabel,
  slotStatus,
  stepPeriod,
  windowLabel,
  writePeriodHash,
  type FleetSentenceSlots,
  type PeriodGrain,
} from './fleetHelpers'
import './fleet.css'

// --------------------------------------------------------------------------- #
// fetch-state plumbing                                                          #
// --------------------------------------------------------------------------- #

type FetchState<T> =
  | { status: 'loading' }
  | { status: 'ok'; data: T }
  | { status: 'not_built'; detail: string }
  | { status: 'denied'; detail: string }
  | { status: 'error'; detail: string }

function useFleetFetch<T>(
  fetcher: (q: FleetQuery, signal?: AbortSignal) => Promise<T>,
  q: FleetQuery | null,
): FetchState<T> {
  const [result, setResult] = useState<{ q: FleetQuery | null; state: FetchState<T> }>({ q: null, state: { status: 'loading' } })
  useEffect(() => {
    if (!q) return
    const ctrl = new AbortController()
    const setState = (state: FetchState<T>) => { if (!ctrl.signal.aborted) setResult({ q, state }) }
    setState({ status: 'loading' })
    fetcher(q, ctrl.signal)
      .then((data) => setState({ status: 'ok', data }))
      .catch((e: unknown) => {
        if ((e as { name?: string })?.name === 'AbortError') return
        if (e instanceof NotBuiltError) setState({ status: 'not_built', detail: e.detail })
        else if (e instanceof DeniedError) setState({ status: 'denied', detail: e.detail })
        else setState({ status: 'error', detail: String((e as Error)?.message ?? e) })
      })
    return () => ctrl.abort()
  }, [fetcher, q])
  return result.q === q ? result.state : { status: 'loading' }
}

function StateNote({ state, what }: { state: FetchState<unknown>; what: string }): React.JSX.Element {
  if (state.status === 'loading') return <div className="fleet-empty">Loading {what}…</div>
  if (state.status === 'not_built')
    return (
      <div className="fleet-empty">
        <strong>Not built:</strong> {(state as { detail: string }).detail}
      </div>
    )
  if (state.status === 'denied')
    return (
      <div className="fleet-empty">
        <strong>Not shown:</strong> {(state as { detail: string }).detail}
      </div>
    )
  return (
    <div className="fleet-empty">
      <strong>Error:</strong> {(state as { detail: string }).detail}
    </div>
  )
}

// --------------------------------------------------------------------------- #
// shared block chrome                                                           #
// --------------------------------------------------------------------------- #

function BlockActions({ what, q, onPng }: { what: BlockExport; q: FleetQuery; onPng: () => void }): React.JSX.Element {
  return (
    <div className="fleet-actions">
      <button type="button" className="fleet-btn" onClick={() => window.open(blockCsvUrl(what, q), '_blank')}>
        CSV
      </button>
      <button type="button" className="fleet-btn" onClick={onPng}>
        PNG
      </button>
    </div>
  )
}

function PngFooter({ period, scopeLabel, asOf, provisional, filters }: {
  period: string
  scopeLabel: string
  asOf: string | null
  provisional: boolean
  filters: string
}): React.JSX.Element {
  // RF-15: the footer lives in the DOM so the PNG snapshot carries it.
  return (
    <p className="fleet-png-footer">
      {period} · {scopeLabel} · {filters} · as-of {asOf ?? DASH} · {provisional ? 'provisional' : 'settled'}
    </p>
  )
}

// V2-DEFS deep link. The old literal (fleet-definitions) is not a registered
// slug, so every def click parsed as unknown and booted the user to the
// tower landing (2026-09-01 pixel audit). definitionHref is the sole producer.
function defHref(metricId?: string): string {
  return definitionHref(metricId ?? null)
}

/** Only metrics with a supported Fleet person-row route can be linked.
 * Idle, joiner and age drills remain unavailable. */
const FLEET_DRILL_BLOCKED =
  'not wired: fleet metrics are not raw-rows metrics — drill lands with the fleet rows hand-off'

function BlockedRows({ children }: { children: React.ReactNode }): React.JSX.Element {
  return (
    <span className="fleet-drill-blocked" aria-disabled="true" title={FLEET_DRILL_BLOCKED}>
      {children}
    </span>
  )
}

function Spark({ series, cur, pick }: { series: FleetSeriesPoint[]; cur: string; pick: (s: FleetSeriesPoint) => number | null }): React.JSX.Element {
  const values = series.map(pick)
  if (values.every((v) => v === null)) return <span className="fleet-spark-empty" aria-hidden="true" />
  const max = Math.max(1, ...values.map((v) => v ?? 0))
  return (
    <span className="fleet-spark" aria-hidden="true">
      {series.map((s, i) => (
        <span key={s.period} className={s.period === cur ? 'cur' : undefined} style={{ height: `${Math.max(11, Math.round(((values[i] ?? 0) / max) * 100))}%` }} />
      ))}
    </span>
  )
}

// --------------------------------------------------------------------------- #
// the screen                                                                    #
// --------------------------------------------------------------------------- #

export function FleetApp(): React.JSX.Element {
  const { shell, asOf, scope } = useV2Shell()
  const [period, setPeriod] = useState<string>(() => readPeriodHash(currentPeriod('week')))
  const grain: PeriodGrain = grainOf(period)

  useEffect(() => {
    const onHash = () => setPeriod(readPeriodHash(currentPeriod('week')))
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  // Memoised: useFleetFetch keys its effect on this object, so a fresh object per render
  // would refetch in a loop.
  const shellCity = shell?.scope.city ?? null
  const q: FleetQuery | null = useMemo(
    () => (scope ? { scope, scopeValue: scope === 'city' ? shellCity : null, period } : null),
    [scope, shellCity, period],
  )

  const active = useFleetFetch(fetchFleetActive, q)
  const joiners = useFleetFetch(fetchFleetJoiners, q)
  const coverage = useFleetFetch(fetchFleetCoverage, q)
  const joinerList = useFleetFetch(fetchJoinerList, q)
  const ageCohort = useFleetFetch(fetchAgeCohort, q)

  const [exportDenied, setExportDenied] = useState<string | null>(null)
  const [defsOpen, setDefsOpen] = useState(false)

  const verdictRef = useRef<HTMLDivElement>(null)
  const block1Ref = useRef<HTMLDivElement>(null)
  const block2Ref = useRef<HTMLDivElement>(null)
  const block3Ref = useRef<HTMLDivElement>(null)
  const ageRef = useRef<HTMLDivElement>(null)

  const anyOk =
    active.status === 'ok' ? active.data : joiners.status === 'ok' ? joiners.data : coverage.status === 'ok' ? coverage.data : null
  const asOfIso = anyOk?.as_of ?? asOf?.as_of ?? null
  const provisional = anyOk?.period.provisional ?? true
  const periodLabel = anyOk?.period.label ?? (grain === 'week' ? period.replace(/^\d{4}-W/, 'Week ') : period)
  const scopeLabel = anyOk?.scope_label ?? (scope === 'city' ? `City: ${shell?.scope.city ?? DASH}` : scope === 'hubs' ? 'Your hubs' : 'National')
  const testExcluded = anyOk?.test_excluded ?? { specialist: null, hubs: null }

  const png = useCallback(
    (ref: React.RefObject<HTMLDivElement | null>, name: string) => {
      if (ref.current) void downloadElementAsPng(ref.current, `fleet-${name}-${period}`, { asOf: asOfIso, footer: false })
    },
    [asOfIso, period],
  )

  const setGrain = (g: PeriodGrain) => {
    const next = currentPeriod(g)
    setPeriod(next)
    writePeriodHash(next)
  }
  const step = (n: number) => {
    const next = stepPeriod(period, n)
    setPeriod(next)
    writePeriodHash(next)
  }

  const slots: FleetSentenceSlots = buildSlots(periodLabel, scopeLabel, active, joiners, coverage, testExcluded)

  if (!scope) return <div className="fleet"><div className="fleet-block"><div className="fleet-empty">Loading shell context…</div></div></div>

  const query = q as FleetQuery

  return (
    <section className="fleet" aria-label="Fleet and certification">
      {/* header */}
      <div className="fleet-head">
        <div className="fleet-head-left">
          <span className="fleet-kicker">FieldSpecialist 360</span>
          <span className="fleet-head-sep" aria-hidden="true" />
          <span className="fleet-title">Fleet and certification</span>
          <span className="fleet-code">V2-FLEET</span>
        </div>
        <div className="fleet-head-right">
          <span className="fleet-asof">{fmtAsOfIST(asOfIso)}</span>
          {provisional ? <span className="fleet-pill">{periodLabel} provisional</span> : null}
        </div>
      </div>

      {/* context chips */}
      <div className="fleet-context">
        <span className="fleet-kicker">Context</span>
        <span className="fleet-chip">Metric set: fleet, joiners, certification</span>
        <span className="fleet-chip">
          Period: {grain === 'week' ? 'ISO week' : 'calendar month'} {periodLabel.replace('Week ', '')}
          {anyOk ? ` (${windowLabel(anyOk.period.window_start, anyOk.period.window_end)})` : ''}
        </span>
        <span className="fleet-chip">Scope: {scopeLabel}</span>
        <span className="fleet-chip">Filters: completed orders only, first completed draw in period for joiners</span>
        <span className="fleet-chip">Denominator: drew in period, never a roster or HR flag</span>
        <span className="fleet-chip fleet-chip-inset">
          Test entities excluded: {fmtN(testExcluded.specialist)} FieldSpecialist, {fmtN(testExcluded.hubs)} hubs
        </span>
        <a href="#definitions">metric definitions</a>
      </div>

      {/* verdict */}
      <div className="fleet-verdict" ref={verdictRef}>
        <div className="fleet-verdict-text">
          <SummaryBullets items={summaryPoints(composeFleetSentence(slots))} />
          <p className="fleet-slot-status">{slotStatus(slots)}</p>
        </div>
        <div className="fleet-verdict-side">
          <BlockActions what="active" q={query} onPng={() => png(verdictRef, 'verdict')} />
          <p className="fleet-source-note">Source: specialist_wbr order fact (sheet tab "specialist tracker" absorbed). Scope is a parameter.</p>
        </div>
      </div>

      {/* controls */}
      <div className="fleet-controls">
        <div>
          <p className="fleet-control-label">Period</p>
          <div className="fleet-seg" role="group" aria-label="Period grain">
            <button type="button" className={grain === 'week' ? 'on' : undefined} onClick={() => setGrain('week')}>
              ISO week
            </button>
            <button type="button" className={grain === 'month' ? 'on' : undefined} onClick={() => setGrain('month')}>
              Calendar month
            </button>
          </div>
        </div>
        <div>
          <p className="fleet-control-label">Selected</p>
          <div className="fleet-seg" role="group" aria-label="Period selection">
            <button type="button" onClick={() => step(-1)} aria-label="Previous period">
              ‹
            </button>
            <button type="button" className="on" disabled>
              {periodLabel}
            </button>
            <button type="button" onClick={() => step(1)} aria-label="Next period">
              ›
            </button>
          </div>
        </div>
        <p className="fleet-controls-note">
          Scope is a parameter: the computation does not change with it. Switch scope in the top bar. The latest period is
          provisional until it closes.
        </p>
      </div>

      {/* BLOCK 1 — active fleet */}
      <div className="fleet-block" ref={block1Ref}>
        <div className="fleet-block-head">
          <div>
            <p className="fleet-block-title">Block 1 · Active fleet, {grain === 'week' ? 'weekly' : 'monthly'} · {scopeLabel}</p>
            <p className="fleet-block-desc">
              Active means drew at least one completed order in the period. <a href={defHref()}>definition</a> · Scheduler
              IS_ACTIVE and Darwinbox status are never the denominator. "Managed by Training" adds nothing: this is the whole
              active fleet.
            </p>
          </div>
          <BlockActions what="active" q={query} onPng={() => png(block1Ref, 'active')} />
        </div>
        {active.status === 'ok' ? (
          <ActiveTable data={active.data} q={query} periodLabel={periodLabel} />
        ) : (
          <StateNote state={active} what="the active fleet" />
        )}
        {active.status === 'ok' ? (
          <p className="fleet-block-foot">The rostered-idle line is always shown, never omitted. {active.data.rostered_idle_note}.</p>
        ) : null}
        <PngFooter period={periodLabel} scopeLabel={scopeLabel} asOf={asOfIso} provisional={provisional} filters="completed orders only" />
      </div>

      {/* BLOCK 2 — new joiners */}
      <div className="fleet-block fleet-block-sunken" ref={block2Ref}>
        <div className="fleet-block-head">
          <div>
            <p className="fleet-block-title">Block 2 · New joiners, {grain === 'week' ? 'weekly' : 'monthly'} · {scopeLabel}</p>
            <p className="fleet-block-desc">
              Joiners by first completed draw in the period (not an HR date of joining), split by the channel of their first
              completed order. Certified before first draw counts the joiner only if a certification completed strictly before
              that order.
            </p>
          </div>
          <BlockActions what="joiners" q={query} onPng={() => png(block2Ref, 'joiners')} />
        </div>
        {joiners.status === 'ok' ? <JoinersTable data={joiners.data} q={query} /> : <StateNote state={joiners} what="new joiners" />}
        {joiners.status === 'ok' ? (
          <p className="fleet-block-foot">e-Clinic reads "channel not yet split" until the five-bucket extension lands.</p>
        ) : null}
        <PngFooter period={periodLabel} scopeLabel={scopeLabel} asOf={asOfIso} provisional={provisional} filters="first completed draw in period" />
      </div>

      {/* BLOCK 3 — certification coverage */}
      <div className="fleet-block" ref={block3Ref}>
        <div className="fleet-block-head">
          <div>
            <p className="fleet-block-title">Block 3 · Certification coverage · {scopeLabel}</p>
            <p className="fleet-block-desc fleet-block-desc-wide">
              Denominator: FieldSpecialist who drew at least one completed order in the period. The rostered-idle count sits beside every
              percentage so a rising share can be read against a shrinking base. MPLE (online, mirrored in TrainingAcademy) and offline
              (training_offline, written only by V2-LOG) are two streams that never mix at source and meet only per person; "in
              one stream only" counts people present in exactly one.
            </p>
          </div>
          <BlockActions what="coverage" q={query} onPng={() => png(block3Ref, 'coverage')} />
        </div>
        {coverage.status === 'ok' ? <CoverageTable data={coverage.data} q={query} /> : <StateNote state={coverage} what="certification coverage" />}
        {coverage.status === 'ok' ? (
          <div className="fleet-block-notes">
            {coverage.data.lines.some((l) => l.wire_note) ? (
              <p className="fleet-not-wired">{coverage.data.lines.find((l) => l.wire_note)?.wire_note}</p>
            ) : null}
            <p className="fleet-note-muted">Latest wave per course; is_latest_wave is not used. {coverage.data.validity_note}.</p>
          </div>
        ) : null}
        <PngFooter period={periodLabel} scopeLabel={scopeLabel} asOf={asOfIso} provisional={provisional} filters="denominator: drew in period" />
      </div>

      {/* BELOW THE FOLD — joiner list */}
      <div className="fleet-block fleet-block-sunken">
        <div className="fleet-block-head">
          <div>
            <p className="fleet-block-title">Joiner list · {scopeLabel} · {periodLabel.toLowerCase()}</p>
            <p className="fleet-block-desc">
              One row per joiner by first completed draw in the period, with the HR DOJ shown beside it and labelled. Certified
              reads yes only with a completion date strictly before the first completed order.
            </p>
          </div>
          <div className="fleet-export-side">
            <button
              type="button"
              className="fleet-export-btn"
              onClick={() => {
                setExportDenied(null)
                downloadJoinerListCsv(query).catch((e: unknown) => {
                  if (e instanceof DeniedError) setExportDenied(e.detail)
                  else setExportDenied(String((e as Error)?.message ?? e))
                })
              }}
            >
              <span aria-hidden="true">🔒</span>
              Export joiner list (access-logged · training lead and above)
            </button>
            <p className="fleet-export-note">
              Distinct from the block exports: this file carries names and employee ids, so every export is written to the
              access log.
            </p>
          </div>
        </div>

        {exportDenied ? (
          <div className="fleet-banner" role="alert">
            <span className="fleet-banner-glyph" aria-hidden="true">!</span>
            <div>
              <p className="fleet-banner-title">{exportDenied}</p>
              <p className="fleet-banner-body">
                Your current role: {shell?.identity?.role_label ?? 'viewer'}. The table below stays readable; only the export is
                blocked.
              </p>
            </div>
          </div>
        ) : null}

        {joinerList.status === 'ok' ? <JoinerListTable data={joinerList.data} /> : <StateNote state={joinerList} what="the joiner list" />}
        {joinerList.status === 'ok' ? <p className="fleet-block-foot">{joinerList.data.source_note}</p> : null}
      </div>

      {/* age-cohort split */}
      <div className="fleet-block" ref={ageRef}>
        <div className="fleet-block-head">
          <div>
            <p className="fleet-block-title">
              Age-cohort split of the active fleet <small>tab S7</small>
            </p>
            <p className="fleet-block-desc">
              Active FieldSpecialist by the age segment of the patients they drew, at the active scope. An FieldSpecialist can appear in more than
              one segment, so segment counts do not sum to the active fleet; the note is part of the table, not a footnote.
            </p>
          </div>
          <BlockActions what="age_cohort" q={query} onPng={() => png(ageRef, 'age-cohort')} />
        </div>
        {ageCohort.status === 'ok' ? <AgeCohortTable data={ageCohort.data} q={query} /> : <StateNote state={ageCohort} what="the age-cohort split" />}
        <PngFooter period={periodLabel} scopeLabel={scopeLabel} asOf={asOfIso} provisional={provisional} filters="completed orders only" />
      </div>

      {/* definitions */}
      <div className="fleet-defs" id="fleet-definitions">
        <button type="button" className="fleet-defs-toggle" onClick={() => setDefsOpen((v) => !v)}>
          <span>Definitions</span>
          <span>{defsOpen ? 'Hide' : 'Show'}</span>
        </button>
        {defsOpen ? <Definitions testExcluded={testExcluded} /> : null}
      </div>
    </section>
  )
}

function buildSlots(
  periodLabel: string,
  scopeLabel: string,
  active: FetchState<FleetActiveResponse>,
  joiners: FetchState<FleetJoinersResponse>,
  coverage: FetchState<FleetCoverageResponse>,
  testExcluded: { specialist: number | null; hubs: number | null },
): FleetSentenceSlots {
  const a = active.status === 'ok' ? active.data : null
  const j = joiners.status === 'ok' ? joiners.data : null
  const c = coverage.status === 'ok' ? coverage.data : null
  const ch = (rows: readonly { channel: string }[] | undefined, channel: string, key: string): number | null => {
    const row = rows?.find((r) => r.channel === channel)
    return row ? (((row as unknown as Record<string, unknown>)[key] as number | null) ?? null) : null
  }
  const refresher = c?.lines.find((l) => l.line_code === 'post_induction_refresher' && l.collection_mode === null)
  return {
    period_label: periodLabel,
    scope_label: scopeLabel.toLowerCase(),
    drew_n: a?.total_active_n ?? null,
    at_home_n: ch(a?.rows, 'at_home', 'active_n'),
    occ_n: ch(a?.rows, 'occ', 'active_n'),
    not_yet_split_n: ch(a?.rows, 'not_yet_split', 'active_n'),
    rostered_idle_n: a?.rostered_idle_n ?? null,
    joiners_n: j?.total_n ?? null,
    joiners_at_home_n: ch(j?.rows, 'at_home', 'joiners_n'),
    joiners_occ_n: ch(j?.rows, 'occ', 'joiners_n'),
    joiners_e_clinic_n: ch(j?.rows, 'e_clinic', 'joiners_n'),
    certified_before_first_draw_n: j?.certified_before_first_draw.n ?? null,
    certified_before_first_draw_of: j?.certified_before_first_draw.of ?? null,
    refresher_certified_pct: refresher?.certified_mple_pct ?? null,
    test_excluded_specialists: testExcluded.specialist,
    test_excluded_hubs: testExcluded.hubs,
  }
}

// --------------------------------------------------------------------------- #
// tables                                                                        #
// --------------------------------------------------------------------------- #

function ActiveTable({ data, q, periodLabel }: { data: FleetActiveResponse; q: FleetQuery; periodLabel: string }): React.JSX.Element {
  const cur = data.series.length ? data.series[data.series.length - 1].period : q.period
  const lines: {
    key: string
    label: string
    value: string
    note: string
    bold?: boolean
    inset?: boolean
    pick: ((s: FleetSeriesPoint) => number | null) | null
    drill: string | null
    n: number | null
  }[] = []
  lines.push({
    key: 'total',
    label: 'Active fleet, total',
    value: String(data.total_active_n),
    note: '"Managed by Training" adds nothing.',
    bold: true,
    pick: (s) => s.total_n,
    drill: fleetActiveRowsHref({ ...q, channel: null }),
    n: data.total_active_n,
  })
  for (const row of data.rows) {
    const notYetSplit = row.split_state === 'channel_not_yet_split'
    lines.push({
      key: row.channel,
      label: CHANNEL_LABEL[row.channel],
      value: formatChannelCell(row),
      note: notYetSplit
        ? 'five-bucket extension not landed'
        : row.channel === 'occ'
          ? 'Includes e-Clinic orders until the split lands, so this is an upper bound.'
          : row.channel === 'at_home'
            ? 'Winning mode: most draws, ties ServiceHub > e-Clinic > At-Home.'
            : 'Draws whose channel resolves to no bucket yet.',
      inset: notYetSplit,
      pick: notYetSplit
        ? null
        : row.channel === 'at_home'
          ? (s) => s.at_home_n
          : row.channel === 'occ'
            ? (s) => s.occ_n
            : row.channel === 'e_clinic'
              ? (s) => s.e_clinic_n
              : (s) => s.not_yet_split_n,
      drill: notYetSplit || row.active_n === null ? null : fleetActiveRowsHref({ ...q, channel: row.channel }),
      n: row.active_n,
    })
  }
  lines.push({
    key: 'idle',
    label: 'On roster, no draws this period',
    value: String(data.rostered_idle_n),
    note: 'Rostered, zero completed orders. Always shown, never omitted.',
    bold: true,
    pick: null,
    drill: null,
    n: data.rostered_idle_n,
  })
  return (
    <div className="fleet-scroll">
      <table className="fleet-table">
        <thead>
          <tr>
            <th>Line</th>
            <th className="num">
              <span className="fleet-th">
                {periodLabel} {data.period.provisional ? <a href={defHref()}>provisional</a> : null}
              </span>
            </th>
            <th>Last 8 {data.period.type === 'iso_week' ? 'weeks' : 'months'}</th>
            <th>Rows</th>
            <th>Note</th>
          </tr>
        </thead>
        <tbody>
          {lines.map((l, i) => (
            <tr key={l.key} className={i % 2 ? 'alt' : undefined}>
              <td className={l.bold ? 'bold' : 'head'}>{l.label}</td>
              <td className={`num${l.inset ? ' inset faint' : l.bold ? ' bold' : ''}`}>
                {l.drill ? <a href={l.drill} aria-label={`${l.label}: ${l.value} FieldSpecialist`}>{l.value}</a> : l.value}
              </td>
              <td>
                <span className="fleet-series">
                  {l.pick ? <Spark series={data.series} cur={cur} pick={l.pick} /> : <span className="fleet-spark-empty" aria-hidden="true" />}
                  <span className="fleet-series-note">{l.pick ? '' : l.inset ? 'not split' : 'no series'}</span>
                </span>
              </td>
              <td>
                {l.drill ? <a href={l.drill}>{rowsLabel(l.n)}</a> : <BlockedRows>{rowsLabel(l.n)}</BlockedRows>}
              </td>
              <td className="muted">{l.note}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function JoinersTable({ data }: { data: FleetJoinersResponse; q: FleetQuery }): React.JSX.Element {
  const cell = (channel: string) => {
    const row = data.rows.find((r) => r.channel === channel)
    if (!row) return DASH
    return formatChannelCell({ channel: row.channel, split_state: row.split_state, active_n: row.joiners_n })
  }
  const cb = data.certified_before_first_draw
  return (
    <div className="fleet-scroll">
      <table className="fleet-table">
        <thead>
          <tr>
            <th className="num"><span className="fleet-th">Total joiners <a href={defHref()}>def</a></span></th>
            <th className="num"><span className="fleet-th">At-Home <a href={defHref()}>def</a></span></th>
            <th className="num"><span className="fleet-th">ServiceHub <a href={defHref()}>def</a></span></th>
            <th className="num"><span className="fleet-th">e-Clinic <a href={defHref()}>def</a></span></th>
            <th className="num"><span className="fleet-th">Certified before first draw <a href={defHref()}>def</a></span></th>
            <th><span className="fleet-th">Certification stream <a href={defHref()}>def</a></span></th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td className="num bold">{data.total_n}</td>
            <td className="num">{cell('at_home')}</td>
            <td className="num">{cell('occ')}</td>
            <td className={`num${cell('e_clinic') === 'channel not yet split' ? ' inset faint' : ''}`}>{cell('e_clinic')}</td>
            <td className="num">{cb.n === null ? DASH : `${cb.n} of ${fmtN(cb.of)}`}</td>
            <td>MPLE and offline reported separately</td>
          </tr>
          <tr>
            <td className="num"><BlockedRows>{rowsLabel(data.total_n)}</BlockedRows></td>
            <td className="num"><BlockedRows>→ rows</BlockedRows></td>
            <td className="num"><BlockedRows>→ rows</BlockedRows></td>
            <td className="num"><BlockedRows>→ rows</BlockedRows></td>
            <td className="num"><BlockedRows>→ {fmtN(cb.n)} of {fmtN(cb.of)} rows</BlockedRows></td>
            <td />
          </tr>
        </tbody>
      </table>
    </div>
  )
}

function CoverageTable({ data, q }: { data: FleetCoverageResponse; q: FleetQuery }): React.JSX.Element {
  const rows: { line: CoverageLine; head: boolean; label: string; split: string; indent: boolean }[] = []
  for (const line of data.lines) {
    const head = line.collection_mode === null
    rows.push({
      line,
      head,
      label: head ? `${COVERAGE_LINE_LABEL[line.line_code]}${line.line_code === 'post_induction_refresher' ? '' : ' cohort (weekly)'}` : COVERAGE_LINE_LABEL[line.line_code],
      split: head ? (line.line_code === 'post_induction_refresher' ? 'all channels' : DASH) : line.collection_mode === 'at_home' ? 'At-Home' : 'ServiceHub',
      indent: !head,
    })
  }
  return (
    <div className="fleet-scroll">
      <table className="fleet-table">
        <thead>
          <tr>
            <th><span className="fleet-th">Line <a href={defHref()}>def</a></span></th>
            <th><span className="fleet-th">Split <a href={defHref()}>def</a></span></th>
            <th className="num"><span className="fleet-th">Certified (MPLE) <a href={defHref()}>def</a></span></th>
            <th className="num"><span className="fleet-th">Certified (offline, V2-LOG) <a href={defHref()}>def</a></span></th>
            <th className="num"><span className="fleet-th">In one stream only <a href={defHref()}>def</a></span></th>
            <th className="num"><span className="fleet-th">Denominator: drew in period <a href={defHref()}>def</a></span></th>
            <th className="num"><span className="fleet-th">Rostered, no draws <a href={defHref()}>def</a></span></th>
            <th>Rows</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={`${r.line.line_code}-${r.line.collection_mode ?? 'all'}`} className={r.head ? 'headrow' : i % 2 ? 'alt' : undefined}>
              <td className={`${r.head ? 'head' : ''}${r.indent ? ' indent' : ''}`}>{r.label}</td>
              <td className={r.split === DASH ? 'faint' : ''}>{r.split}</td>
              <td className={`num${r.line.certified_mple_pct === null ? ' faint' : ''}`}>
                {fmtPct(r.line.certified_mple_pct)}
                {r.line.certified_mple_num !== null ? ` (${r.line.certified_mple_num}/${fmtN(r.line.certified_mple_den)})` : ''}
              </td>
              <td className={`num${r.line.certified_offline_pct === null ? ' faint' : ''}`}>
                {fmtPct(r.line.certified_offline_pct)}
                {r.line.certified_offline_num !== null ? ` (${r.line.certified_offline_num}/${fmtN(r.line.certified_offline_den)})` : ''}
              </td>
              <td className={`num${r.line.in_one_stream_only_n === null ? ' faint' : ''}`}>{fmtN(r.line.in_one_stream_only_n)}</td>
              <td className="num">{r.line.drew_in_period_n}</td>
              <td className="num">{r.line.rostered_idle_n}</td>
              <td>
                <span className="fleet-links">
                  {(['mple', 'offline'] as const).map(stream => (
                    <span key={stream}>
                      {(['numerator', 'denominator'] as const).map(side => {
                        const n = r.line[`certified_${stream}_${side === 'numerator' ? 'num' : 'den'}`]
                        const label = `→ ${stream === 'mple' ? 'MPLE' : 'Offline'} ${side} rows (${fmtN(n)})`
                        return n === null ? <span key={side} aria-disabled="true" title={r.line.wire_note ?? 'Certification source unavailable'}>{label} </span> : (
                          <a key={side} href={fleetCoverageRowsHref({ ...q, line: r.line.line_code, collectionMode: r.line.collection_mode, stream, side })}>{label} </a>
                        )
                      })}
                    </span>
                  ))}
                </span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function JoinerListTable({ data }: { data: JoinerListResponse }): React.JSX.Element {
  if (data.rows.length === 0) {
    return (
      <div className="fleet-empty">
        No joiners by first completed draw in this period at this scope. The cohort comes from the fact table; the HR DOJ column
        would come from people.employee.date_of_joining.
      </div>
    )
  }
  return (
    <div className="fleet-scroll">
      <table className="fleet-table">
        <thead>
          <tr>
            <th>Name</th>
            <th>Emp id</th>
            <th>HR DOJ</th>
            <th>First draw</th>
            <th>Channel</th>
            <th>Hub</th>
            <th>City</th>
            <th>Certified (yes/no, date)</th>
          </tr>
        </thead>
        <tbody>
          {data.rows.map((r, i) => (
            <tr key={r.specialist_id} className={i % 2 ? 'alt' : undefined}>
              <td>{r.name ?? DASH}</td>
              <td className="fleet-mono">{r.emp_id ?? DASH}</td>
              <td>{fmtDate(r.hr_doaj)}</td>
              <td>{fmtDate(r.first_draw_on)}</td>
              <td>{CHANNEL_LABEL[r.channel] ?? r.channel}</td>
              <td>{r.hub ?? DASH}</td>
              <td>{r.city ?? DASH}</td>
              <td>
                {r.certified}
                {r.certified_on ? `, ${fmtDate(r.certified_on)} (${r.stream ?? DASH})` : ''}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function AgeCohortTable({ data }: { data: FleetAgeCohortResponse; q: FleetQuery }): React.JSX.Element {
  return (
    <div className="fleet-scroll">
      <table className="fleet-table">
        <thead>
          <tr>
            <th>Age segment</th>
            <th className="num">Active FieldSpecialist</th>
            <th className="num">Completed orders</th>
            <th className="num">Share of active fleet</th>
            <th>Rows</th>
          </tr>
        </thead>
        <tbody>
          {data.rows.map((r, i) => (
            <tr key={r.cohort} className={i % 2 ? 'alt' : undefined}>
              <td className="head">{AGE_SEGMENT_LABEL[r.cohort]}</td>
              <td className="num">{r.active_n}</td>
              <td className="num">{r.orders_n}</td>
              <td className="num">{fmtPct(r.share_pct)}</td>
              <td>
                <BlockedRows>{rowsLabel(r.active_n)}</BlockedRows>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Definitions({ testExcluded }: { testExcluded: { specialist: number | null; hubs: number | null } }): React.JSX.Element {
  const defs: [string, string][] = [
    [
      'Active',
      'Drew at least one completed order in the period: the previous calendar period on weekly and monthly views. Scheduler IS_ACTIVE and Darwinbox status are never the denominator. "Managed by Training" adds nothing: the active-fleet line is the whole active fleet.',
    ],
    [
      'On roster, no draws this period',
      'Rostered FieldSpecialist with zero completed orders in the period. Shown as an explicit row, never omitted and never folded into the active count.',
    ],
    [
      'Certified before first draw',
      "A certification completed strictly before the joiner's first completed order. Counted per person, with its stream named.",
    ],
    [
      'Certified (MPLE) and certified (offline, V2-LOG)',
      'Two streams that never mix at source and meet only per person. MPLE is the online course, mirrored in TrainingAcademy; offline is training_offline, written only by V2-LOG. "In one stream only" counts people present in exactly one of the two. The two shares are never blended into a single certification figure.',
    ],
    [
      'Post-induction refresher validity',
      'Valid until = completed + validity months, derived live at query time rather than stored, so a certification lapses without a nightly job.',
    ],
    [
      'Test entities',
      `Excluded once at the fact table, not by a name pattern on any screen. Currently excluded: ${fmtN(testExcluded.specialist)} FieldSpecialist, ${fmtN(testExcluded.hubs)} hubs.`,
    ],
  ]
  return (
    <div className="fleet-defs-grid">
      {defs.map(([term, body]) => (
        <div key={term}>
          <p className="fleet-def-term">{term}</p>
          <p className="fleet-def-body">{body}</p>
        </div>
      ))}
      <p className="fleet-defs-all">
        <a href="#definitions">Full registry, SQL and reconciliation → V2-DEFS</a>
      </p>
    </div>
  )
}
