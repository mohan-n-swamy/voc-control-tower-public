import { SummaryBullets } from '../../components/SummaryBullets'
import { summaryPoints } from '../../lib/summary'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
// C1 — route #report: the weekly and monthly report (spec 217 V2-REPORT).
// Translation of specs/217-specialist-360-v2/design/V2-REPORT.html (vendored auteur
// pack, sibling tree — design-gate: ignore). Rebuild of the S9 dashboard on
// Golden Flow's control set: period type · dimension · value · since/until
// (RF-18: snapped to whole periods, floor 1 Jan 2026) · scope, AbortController
// fetch, server-side CSV twin + PNG. Mounts inside V2Shell (#report, minRank 0,
// desktop 1440 only — R35/R64).
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  fetchReportSeries,
  fetchReportValues,
  readApiDetail,
  reportCsvUrl,
  REPORT_BASE,
  type ReportDimension,
  type ReportPeriodType,
  type ReportScope,
  type ReportSeriesResponse,
  type ReportValue,
} from '../../api/report'
import { definitionHref } from '../../lib/definitionsLink'
import { downloadElementAsPng, triggerBlobDownload } from '../../lib/export-utils'
import { apiScopeValue, useV2Shell } from '../../lib/v2shell'
import { makeReportDrill } from './reportDrill'
import { composeReportSentence } from './composeReportSentence'
import { CohortsByCity } from './CohortsByCity'
import { DvReschedules, HematomaByCity } from './BelowFoldOps'
import { IncentiveNote, IncentiveView, INCENTIVE_CITY_ONLY_NOTE } from './IncentiveView'
import { PeriodSeriesTable } from './PeriodSeriesTable'
import { TrendChart } from './TrendChart'
import {
  DASH,
  DIMENSIONS,
  dimensionLabel,
  fmtInt,
  formatAsOfIst,
  PERIOD_TYPES,
  periodTypeLabel,
  snapSince,
  snapUntil,
} from './reportHelpers'
import './report.css'

const FLOOR_ISO = '2026-01-01'

type Fetched<T> = { data: T | null; error: string | null; loading: boolean }

const DEFS: [string, string][] = [
  [
    'Orders (active rule)',
    'Completed orders in the period. An FieldSpecialist counts in a period only if they drew at least one completed order in it: never a roster or HR flag. Rostered FieldSpecialist with no draws appear as a greyed "no draws" row, never omitted.',
  ],
  [
    'VPP / 1000',
    'Survey responses selecting one of the worst three Wong-Baker faces, per 1,000 completed orders. Suppressed below 30 orders, reading "n too low".',
  ],
  [
    'VPP (verified complaints) / 1000',
    'The incentive metric: VOC-verified painful-prick complaints per 1,000 completed orders. A different metric from survey VPP and never in the same column header.',
  ],
  ['Surveys and response rate', 'Survey responses received in the period, and their share of completed orders. Every share carries its count.'],
  [
    'Provisional period',
    'The latest period stays provisional until it closes and late surveys land. W1 2026 is partial and flagged for the same reason.',
  ],
  [
    'Test entities',
    'Excluded once at the fact table, not by a name pattern on any screen. The excluded counts come from the fact build’s reconciliation record.',
  ],
]

