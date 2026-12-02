import { fmtIST, istDateKey } from '../../lib/time'
import { SummaryBullets } from '../../components/SummaryBullets'
import { summaryPoints } from '../../lib/summary'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
// ExitEvidenceApp.tsx — V2-EXIT (spec 217): exit evidence, the restricted mode of
// the FieldSpecialist record. Route #specialist:{id}:exit — no rail entry; the only way in is
// the explicit second action on the record (JOBS D.10). Desktop 1440 only.
//
// Faithful translation of the vendored auteur pack
// specs/217-specialist-360-v2/design/V2-EXIT.html: state 1 entry gate, state 2 supported,
// state 2a download purpose, state 3 not tried, state 4 too early. Copy is the
// mock's copy; every number is a wire slot, an honest absence, or "n too low".
// design-gate: ignore — the pack is vendored under specs/217-specialist-360-v2/design/.
//
// R49 (LOCKED): the server answers 423 on every route until HR signs off. This
// screen renders that sentence and nothing else when it does.
//
// Writes from this screen: POST …/open (access log with purpose) and
// POST …/outcome (append-only). Nothing else. No note field, no list, no
// next/previous, no score, no recommendation, no flag on the person.
import { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { useSpecialistTheme } from '../../lib/specialistTheme'
import {
  downloadExitCsv,
  fetchExitEvidence,
  fetchExitTrend,
  openExit,
  recordOutcome,
  type ExitEvidenceResponse,
  type InterventionRow,
  type OpenResponse,
  type Outcome,
  type PeerRow,
  type Purpose,
  type ReassignSegment,
  type Trend,
} from '../../api/exitEvidence'
import { AuthExpiredError, ApiPostError } from '../../api/client'
import { downloadElementAsPng } from '../../lib/export-utils'
import {
  DASH,
  INTERVENTION_STATE_ALIAS,
  OUTCOME_STATE_ALIAS,
  PURPOSES,
  R49_CAPTION,
  REASSIGN_OPTIONS,
  SEGMENT_LABEL,
  composeTriedSentence,
  describeOutcome,
  fmtDate,
  fmtDateTime,
  fmtMonth,
  fmtN,
  fmtPct,
  isForbiddenError,
  isLockedError,
  per1000ToPct,
  pngFilename,
  validateOutcomeDraft,
  type OutcomeDraft,
} from './exitHelpers'
import './exit.css'

const LOGO = `${import.meta.env.BASE_URL}assets/logo-horizontal-colour.png`

type Phase = 'gate' | 'opening' | 'loading' | 'ready' | 'locked' | 'denied' | 'error'

interface Props {
  specialistId: number
}

const ExitThemeContext = createContext<ReturnType<typeof useSpecialistTheme> | null>(null)

export default function ExitEvidenceApp(props: Props): React.JSX.Element {
  const theme = useSpecialistTheme()
  return <ExitThemeContext.Provider value={theme}>
    <div className="v2-shell exit-theme" data-theme={theme[0]}>
      <ExitEvidenceContent {...props} />
    </div>
  </ExitThemeContext.Provider>
}

function ExitThemeButton() {
  const [theme, toggleTheme] = useContext(ExitThemeContext)!
  return <button type="button" className="exit-btn exit-theme-toggle" onClick={toggleTheme} aria-label="Dark theme" aria-pressed={theme === 'dark'}>
    {theme === 'dark' ? 'Light theme' : 'Dark theme'}
  </button>
}

function ExitEvidenceContent({ specialistId }: Props): React.JSX.Element {
  const [phase, setPhase] = useState<Phase>('gate')
  const [purpose, setPurpose] = useState<Purpose | ''>('')
  const [opened, setOpened] = useState<OpenResponse | null>(null)
  const [data, setData] = useState<ExitEvidenceResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [trendWindow, setTrendWindow] = useState<'8w' | '6m'>('6m')
  const [trend, setTrend] = useState<Trend | null>(null)

  async function open() {
    if (!purpose) return
    setPhase('opening')
    setError(null)
    try {
      const r = await openExit(specialistId, purpose)
      setOpened(r)
      setPhase('loading')
      const d = await fetchExitEvidence(specialistId, r.access_id, trendWindow)
      setData(d)
      setTrend(d.trend)
      setPhase('ready')
    } catch (e) {
      if (isLockedError(e)) { setPhase('locked'); return }
      if (isForbiddenError(e) || e instanceof AuthExpiredError) {
        setError(e instanceof ApiPostError ? e.message : 'Exit evidence is available to city heads and above.')
        setPhase('denied')
        return
      }
      setError((e as Error)?.message ?? String(e))
      setPhase(opened ? 'error' : 'gate')
    }
  }

  async function reload() {
    if (!opened) return
    setPhase('loading')
    try {
      const d = await fetchExitEvidence(specialistId, opened.access_id, trendWindow)
      setData(d)
      setTrend(d.trend)
      setPhase('ready')
    } catch (e) {
      setError((e as Error)?.message ?? String(e))
      setPhase('error')
    }
  }

  useEffect(() => {
    if (!opened || !data) return
    if (trend?.window === trendWindow) return
    let alive = true
    fetchExitTrend(specialistId, opened.access_id, trendWindow)
      .then(r => { if (alive) setTrend(r.trend) })
      .catch(() => { /* the composite trend stays on screen; the toggle simply does not advance */ })
    return () => { alive = false }
  }, [trendWindow, opened, data, specialistId, trend?.window])

  if (phase === 'locked') return <LockedPage specialistId={specialistId} />
  if (phase === 'denied') return <DeniedPage message={error} />

  if (phase === 'gate' || phase === 'opening') {
    return (
      <div className="exit-root">
        <div className="exit-page">
          <div className="exit-dimmed" aria-hidden="true">
            <header className="exit-topbar">
              <div className="exit-crumbs">
                <img src={LOGO} alt="Northstar Operations" />
                <span className="app">FieldSpecialist 360</span>
              </div>
              <div className="exit-signed">Signed in as <strong>City head or above</strong></div>
            </header>
            <div className="exit-skel-body">
              <div className="t">FieldSpecialist record · {DASH}</div>
              <div className="exit-skel" style={{ height: 120 }} />
              <div className="exit-skel" style={{ height: 200 }} />
              <div className="exit-skel" style={{ height: 260 }} />
            </div>
          </div>
          <div className="exit-scrim">
            <div role="dialog" aria-modal="true" aria-labelledby="exit-gate-title" className="exit-dialog">
              <div className="exit-gate-heading"><div className="exit-overline">Restricted view</div><ExitThemeButton /></div>
              <h2 id="exit-gate-title">Open exit evidence for FieldSpecialist {specialistId}. Purpose:</h2>
              <div className="exit-dialog-options">
                {PURPOSES.map(p => (
                  <label key={p.value} className="exit-opt">
                    <input
                      type="radio"
                      name="entry-purpose"
                      value={p.value}
                      checked={purpose === p.value}
                      onChange={() => setPurpose(p.value)}
                    />
                    <span>{p.label}</span>
                  </label>
                ))}
              </div>
              <p className="gate-note">
                This view is access-logged: your name, this record, the purpose and the time are recorded and reviewed monthly. Available to city heads and above.
              </p>
              <p className="r49-caption">{R49_CAPTION}</p>
              {error && <div className="err" role="alert">{error}</div>}
              <div className="exit-dialog-actions">
                <button type="button" className="exit-btn exit-btn--tall" onClick={() => history.back()}>Cancel</button>
                <button
                  type="button"
                  className="exit-btn exit-btn--primary exit-btn--tall"
                  disabled={!purpose || phase === 'opening'}
                  onClick={open}
                >
                  {phase === 'opening' ? 'Opening…' : 'Open'}
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    )
  }

  if (phase === 'loading' || !data || !opened) {
    return (
      <div className="exit-root">
        <div className="exit-page">
          <TopBar specialistName={null} accessId={opened?.access_id ?? null} viewer={opened?.viewer_email ?? null} />
          <div className="exit-state-page" aria-busy="true">
            <div className="t">Loading exit evidence…</div>
            <p>Access log #{opened?.access_id ?? DASH} is written. The evidence returns only after that row exists.</p>
          </div>
        </div>
      </div>
    )
  }

  if (phase === 'error') {
    return (
      <div className="exit-root">
        <div className="exit-page">
          <TopBar specialistName={data.specialist.name} accessId={opened.access_id} viewer={opened.viewer_email} />
          <div className="exit-state-page">
            <div className="t">The evidence could not be read</div>
            <p>{error}</p>
            <div><button type="button" className="exit-btn" onClick={reload}>Retry</button></div>
          </div>
        </div>
      </div>
    )
  }

  return (
    <EvidencePage
      specialistId={specialistId}
      opened={opened}
      data={data}
      trend={trend ?? data.trend}
      trendWindow={trendWindow}
      onTrendWindow={setTrendWindow}
      onOutcomeRecorded={reload}
    />
  )
}

// ── Top bar ────────────────────────────────────────────────────────────────

function TopBar({ specialistName, accessId, viewer }: { specialistName: string | null; accessId: number | null; viewer: string | null }) {
  return (
    <header className="exit-topbar">
      <div className="exit-crumbs">
        <img src={LOGO} alt="Northstar Operations" />
        <span className="app">FieldSpecialist 360</span>
        <span className="sep">/</span>
        <span className="crumb">FieldSpecialist record</span>
        <span className="sep">/</span>
        <span className="here">Exit evidence{specialistName ? ` · ${specialistName}` : ''}</span>
      </div>
      <div className="exit-topbar-right">
        <ExitThemeButton />
        <span className="exit-pill-restricted">Restricted · access-logged</span>
        <span className="exit-mono">log #{accessId ?? DASH}</span>
        <span className="exit-viewer">{viewer ?? DASH}</span>
      </div>
    </header>
  )
}

function DeployGate() {
  return (
    <div className="exit-deploy-gate" role="note">
      <div>
        <div className="t">Deploy gate</div>
        <div className="m">{R49_CAPTION}</div>
      </div>
    </div>
  )
}

function LockedPage({ specialistId }: { specialistId: number }) {
  return (
    <div className="exit-root">
      <div className="exit-page">
        <TopBar specialistName={null} accessId={null} viewer={null} />
        <div className="exit-state-page">
          <div className="t">Exit evidence for FieldSpecialist {specialistId} is not reachable yet</div>
          <DeployGate />
          <div><button type="button" className="exit-btn" onClick={() => history.back()}>Back to the FieldSpecialist record</button></div>
        </div>
      </div>
    </div>
  )
}

function DeniedPage({ message }: { message: string | null }) {
  return (
    <div className="exit-root">
      <div className="exit-page">
        <TopBar specialistName={null} accessId={null} viewer={null} />
        <div className="exit-state-page">
          <div className="t">Restricted view</div>
          <p>{message ?? 'Exit evidence is available to city heads and above.'}</p>
          <div><button type="button" className="exit-btn" onClick={() => history.back()}>Back to the FieldSpecialist record</button></div>
        </div>
      </div>
    </div>
  )
}

// ── Evidence page (states 2 · 3 · 4) ───────────────────────────────────────

interface PageProps {
  specialistId: number
  opened: OpenResponse
  data: ExitEvidenceResponse
  trend: Trend
  trendWindow: '8w' | '6m'
  onTrendWindow: (w: '8w' | '6m') => void
  onOutcomeRecorded: () => void
}

function EvidencePage({ specialistId, opened, data, trend, trendWindow, onTrendWindow, onOutcomeRecorded }: PageProps) {
  const rootRef = useRef<HTMLDivElement>(null)
  const [download, setDownload] = useState<'csv' | 'png' | null>(null)
  const name = data.specialist.name ?? DASH
  const sentence = composeTriedSentence(data.tried.state, data.sentence_slots)
  const period = `${data.period.since}..${data.period.until}`
  const purposeLabel = PURPOSES.find(p => p.value === opened.purpose)?.label ?? opened.purpose
  const asOfText = data.as_of ? fmtDateTime(data.as_of) : DASH
  const te = data.test_excluded

  return (
    <div className="exit-root">
      <div className="exit-page" ref={rootRef}>
        <TopBar specialistName={name} accessId={opened.access_id} viewer={opened.viewer_email} />

        <div className="exit-floorbar">
          <div className="exit-floorbar-left">
            <span>Scope <strong>this FieldSpecialist only · {data.specialist.city ?? DASH} · {data.specialist.hub ?? DASH}</strong></span>
            <span className="exit-vsep" />
            <span>Period <strong>{fmtDate(data.period.since)} to {fmtDate(data.period.until)} (rolling {data.period.days} days)</strong></span>
            <span className="exit-vsep" />
            <span>Filters <strong>this FieldSpecialist only</strong></span>
            <span className="exit-vsep" />
            <span>Data as of <strong>{asOfText}</strong></span>
            {data.provisional && <span className="exit-badge-provisional">Latest period provisional</span>}
          </div>
          <div className="exit-actions">
            <button type="button" className="exit-btn" onClick={() => setDownload('csv')}>CSV</button>
            <button type="button" className="exit-btn" onClick={() => setDownload('png')}>PNG</button>
          </div>
        </div>

        <div className="exit-body">
          <div className="exit-head">
            <div className="exit-head-left">
              <div className="exit-overline">FieldSpecialist record · exit evidence</div>
              <div className="exit-title-row">
                <h1>{name}</h1>
                <span className="exit-mono">specialist_id {specialistId}</span>
              </div>
              <div className="exit-head-sub">
                Hub {data.specialist.hub ?? DASH} · tenure {data.specialist.tenure_months != null ? `${data.specialist.tenure_months} months` : DASH} · active in window: drew at least one completed order in the last {data.period.days} days
              </div>
            </div>
            <div className="exit-head-right">
              Opened for purpose <strong>{purposeLabel}</strong><br />
              Access log <code>#{opened.access_id}</code> · reviewed monthly
            </div>
          </div>

          <div className="exit-verdict">
            <div className="exit-overline">Verdict</div>
            <div className="exit-verdict-stack">
              <SummaryBullets className="summary-bullets--inverse" items={[
                ...summaryPoints(sentence),
                ...(data.tried.state === 'supported' ? [
                  `Rates over ${data.period.days} days: ${DASH}% VPP (n ${DASH}) · ${DASH}% MPP (n ${DASH}) · ${DASH}% hematoma (n ${DASH})`,
                  `Against a same-hub comparator of ${DASH}%`,
                  `On ${fmtN(data.below_fold.exposure.completed_orders)} completed orders, of which ${data.below_fold.exposure.pediatric_share != null ? `${data.below_fold.exposure.pediatric_share}%` : DASH} pediatric`,
                  `${fmtN(data.tried.intervention_count)} interventions, ${fmtN(data.tried.completed_orders_since)} completed orders since the last, ${fmtN(data.tried.weeks_since)} weeks`,
                ] : []),
              ]} />
            </div>
            <div className="exit-verdict-foot">
              {data.tried.state === 'supported' && <span>Every {DASH} means source data is unavailable and the value is unknown, not zero.</span>}
              {data.tried.state === 'too_early' && <span>The intervention date, orders since and earliest supported date come from the record. A {DASH} means the value is unknown, not zero.</span>}
              <span>Narrative (DeepSeek): {NEEDS_LIVE_WIRE}. Narrative sits below the verdict and never writes or restates a figure.</span>
            </div>
          </div>

          <InterventionHistory rows={data.interventions} state={data.tried.state} />

          <TrendChart trend={trend} name={name} window={trendWindow} onWindow={onTrendWindow} testExcluded={te} asOf={asOfText} />

          <DvPair pair={data.dv_pair} />

          <PeerRows peers={data.peers} />

          <div className="exit-fold"><span /><span className="lbl">Fold</span><span /></div>

          <BelowFold data={data} />

          <div className="exit-card">
            <div className="exit-card-head">
              <h2>7 · Raw rows</h2>
              <span className="note">Every count and rate above opens here, numerator and denominator separately.</span>
            </div>
            <div className="exit-raw">
              <code>{`select request_id, e_date, is_paediatric, is_geriatric, is_dv_flagged, is_painful, is_mpp, is_hematoma\nfrom specialist_wbr.order_fact where specialist_id = ${specialistId} and e_date between '${data.period.since}' and '${data.period.until}'`}</code>
              <div className="c">{fmtN(data.below_fold.raw_row_count)} rows. The CSV above carries exactly these rows. Test entities excluded at the fact table: {fmtN(te.specialist)} FieldSpecialist, {fmtN(te.hubs)} hubs.</div>
            </div>
          </div>

          <OutcomeSheet specialistId={specialistId} accessId={opened.access_id} outcomes={data.outcomes} onRecorded={onOutcomeRecorded} />

          <details className="exit-disc">
            <summary>Definitions<span>Collapsed by default</span></summary>
            <div className="exit-defs">
              <p><strong>Active.</strong> Drew at least one completed order in the window: 30 days rolling, or the previous calendar period on weekly and monthly views. Never a roster or an HR flag. Rostered FieldSpecialist with no draws appear as a greyed no-draws row.</p>
              <p><strong>Test entities.</strong> Excluded once at the fact table, not by name pattern on any screen. Test entities excluded: {fmtN(te.specialist)} FieldSpecialist, {fmtN(te.hubs)} hubs.</p>
              <p><strong>n too low.</strong> The denominator is below the metric floor, so no rate renders. It does not mean zero events. DV VPP floor: 20 DV completed orders. DV reschedule review floor: 5 DV events.</p>
              <p><strong>{NEEDS_LIVE_WIRE}.</strong> A dashed outline means source data is unavailable. The value is unknown, not zero or empty.</p>
              <p><strong>Training streams.</strong> MPLE is online and mirrored; in-person is logged only by V2-LOG. They never mix at source and meet only per person. Certified (MPLE) and certified (in-person) are separate columns.</p>
              <p><strong>Provisional.</strong> The latest period is still receiving orders and audits. Its figures move.</p>
            </div>
          </details>

          <DeployGate />
        </div>

        <footer className="exit-footer">
          <span className="wm">
            Downloaded by <strong>{opened.viewer_email}</strong> · <code>{fmtIST(Date.now())}</code> timestamp · period {period} · data as of {asOfText} · scoped to this FieldSpecialist only · access log <code>#{opened.access_id}</code>
          </span>
          <span className="exit-actions">
            <button type="button" className="exit-btn" onClick={() => setDownload('csv')}>CSV</button>
            <button type="button" className="exit-btn" onClick={() => setDownload('png')}>PNG</button>
          </span>
        </footer>
      </div>

      {download && (
        <DownloadDialog
          kind={download}
          name={name}
          onCancel={() => setDownload(null)}
          onConfirm={async (p) => {
            const day = istDateKey(new Date().toISOString()) // ist-lint-exempt: non-display — intermediate instant for India-day download filename.
            if (download === 'csv') {
              await downloadExitCsv(specialistId, opened.access_id, p, day)
            } else if (rootRef.current) {
              // Footer strip (name · timestamp · period · as-of · access-log id) is
              // part of the artboard, so the PNG carries the narrowed floor (C9b).
              await downloadElementAsPng(rootRef.current, pngFilename(specialistId, day), { asOf: data.as_of, footer: false })
            }
            setDownload(null)
          }}
        />
      )}
    </div>
  )
}

// ── 1 · Intervention history (FIRST, before any chart) ────────────────────

function InterventionHistory({ rows, state }: { rows: InterventionRow[]; state: 'supported' | 'not_tried' | 'too_early' }) {
  if (rows.length === 0) {
    return (
      <div className="exit-card">
        <div className="exit-card-head"><h2>1 · Intervention history</h2></div>
        <div className="exit-empty">
          <div className="t">No intervention logged</div>
          <p>The before-and-after table renders only once an intervention exists. Log a refresher or a supervised-draw block against this FieldSpecialist in V2-LOG, then return after the window closes. The trainer or the hub lead who runs the intervention owns that entry.</p>
          <div className="c">Interventions logged: 0 · MPLE 0 · in-person 0</div>
        </div>
      </div>
    )
  }
  const mple = rows.filter(r => r.source === 'mple').length
  const inPerson = rows.filter(r => r.source === 'in_person').length
  const active = rows.filter(r => r.state_code === 2320).length
  return (
    <div className="exit-card">
      <div className="exit-card-head">
        <h2>1 · Intervention history</h2>
        <span className="note">
          {state === 'too_early'
            ? 'After-window still open. Rates render once the window closes.'
            : 'Before and after are measured on completed orders in the 30 days each side. Streams never mix: MPLE (online) and in-person are separate.'}
        </span>
      </div>
      <table>
        <thead>
          <tr>
            <th>Date</th>
            <th>Intervention</th>
            <th>Stream</th>
            <th>Metric</th>
            <th className="r">Before (%, n)</th>
            <th className="r">After (%, n)</th>
            <th className="r">Change</th>
            <th className="r">State</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(r => (
            <tr key={r.intervention_id} className={r.state_code === 2320 ? undefined : 'greyed'}>
              <td style={{ whiteSpace: 'nowrap' }}>{fmtMonth(r.occurred_on)}</td>
              <td className="bold">{r.type}</td>
              <td>{streamLabel(r.source)}</td>
              <td><span className="exit-def" title="VPP: vein puncture pain reported on a completed order, as a share of that FieldSpecialist's completed orders in the window.">VPP</span></td>
              <td className="num">{fmtPct(r.before_rate)} (n {fmtN(r.before_n)})</td>
              {r.after_rate == null
                ? <td className="lown">n too low</td>
                : <td className="num">{fmtPct(r.after_rate)} (n {fmtN(r.after_n)})</td>}
              <td className="num">{changeLabel(r)}</td>
              <td className="r cap">{INTERVENTION_STATE_ALIAS[r.state_code] ?? r.state_code}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="exit-card-foot exit-card-foot--wrap">
        <span>Interventions logged: {active} active of {rows.length} total.</span>
        <span>MPLE {mple} · in-person {inPerson}. The two are never blended.</span>
        {state === 'too_early' && <span>The after column stays suppressed until the post-intervention window has enough completed orders. Suppressed means the denominator is short, not that events are zero.</span>}
      </div>
    </div>
  )
}

function streamLabel(source: string): string {
  if (source === 'in_person') return 'In-person'
  if (source === 'mple') return 'MPLE (online)'
  if (source === 'cohort') return 'Cohort wave'
  return source
}

function changeLabel(r: InterventionRow): string {
  if (r.verdict === 'not_enough_data' || r.before_rate == null || r.after_rate == null) return DASH
  const delta = (per1000ToPct(r.after_rate) ?? 0) - (per1000ToPct(r.before_rate) ?? 0)
  const sign = delta > 0 ? '+' : ''
  return `${sign}${delta.toFixed(1)} pp · ${r.verdict}`
}

// ── 2 · Four-series trend ──────────────────────────────────────────────────

const SERIES_LABEL: Record<string, string> = {
  vpp_per_1000_normal: 'VPP % normal',
  vpp_per_1000_pediatric: 'VPP % pediatric',
  vpp_per_1000_geriatric: 'VPP % geriatric',
  dv_vpp_per_1000: 'DV VPP %',
}
const SERIES_COLOR = ['var(--x-chart-1)', 'var(--x-chart-2)', 'var(--x-chart-3)', 'var(--x-chart-4)']

function TrendChart({ trend, name, window, onWindow, testExcluded, asOf }: {
  trend: Trend
  name: string
  window: '8w' | '6m'
  onWindow: (w: '8w' | '6m') => void
  testExcluded: { specialist: number | null; hubs: number | null }
  asOf: string
}) {
  const W = 1000
  const H = 200
  const allPoints = trend.series.flatMap(s => s.points)
  const dates = Array.from(new Set(allPoints.map(p => p.d))).sort()
  const maxV = Math.max(0, ...allPoints.map(p => (p.v == null ? 0 : per1000ToPct(p.v) ?? 0)))
  const yMax = maxV > 0 ? Math.ceil(maxV / 5) * 5 : 0
  const hasData = allPoints.some(p => p.v != null)
  const x = (d: string) => (dates.length <= 1 ? W / 2 : (dates.indexOf(d) / (dates.length - 1)) * (W - 20) + 10)
  const y = (v: number) => (yMax === 0 ? H - 6 : H - 6 - (v / yMax) * (H - 12))

  const yTicks = useMemo(() => {
    if (yMax === 0) return [DASH, DASH, DASH, DASH, DASH]
    return [yMax, yMax * 0.75, yMax * 0.5, yMax * 0.25, 0].map(v => `${Number(v.toFixed(1))}%`)
  }, [yMax])

  const xLabels = dates.length === 0
    ? [DASH, DASH, DASH, DASH, DASH, `${DASH} (provisional)`]
    : pickSix(dates).map((d, i, arr) => (i === arr.length - 1 ? `${fmtDate(d)} (provisional)` : fmtDate(d)))

  return (
    <div className="exit-card">
      <div className="exit-card-head" style={{ marginBottom: 4 }}>
        <h2>2 · Four-series trend, {name} by segment</h2>
        <span className="note">Weekly, {fmtDate(trend.since)} to today · latest week provisional</span>
      </div>
      <div className="exit-legend">
        {trend.series.map((s, i) => (
          <span key={s.metric}><span className="sw" style={{ background: SERIES_COLOR[i] }} />{SERIES_LABEL[s.metric] ?? s.metric}{s.wire_state === 'NEEDS_LIVE_WIRE' ? ` · ${NEEDS_LIVE_WIRE}` : ''}</span>
        ))}
        <span className="vsep" />
        <span><span style={{ color: 'var(--x-heading)' }}>▲</span>Intervention</span>
        <span><span style={{ color: 'var(--x-chart-4)' }}>◆</span>Difficult-vein order</span>
        <span className="exit-trend-toggle" role="group" aria-label="Trend window">
          {trend.windows.map(w => (
            <button key={w} type="button" aria-pressed={window === w} onClick={() => onWindow(w as '8w' | '6m')}>{w}</button>
          ))}
        </span>
      </div>
      <div className="exit-chart-row">
        <div className="exit-chart-y">{yTicks.map((t, i) => <span key={i}>{t}</span>)}</div>
        <div className="exit-chart">
          {hasData ? (
            <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label="Weekly VPP by segment with intervention and difficult-vein markers">
              {trend.series.map((s, i) => (
                <g key={s.metric} stroke={SERIES_COLOR[i]} fill="none" strokeWidth={2} vectorEffect="non-scaling-stroke">
                  {segments(s.points).map((seg, k) => (
                    <polyline key={k} points={seg.map(p => `${x(p.d)},${y(per1000ToPct(p.v) ?? 0)}`).join(' ')} />
                  ))}
                  {s.points.filter(p => p.v != null).map(p => (
                    <circle key={p.d} cx={x(p.d)} cy={y(per1000ToPct(p.v) ?? 0)} r={3} fill={SERIES_COLOR[i]} stroke="none">
                      <title>{`${SERIES_LABEL[s.metric] ?? s.metric} · ${fmtDate(p.d)} · ${fmtPct(p.v)} (n ${p.n})`}</title>
                    </circle>
                  ))}
                  {s.points.filter(p => p.v == null && p.n > 0).map(p => (
                    <circle key={`low-${p.d}`} cx={x(p.d)} cy={H - 6} r={3} fill="none" stroke={SERIES_COLOR[i]} strokeDasharray="2 2">
                      <title>{`${SERIES_LABEL[s.metric] ?? s.metric} · ${fmtDate(p.d)} · n too low (n=${p.n})`}</title>
                    </circle>
                  ))}
                </g>
              ))}
              {trend.markers.intervention.map(m => (
                <g key={`i-${m.intervention_id}`}>
                  <line x1={x(nearest(dates, m.on))} x2={x(nearest(dates, m.on))} y1={0} y2={H} stroke="var(--x-heading)" strokeDasharray="3 3" />
                  <text x={x(nearest(dates, m.on))} y={12} textAnchor="middle" fontSize={11} fill="var(--x-heading)">▲ {fmtDate(m.on)}</text>
                </g>
              ))}
              {trend.markers.dv.map(m => (
                <text key={`dv-${m.on}`} x={x(nearest(dates, m.on))} y={H - 2} textAnchor="middle" fontSize={11} fill="var(--x-chart-4)">◆</text>
              ))}
            </svg>
          ) : (
            <div className="exit-chart-empty">
              <div>
                <div className="t">No series data in this window</div>
                <div className="c">VPP by segment plots here with intervention and difficult-vein markers on the same time axis. Points below the floor are gaps, never a 0 line. Rendered as an honest absence rather than an invented line.</div>
              </div>
            </div>
          )}
        </div>
      </div>
      <div className="exit-chart-x">{xLabels.map((l, i) => <span key={i}>{l}</span>)}</div>
      <div className="exit-chart-foot">
        <span>Source: completed orders fact table. Test entities excluded: {fmtN(testExcluded.specialist)} FieldSpecialist, {fmtN(testExcluded.hubs)} hubs. Data as of {asOf}.</span>
      </div>
    </div>
  )
}

/** Split a series at null points so the line breaks across a floor gap (C5a). */
function segments(points: { d: string; v: number | null }[]): { d: string; v: number | null }[][] {
  const out: { d: string; v: number | null }[][] = []
  let cur: { d: string; v: number | null }[] = []
  for (const p of points) {
    if (p.v == null) { if (cur.length) out.push(cur); cur = []; continue }
    cur.push(p)
  }
  if (cur.length) out.push(cur)
  return out.filter(s => s.length >= 1)
}

function nearest(dates: string[], on: string): string {
  if (dates.length === 0) return on
  let best = dates[0]
  for (const d of dates) if (d <= on) best = d
  return best
}

function pickSix(dates: string[]): string[] {
  if (dates.length <= 6) return dates
  const out: string[] = []
  for (let i = 0; i < 6; i++) out.push(dates[Math.round((i / 5) * (dates.length - 1))])
  return out
}

// ── 3 · DV pair ────────────────────────────────────────────────────────────

function DvPair({ pair }: { pair: ExitEvidenceResponse['dv_pair'] }) {
  const notWired = pair.status === 'NEEDS_LIVE_WIRE'
  const vppLive = pair.status === 'ok' && pair.dv_vpp_per_1000 != null
  const reschedLive = !notWired && pair.dv_reschedules != null
  return (
    <div className="exit-card">
      <div className="exit-card-head">
        <h2>3 · Difficult-vein pair</h2>
        <span className="note">Metric order: VPP · MPP · Hematoma · DV VPP · DV reschedules</span>
      </div>
      <div className="exit-dv-grid">
        <div className={`exit-dv-cell${vppLive ? ' live' : ''}`}>
          <div className="row">
            <span className="lbl"><span className="exit-def" title="DV VPP: vein puncture pain on orders flagged difficult vein. Floor: 20 DV completed orders before a rate renders.">DV VPP</span></span>
            {notWired && <span className="exit-tag-wire" title="Missing source data means the value is unknown, not zero.">{NEEDS_LIVE_WIRE}</span>}
          </div>
          <div className="big">{vppLive ? fmtPct(pair.dv_vpp_per_1000) : 'n too low'}</div>
          <div className="c">{notWired ? DASH : fmtN(pair.dv_vpp_n)} DV completed orders in window. Floor is 20 before any rate renders.</div>
        </div>
        <div className={`exit-dv-cell${reschedLive ? ' live' : ''}`}>
          <div className="row">
            <span className="lbl"><span className="exit-def" title="DV reschedules: difficult-vein orders rescheduled rather than drawn. Review floor: 5 DV events.">DV reschedules</span></span>
            {notWired && <span className="exit-tag-wire" title="Missing source data means the value is unknown, not zero.">{NEEDS_LIVE_WIRE}</span>}
          </div>
          <div className="big">{reschedLive ? `${fmtN(pair.dv_reschedules)} reschedules` : `${notWired ? DASH : fmtN(pair.dv_events_n)} events`}</div>
          <div className="c">{reschedLive ? `${fmtN(pair.dv_events_n)} DV events in window; at or above the review floor of 5.` : 'Below the review floor of 5 DV events, this is not reviewed.'}</div>
        </div>
      </div>
      <p className="exit-caveat">Avoidance risk, not proof; at least 5 DV events before review. A high DV reschedule count is a prompt to look, never a finding on its own.</p>
    </div>
  )
}

// ── 4 · Within-segment comparison ──────────────────────────────────────────

function PeerRows({ peers }: { peers: PeerRow[] }) {
  return (
    <div className="exit-card">
      <div className="exit-card-head">
        <h2>4 · Within-segment comparison, same hub</h2>
        <span className="note">Segment against the same segment only. A blended comparison is never shown.</span>
      </div>
      <table>
        <thead>
          <tr>
            <th>Segment</th>
            <th className="r">This FieldSpecialist, VPP %</th>
            <th className="r">n</th>
            <th className="r">Hub peers, same segment, VPP %</th>
            <th className="r">n</th>
            <th className="r">Gap (pp)</th>
          </tr>
        </thead>
        <tbody>
          {peers.map(p => (
            <tr key={p.segment}>
              <td className="head">{SEGMENT_LABEL[p.segment] ?? p.segment}</td>
              {p.this_rate == null ? (
                <td className="lown" colSpan={5}>n too low · floor is {p.segment === 'difficult_vein' ? '20 DV completed orders' : '100 completed orders'} · this FieldSpecialist n {fmtN(p.this_n)} · peers n {fmtN(p.peer_n)}</td>
              ) : (
                <>
                  <td className="num">{fmtPct(p.this_rate)}</td>
                  <td className="num">{fmtN(p.this_n)}</td>
                  <td className="num">{p.peer_rate == null ? 'n too low' : fmtPct(p.peer_rate)}</td>
                  <td className="num">{fmtN(p.peer_n)}</td>
                  <td className="num">{p.gap == null ? DASH : `${p.gap > 0 ? '+' : ''}${(per1000ToPct(p.gap) ?? 0).toFixed(1)}`}</td>
                </>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      <div className="exit-card-foot">Hub peers are FieldSpecialist active at the same hub in the same window: at least one completed order in the segment. Rostered FieldSpecialist with no draws appear as a greyed no-draws row, never omitted.</div>
    </div>
  )
}

// ── 5 · 6 · below the fold ─────────────────────────────────────────────────

function BelowFold({ data }: { data: ExitEvidenceResponse }) {
  const bf = data.below_fold
  const ex = bf.exposure
  const meter = (label: string, share: number | null, n: number) => (
    <div className="exit-meter">
      <div className="row"><span>{label}</span><span className="v">{share == null ? `${DASH}% (${DASH} of ${fmtN(n)})` : `${share}% (${fmtN(Math.round((share / 100) * n))} of ${fmtN(n)})`}</span></div>
      <div className="bar"><i style={{ width: `${share ?? 0}%` }} /></div>
    </div>
  )
  return (
    <div className="exit-fold-grid">
      <div className="exit-card">
        <h2>5 · Violations and complaints</h2>
        <table>
          <thead>
            <tr><th>Type</th><th className="r">Count</th><th>Latest</th><th>State</th></tr>
          </thead>
          <tbody>
            <tr>
              <td className="head"><span className="exit-def" title="Fatal violation: a protocol breach that is actionable on its own, regardless of rate.">Fatal violation</span></td>
              <td className="num">{DASH}</td><td>{DASH}</td><td className="cap">{NEEDS_LIVE_WIRE}</td>
            </tr>
            <tr>
              <td className="head">Non-fatal violation</td>
              <td className="num">{DASH}</td><td>{DASH}</td><td className="cap">{NEEDS_LIVE_WIRE}</td>
            </tr>
            <tr>
              <td className="head">Customer complaint, patient-attributed</td>
              <td className="num">{fmtN(bf.complaints_n)}</td><td>{DASH}</td><td className="cap">Live (window)</td>
            </tr>
          </tbody>
        </table>
        <div className="exit-card-foot">Violations logged in window: {fmtN(bf.violations_n)} (fatal and non-fatal are not split on this wire). There is no free-text note from the FieldSpecialist or the HMO on this screen.</div>
      </div>
      <div className="exit-card">
        <h2>6 · Exposure</h2>
        <div className="exit-meters">
          {meter('Pediatric share of completed orders', ex.pediatric_share, ex.completed_orders)}
          {meter('Geriatric share', ex.geriatric_share, ex.completed_orders)}
          {meter('Difficult-vein share', ex.dv_share, ex.completed_orders)}
          {meter('Night and early-morning slots', null, ex.completed_orders)}
        </div>
        <div className="exit-card-foot">Exposure explains a rate, it does not excuse it. An empty meter means the share is unavailable, not zero.</div>
      </div>
    </div>
  )
}

// ── 8 · Record staffing-review outcome (the only write) ────────────────────

function OutcomeSheet({ specialistId, accessId, outcomes, onRecorded }: {
  specialistId: number
  accessId: number
  outcomes: ExitEvidenceResponse['outcomes']
  onRecorded: () => void
}) {
  const [draft, setDraft] = useState<OutcomeDraft>({ outcome: '', review_date: '', reassign_segments: [], reason: '' })
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const pick = (o: Outcome) => setDraft(d => ({ ...d, outcome: o }))
  const toggleSeg = (s: ReassignSegment) =>
    setDraft(d => ({ ...d, outcome: 'reassigned', reassign_segments: d.reassign_segments.includes(s) ? d.reassign_segments.filter(x => x !== s) : [...d.reassign_segments, s] }))

  async function submit() {
    const problem = validateOutcomeDraft(draft)
    if (problem) { setErr(problem); return }
    setBusy(true)
    setErr(null)
    try {
      await recordOutcome(specialistId, {
        access_id: accessId,
        outcome: draft.outcome as Outcome,
        review_date: draft.outcome === 'retained' ? draft.review_date : undefined,
        reassign_segments: draft.outcome === 'reassigned' ? draft.reassign_segments : undefined,
        reason: draft.reason.trim(),
      })
      setDraft({ outcome: '', review_date: '', reassign_segments: [], reason: '' })
      onRecorded()
    } catch (e) {
      setErr((e as Error)?.message ?? String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="exit-card">
      <div className="exit-card-head">
        <h2>8 · Record staffing-review outcome</h2>
        <span className="note">Outcome vocabulary is set by HR. Append-only.</span>
      </div>
      <div className="exit-outcome-grid">
        <div className="exit-outcome-form">
          <label className="exit-opt">
            <input type="radio" name="exit-outcome" checked={draft.outcome === 'retained'} onChange={() => pick('retained')} />
            <span>Retained, review date <input type="date" value={draft.review_date} onChange={e => setDraft(d => ({ ...d, outcome: 'retained', review_date: e.target.value }))} /></span>
          </label>
          <label className="exit-opt top">
            <input type="radio" name="exit-outcome" checked={draft.outcome === 'reassigned'} onChange={() => pick('reassigned')} />
            <span>Reassigned, off which draws:
              <span className="checks">
                {REASSIGN_OPTIONS.map(o => (
                  <span key={o.value}><input type="checkbox" checked={draft.reassign_segments.includes(o.value)} onChange={() => toggleSeg(o.value)} />{o.label}</span>
                ))}
              </span>
            </span>
          </label>
          <label className="exit-opt">
            <input type="radio" name="exit-outcome" checked={draft.outcome === 'review_closed'} onChange={() => pick('review_closed')} />
            <span>Review closed</span>
          </label>
          <textarea
            className="exit-reason"
            placeholder="Reason (required). What was decided and why."
            aria-label="Reason for the outcome"
            value={draft.reason}
            onChange={e => setDraft(d => ({ ...d, reason: e.target.value }))}
          />
          {err && <div className="exit-form-error" role="alert">{err}</div>}
          <div className="exit-outcome-actions">
            <button type="button" className="exit-btn exit-btn--primary exit-btn--tall" disabled={busy} onClick={submit}>{busy ? 'Recording…' : 'Record outcome'}</button>
            <span className="c">The product records that a review happened and what was decided. The employment action is HR's and is not a button here.</span>
          </div>
        </div>
        <div>
          <div className="exit-overline" style={{ marginBottom: 8 }}>Outcome history, append-only</div>
          <div className="exit-history">
            {outcomes.length === 0 ? (
              <div className="exit-history-line"><span className="when">{DASH}</span><span>No staffing-review outcome recorded for this FieldSpecialist. A recorded outcome appears here as a dated line and cannot be edited or removed.</span></div>
            ) : outcomes.map(o => (
              <div key={o.outcome_id} className={`exit-history-line${o.state_code === 3920 ? '' : ' greyed'}`}>
                <span className="when">{fmtDateTime(o.decided_at)}</span>
                <span>{describeOutcome(o)} · {o.reason} · {o.decided_by}{o.void_reason ? ` · ${o.void_reason}` : ''}</span>
                <span className="state">{OUTCOME_STATE_ALIAS[o.state_code] ?? o.state_code}{o.supersedes_id ? ` · supersedes #${o.supersedes_id}` : ''}</span>
              </div>
            ))}
          </div>
          <div className="exit-card-foot">No score, no recommendation, and no flag that reads as a verdict on the person appears anywhere on this screen.</div>
        </div>
      </div>
    </div>
  )
}

// ── 2a · Download purpose ─────────────────────────────────────────────────

function DownloadDialog({ kind, name, onCancel, onConfirm }: {
  kind: 'csv' | 'png'
  name: string
  onCancel: () => void
  onConfirm: (purpose: Purpose) => Promise<void>
}) {
  const [purpose, setPurpose] = useState<Purpose | ''>('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  return (
    <div className="exit-scrim">
      <div role="dialog" aria-modal="true" aria-labelledby="exit-dl-title" className="exit-dialog">
        <div className="exit-overline">Restricted download</div>
        <h2 id="exit-dl-title">Download {kind.toUpperCase()} for {name}. Purpose:</h2>
        <div className="exit-dialog-options row">
          {PURPOSES.map(p => (
            <label key={p.value} className="exit-opt">
              <input type="radio" name="dl-purpose" checked={purpose === p.value} onChange={() => setPurpose(p.value)} />{p.label}
            </label>
          ))}
        </div>
        <p className="gate-note">The file is scoped to this one FieldSpecialist, access-logged, and watermarked in its footer with your name and the timestamp alongside the period and the data-as-of stamp. No bulk export exists.</p>
        {err && <div className="err" role="alert">{err}</div>}
        <div className="exit-dialog-actions">
          <button type="button" className="exit-btn exit-btn--tall" onClick={onCancel}>Cancel</button>
          <button
            type="button"
            className="exit-btn exit-btn--primary exit-btn--tall"
            disabled={!purpose || busy}
            onClick={async () => {
              if (!purpose) return
              setBusy(true)
              setErr(null)
              try { await onConfirm(purpose) } catch (e) { setErr((e as Error)?.message ?? String(e)) } finally { setBusy(false) }
            }}
          >
            {busy ? 'Preparing…' : 'Download'}
          </button>
        </div>
      </div>
    </div>
  )
}