export function ReportApp(): React.JSX.Element {
  const { shell, scope: shellScope } = useV2Shell()
  const [periodType, setPeriodType] = useState<ReportPeriodType>('iso_week')
  const [dimension, setDimension] = useState<ReportDimension>('city')
  const [dimensionValue, setDimensionValue] = useState<string | null>(null)
  const [since, setSince] = useState<string>(FLOOR_ISO)
  const [until, setUntil] = useState<string | null>(null)
  const [scope, setScope] = useState<ReportScope>('national')

  // Follow the shell's scope (hash ?scope=…) so the rail's ScopeSwitch and this
  // screen's control agree (v2shell.ts owns the vocabulary).
  useEffect(() => {
    if (shellScope) setScope(shellScope)
  }, [shellScope])
  const [selectedMetric, setSelectedMetric] = useState('vpp-per-1000')
  const [defsOpen, setDefsOpen] = useState(false)
  const [exportNote, setExportNote] = useState<string | null>(null)

  // Incentive view is city-scoped (Family E); the control disables other dimensions.
  const effectiveDimension: ReportDimension = periodType === 'incentive' ? 'city' : dimension

  const [main, setMain] = useState<Fetched<ReportSeriesResponse>>({ data: null, error: null, loading: true })
  const [totals, setTotals] = useState<ReportSeriesResponse | null>(null)
  const [citySeries, setCitySeries] = useState<ReportSeriesResponse | null>(null)
  const [tenure, setTenure] = useState<{ data: ReportSeriesResponse | null; error: string | null }>({ data: null, error: null })
  const [values, setValues] = useState<ReportValue[] | null>(null)
  const abortRef = useRef<AbortController | null>(null)

  const baseQuery = useMemo(
    () => ({
      scope,
      period_type: periodType,
      dimension: effectiveDimension,
      dimension_value: dimensionValue,
      since,
      until,
    }),
    [scope, periodType, effectiveDimension, dimensionValue, since, until],
  )

  useEffect(() => {
    abortRef.current?.abort()
    const ctrl = new AbortController()
    abortRef.current = ctrl
    setMain((m) => ({ ...m, loading: true, error: null }))
    const load = async () => {
      try {
        const seriesP = fetchReportSeries(baseQuery, ctrl.signal)
        const totalsP =
          effectiveDimension === 'total' ? seriesP : fetchReportSeries({ ...baseQuery, dimension: 'total', dimension_value: null }, ctrl.signal)
        const cityP =
          effectiveDimension === 'city' && !dimensionValue
            ? seriesP
            : fetchReportSeries({ ...baseQuery, dimension: 'city', dimension_value: null }, ctrl.signal)
        const tenureP = fetchReportSeries({ ...baseQuery, dimension: 'city_tenure', dimension_value: null }, ctrl.signal)
        const valuesP = fetchReportValues({ ...baseQuery, dimension: effectiveDimension }, ctrl.signal)
        totalsP.then((t) => !ctrl.signal.aborted && setTotals(t)).catch(() => !ctrl.signal.aborted && setTotals(null))
        cityP.then((c) => !ctrl.signal.aborted && setCitySeries(c)).catch(() => !ctrl.signal.aborted && setCitySeries(null))
        tenureP
          .then((t) => !ctrl.signal.aborted && setTenure({ data: t, error: null }))
          .catch(() => !ctrl.signal.aborted && setTenure({ data: null, error: 'tenure series unavailable' }))
        valuesP.then((v) => !ctrl.signal.aborted && setValues(v.values)).catch(() => !ctrl.signal.aborted && setValues(null))
        const data = await seriesP
        if (ctrl.signal.aborted) return
        setMain({ data, error: null, loading: false })
      } catch (e) {
        if (ctrl.signal.aborted) return
        // Surface the API's own detail (503 "fact table not built…" / "build run not
        // wired" / 403 scope) verbatim — the honest blocked state, never "no data".
        try {
          const probe = await readApiDetail(`${REPORT_BASE}/series?scope=${scope}&period_type=${periodType}`, ctrl.signal)
          if (ctrl.signal.aborted) return
          setMain({ data: null, error: `${probe.status}: ${probe.detail}`, loading: false })
        } catch {
          if (ctrl.signal.aborted) return
          setMain({ data: null, error: String((e as Error)?.message ?? e), loading: false })
        }
      }
    }
    void load()
    return () => ctrl.abort()
  }, [baseQuery, effectiveDimension, dimensionValue, periodType, scope])

  const data = main.data
  const sentence = totals ? composeReportSentence(totals.sentence_slots) : null
  const asOfLine = formatAsOfIst(data?.as_of ?? totals?.as_of ?? null)
  const scopeLabel = scope === 'national' ? 'National' : scope === 'hubs' ? 'your hubs' : (data?.scope.city_code ?? 'your city')
  const isHmo = scope === 'hubs'
  const isIncentive = periodType === 'incentive'
  const isChannel = effectiveDimension === 'channel'
  const te = data?.test_excluded ?? totals?.test_excluded ?? null

  const onCsv = useCallback(async () => {
    // Server-side CSV twin only (F1/PUB-1) — never assembled from the rendered table.
    setExportNote(null)
    try {
      const url = reportCsvUrl(baseQuery)
      const res = await fetch(url, { credentials: 'same-origin' })
      if (!res.ok) {
        const detail = await readApiDetail(url)
        setExportNote(`CSV export failed — ${detail.status}: ${detail.detail}`)
        return
      }
      const blob = await res.blob()
      const cd = res.headers.get('content-disposition') ?? ''
      const m = /filename="([^"]+)"/.exec(cd)
      triggerBlobDownload(m ? m[1] : `report-${scope}-${periodType}.csv`, blob)
    } catch (error) {
      setExportNote(`CSV export failed: ${String((error as Error)?.message ?? error)}`)
    }
  }, [baseQuery, scope, periodType])

  const onPng = useCallback(async () => {
    const el = document.querySelector<HTMLElement>('[data-report-capture]')
    if (!el) return // STOP — never capture a sibling screen
    await downloadElementAsPng(el, `report-${scope}-${periodType}-${effectiveDimension}`, { asOf: data?.data_as_of ?? null })
  }, [scope, periodType, effectiveDimension, data?.data_as_of])

  const dimDef = DIMENSIONS.find((d) => d.value === effectiveDimension)
  const scopeOptions = shell?.scope.options ?? []

  // INV-1: every "→ N rows" on this screen is a real `#rows/{token}` built by
  // lib/drill.ts. The scope value is the API grammar (national | {city} | hmo:{id}),
  // not the shell's three-word vocabulary.
  const drillScope = apiScopeValue(scope, data?.scope.city_code ?? shell?.scope.city ?? null, shell?.identity.specialist_id ?? null)
  const drill = useMemo(() => makeReportDrill(drillScope, periodType, effectiveDimension), [drillScope, periodType, effectiveDimension])
  const cityDrill = useMemo(() => makeReportDrill(drillScope, periodType, 'city'), [drillScope, periodType])
  const tenureDrill = useMemo(() => makeReportDrill(drillScope, periodType, 'city_tenure'), [drillScope, periodType])
  // The footer link is the whole scope for the latest period, so it carries no
  // dimension filter — a first-row value would be a different, unnamed cut.
  const totalDrill = useMemo(() => makeReportDrill(drillScope, periodType, 'total'), [drillScope, periodType])
  const latestPeriod = data?.periods[0] ?? null
  const footerDrill = latestPeriod
    ? totalDrill(latestPeriod, null, selectedMetric, 'numerator')
    : { blocked: 'no period in this window to open' }

  return (
    <section className="rpt" aria-label="Weekly and monthly report">
      <div className="rpt-head">
        <div className="rpt-head-l">
          <span className="rpt-eyebrow">FieldSpecialist 360</span>
          <span className="rpt-vrule" />
          <span className="rpt-title">Weekly and monthly report</span>
          <span className="rpt-code">V2-REPORT</span>
        </div>
        <div className="rpt-head-r">
          <span className="rpt-asof">Data as of {asOfLine}</span>
          {!main.loading && data?.periods[0]?.provisional ? (
            <span className="rpt-chip-prov">
              {periodType === 'iso_week' ? 'Latest ISO week' : isIncentive ? 'Latest incentive period' : 'Latest month'} provisional
            </span>
          ) : null}
        </div>
      </div>

      <div className="rpt-ctx">
        <span className="rpt-ctx-label">Context</span>
        <span className="rpt-chip">Metric set: 8 metrics, R19 order</span>
        <span className="rpt-chip">Period type: {periodTypeLabel(periodType)}</span>
        <span className="rpt-chip">Dimension: {dimensionLabel(effectiveDimension)}</span>
        <span className="rpt-chip">Scope: {scope === 'hubs' ? 'your hubs' : scope === 'city' ? (data?.scope.city_code ?? 'your city') : 'National · all cities · all hubs'}</span>
        <span className="rpt-chip">Filters: completed orders only, since 1 Jan 2026</span>
        <span className="rpt-chip muted">
          Test entities excluded: {te && te.specialist !== null ? `${fmtInt(te.specialist)} FieldSpecialist, ${fmtInt(te.hubs)} hubs` : `${DASH} (${NEEDS_LIVE_WIRE}: build)`}
        </span>
        <a href={definitionHref('vpp-per-1000')}>metric definitions</a>
      </div>

      <div className="rpt-verdict">
        <div className="rpt-verdict-main">
          <SummaryBullets items={summaryPoints(sentence ?? `${scopeLabel}, ${periodTypeLabel(periodType)}: ${main.error ? 'blocked' : 'loading…'}`)} />
          <p className="rpt-verdict-note">
            Every number in this sentence is a registry slot; an unknowable slot reads as an em dash, never 0. The test-exclusion
            counts come from the fact build&rsquo;s reconciliation record. Narrative sits outside this verdict and never restates a
            figure.
          </p>
        </div>
        <div className="rpt-verdict-side">
          <div>
            <button type="button" className="rpt-btn" onClick={() => void onCsv()} disabled={!data}>
              CSV
            </button>
            <button type="button" className="rpt-btn" onClick={() => void onPng()} disabled={!data}>
              PNG
            </button>
          </div>
          <p>Same computation as the WBR sheet&rsquo;s tabs.</p>
          {exportNote ? <p className="rpt-blocked-p" role="alert">{exportNote}</p> : null}
        </div>
      </div>

      <div className="rpt-controls">
        <div className="rpt-controls-row">
          <div>
            <p className="rpt-ctl-label">Period type</p>
            <div className="rpt-seg" role="group" aria-label="Period type">
              {PERIOD_TYPES.map((p) => (
                <button key={p.value} type="button" className={p.value === periodType ? 'on' : undefined} onClick={() => setPeriodType(p.value)}>
                  {p.label}
                </button>
              ))}
            </div>
          </div>
          <div>
            <p className="rpt-ctl-label">Dimension</p>
            <div className="rpt-seg" role="group" aria-label="Dimension">
              {DIMENSIONS.map((d) => (
                <button
                  key={d.value}
                  type="button"
                  className={d.value === effectiveDimension ? 'on' : undefined}
                  disabled={isIncentive && d.value !== 'city'}
                  title={isIncentive && d.value !== 'city' ? INCENTIVE_CITY_ONLY_NOTE : undefined}
                  onClick={() => {
                    setDimension(d.value)
                    setDimensionValue(null)
                  }}
                >
                  {d.label}
                </button>
              ))}
            </div>
          </div>
          <div>
            <p className="rpt-ctl-label">Value</p>
            <div className="rpt-field">
              <select aria-label="Dimension value" value={dimensionValue ?? ''} onChange={(e) => setDimensionValue(e.target.value || null)}>
                <option value="">{dimDef?.allLabel ?? 'All'}</option>
                {(values ?? [])
                  .filter((v) => v.wire_state === 'live')
                  .map((v) => (
                    <option key={v.value} value={v.value}>
                      {v.label}
                    </option>
                  ))}
              </select>
            </div>
          </div>
          <div>
            <p className="rpt-ctl-label">Since</p>
            <div className="rpt-field">
              <input
                type="date"
                aria-label="Since"
                min={FLOOR_ISO}
                value={since}
                onChange={(e) => e.target.value && setSince(snapSince(e.target.value, periodType))}
              />
            </div>
          </div>
          <div>
            <p className="rpt-ctl-label">Until</p>
            <div className={`rpt-field${until ? '' : ' unset'}`}>
              <input
                type="date"
                aria-label="Until"
                min={FLOOR_ISO}
                value={until ?? ''}
                placeholder="— not set"
                onChange={(e) => setUntil(e.target.value ? snapUntil(e.target.value, periodType) : null)}
              />
            </div>
          </div>
          <div>
            <p className="rpt-ctl-label">Scope</p>
            <div className="rpt-seg" role="group" aria-label="Scope">
              {(scopeOptions.length
                ? scopeOptions
                : [{ value: 'national' as const, label: 'National', disabled_reason: null }]
              ).map((o) => (
                <button
                  key={o.value}
                  type="button"
                  className={o.value === scope ? 'on' : undefined}
                  disabled={o.disabled_reason !== null && o.value !== 'national'}
                  title={o.disabled_reason ?? undefined}
                  onClick={() => setScope(o.value as ReportScope)}
                >
                  {o.label.replace(/^Scope: /, '')}
                </button>
              ))}
            </div>
          </div>
        </div>
        <p className="rpt-controls-note">
          Floor 1 Jan 2026. W1 2026 is partial and flagged. Dates snap to whole {periodTypeLabel(periodType).toLowerCase()}s (no custom
          range).{' '}
          {isIncentive
            ? 'Incentive periods run 21st to 20th and never align to an ISO week; comparisons across the two period types are not published.'
            : 'Scope is a parameter: the computation does not change with it.'}
        </p>
      </div>

      {isHmo ? (
        <div className="rpt-note-hmo">
          <p className="rpt-note-h">Your hubs. Your own number, against the city on the scorecard.</p>
          <p className="rpt-note-p">
            Scope is a parameter: the computation is identical to the National view, only the hub set differs. Rates at hub scope hit
            the 30-order floor more often and read &ldquo;n too low&rdquo; rather than a small-sample number.
          </p>
        </div>
      ) : null}

      {isIncentive ? <IncentiveNote /> : null}

      {isChannel ? (
        <div className="rpt-note-channel">
          <p className="rpt-note-p">
            Channel splits into five buckets: At-Home · ServiceHub · e-Clinic · Camp · Partner. e-Clinic renders &ldquo;channel not yet
            split&rdquo; until the five-bucket extension lands; its orders currently sit inside ServiceHub, so the ServiceHub column is an upper
            bound.
          </p>
        </div>
      ) : null}

      {main.loading ? (
        <div className="rpt-skeleton" role="status" aria-label="Loading report">
          {[100, 84, 62].map((w) => (
            <span key={w} style={{ width: `${w}%` }} />
          ))}
        </div>
      ) : main.error ? (
        <div className="rpt-blocked" role="alert">
          <p className="rpt-blocked-h">Report blocked</p>
          <p className="rpt-blocked-p">{main.error}</p>
          <p className="rpt-blocked-sub">The state above is the API&rsquo;s own detail, verbatim. No fallback source is read.</p>
        </div>
      ) : data ? (
        <>
          <div className="rpt-series">
            <div className="rpt-series-head">
              <p className="rpt-series-title">
                Period series: {periodTypeLabel(periodType)} by {dimensionLabel(effectiveDimension)},{' '}
                {isHmo ? 'your hubs' : scopeLabel}
              </p>
              <p className="rpt-series-sub">Latest first · every cell links to its rows · every header carries its definition</p>
            </div>
            {isIncentive ? (
              <IncentiveView
                data={data}
                channelValues={values}
                selectedMetric={selectedMetric}
                onSelectMetric={setSelectedMetric}
                drill={drill}
              />
            ) : (
              <PeriodSeriesTable
                data={data}
                periodType={periodType}
                dimension={effectiveDimension}
                channelValues={values}
                selectedMetric={selectedMetric}
                onSelectMetric={setSelectedMetric}
                drill={drill}
              />
            )}
            <div className="rpt-series-foot">
              <span>
                Window {data.period.since} → {data.period.until}
                {data.period.clamped_to_floor ? ' (clamped to the 2026 floor)' : ''} · rates below {data.rem5_floor_orders} orders read
                &ldquo;n too low&rdquo;
              </span>
              <span className="rpt-legend-prov">
                <i /> provisional period
              </span>
              {'href' in footerDrill ? (
                <a className="rpt-drill" href={footerDrill.href} title="open the underlying rows">
                  → raw rows for the latest period and the selected metric
                </a>
              ) : (
                <span className="rpt-drill" aria-disabled="true" title={`${NEEDS_LIVE_WIRE}: ${footerDrill.blocked}`}>
                  → raw rows for the latest period and the selected metric
                </span>
              )}
            </div>
          </div>

          <div className="rpt-below">
            <TrendChart periods={totals?.periods ?? []} periodType={periodType} metricId={selectedMetric} scopeLabel={scopeLabel} />
            <HematomaByCity citySeries={citySeries} drill={cityDrill} />
            <DvReschedules periodType={periodType} />
            <CohortsByCity tenureSeries={tenure.data} tenureError={tenure.error} drill={tenureDrill} />
          </div>
        </>
      ) : null}

      <div className="rpt-defs">
        <button type="button" className="rpt-defs-toggle" onClick={() => setDefsOpen((v) => !v)} aria-expanded={defsOpen}>
          <span>Definitions</span>
          <span>{defsOpen ? 'Hide' : 'Show'}</span>
        </button>
        {defsOpen ? (
          <div className="rpt-defs-grid">
            {DEFS.map(([term, body]) => (
              <div key={term}>
                <p className="rpt-def-term">{term}</p>
                <p className="rpt-def-body">{body}</p>
              </div>
            ))}
            <p>
              <a href="#definitions">Full registry, SQL and reconciliation → V2-DEFS</a>
            </p>
          </div>
        ) : null}
      </div>
    </section>
  )
}

export default ReportApp
