import { SummaryBullets } from '../../components/SummaryBullets'
import { summaryPoints } from '../../lib/summary'
// EffectApp — V2-EFFECT shell: route #effectiveness (+ #effectiveness#induction).
// design-gate: ignore — implemented FROM the vendored auteur pack
// specs/217-specialist-360-v2/design/V2-EFFECT.html (three states: hematoma wave 1 national ·
// DV watchlist automation · city scope n too low). Desktop 1440 only (R64).
//
// Reads: GET /v1/effect/* through frontend/src/api/effect.ts. Writes: none — CSV and PNG
// only add the GOV-1 audit row server-side; "Create wave 2 from these N" navigates to
// #waves (NOM-1). The verdict sentence is composeEffectSentence(slots) rendered
// verbatim (R43): values in, prose out, em dash for every unknowable slot.
import { useEffect, useRef, useState } from 'react'
import { apiDownload, useApi } from '../../api/client'
import {
  COHORT_TABS,
  exportCsvUrl,
  logPngExport,
  verdictUrl,
  type CohortTypeCode,
  type EffectFilters,
  type EffectVerdictResponse,
  type PopulationId,
  type PopulationRow,
} from '../../api/effect'
import { downloadElementAsPng } from '../../lib/export-utils'
import { useV2Shell, writeScopeHash, type ScopeValue } from '../../lib/v2shell'
import { composeEffectSentence } from './composeEffectSentence'
import { CreateWave2Button } from './CreateWave2Button'
import { DvAutomationTab } from './DvAutomationTab'
import { asOfTag, fmtAsOfIst, fmtChange, num, rate } from './format'
import { HmoRankedTable } from './HmoRankedTable'
import { InductionGrid } from './InductionGrid'
import { PopulationRows, RowsLink } from './PopulationRows'
import { effectDrill, POPULATION_NOT_A_ROWS_FILTER } from './effectDrill'
import type { DrillLink } from '../../lib/drill'
import { WaterfallAudit } from './WaterfallAudit'
import './effectiveness.css'

const CITY_FLOOR_COPY = 'n too low at city scope — see national'
const WAVE_CLOSED = new Set([2150, 2160])

function readSub(): 'induction' | '' {
  return /^#effectiveness#induction/.test(location.hash) ? 'induction' : ''
}

/** Shell scope value → API scope grammar (national | {city_code} | hmo:{specialist_id}). */
function apiScope(scope: ScopeValue | null, city: string | null, specialistId: number | null): { value: string; label: string } {
  if (scope === 'city' && city) return { value: city, label: city }
  if (scope === 'hubs' && specialistId != null) return { value: `hmo:${specialistId}`, label: 'your hubs' }
  return { value: 'national', label: 'national' }
}

function bandClass(row: PopulationRow): string {
  if (row.floor_state === 'no_comparator') return 'eff-band--none'
  return `eff-band--${row.change_band}`
}

export default function EffectApp(): React.JSX.Element {
  const { shell, scope } = useV2Shell()
  const [sub, setSub] = useState<'induction' | ''>(readSub())
  const [cohortType, setCohortType] = useState<CohortTypeCode>('hematoma')
  const [waveId, setWaveId] = useState<number | null>(null)
  const [certified, setCertified] = useState<'all' | 'yes' | 'no'>('all')
  const [openPop, setOpenPop] = useState<PopulationId | null>(null)
  const [exportNote, setExportNote] = useState<string | null>(null)
  const captureRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const onHash = () => setSub(readSub())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  useEffect(() => {
    if (sub === 'induction') document.getElementById('induction')?.scrollIntoView({ block: 'start' })
  }, [sub])

  const sc = apiScope(scope, shell?.scope.city ?? null, shell?.identity?.specialist_id ?? null)
  const isDv = cohortType === 'dv_watchlist_automation'
  const filters: EffectFilters = { scope: sc.value, cohort_type: cohortType, wave_id: waveId, window_weeks: 12 }
  const { data, loading, error } = useApi<EffectVerdictResponse>(isDv ? null : verdictUrl(filters))
  // Keep control options while another wave loads, never the previous verdict.
  const optionsKey = `${sc.value}:${cohortType}`
  const [waveOptions, setWaveOptions] = useState<{ key: string; waves: EffectVerdictResponse['sibling_waves'] } | null>(null)
  useEffect(() => {
    if (data) setWaveOptions({ key: optionsKey, waves: data.sibling_waves })
  }, [data, optionsKey])
  const siblingWaves = data?.sibling_waves ?? (waveOptions?.key === optionsKey ? waveOptions.waves : [])

  const slots = data?.sentence_slots
  const cityFloor = !!slots && slots.floor_state === 'n_too_low' && slots.city_member_n != null
  const noWave = !!slots && (slots.floor_state === 'no_wave' || slots.floor_state === 'awaiting_outcome')
  const waveNo = data?.wave_no ?? null
  const asOf = data?.as_of ?? null
  const tabLabel = COHORT_TABS.find(t => t.code === cohortType)?.label ?? cohortType
  const filenameBase = `effect-verdict-${cohortType}-wave${waveNo ?? 'na'}-${sc.value}-${asOfTag(asOf)}`

  async function onCsv(): Promise<void> {
    setExportNote(null)
    try {
      if (isDv) await apiDownload(exportCsvUrl('dv_automation', { scope: sc.value }), `effect-dv_automation-na-wavena-${sc.value}-${asOfTag(asOf)}.csv`)
      else await apiDownload(exportCsvUrl('verdict', { scope: sc.value, cohort_type: cohortType, wave_id: waveId, window_weeks: 12 }), `${filenameBase}.csv`)
    } catch (e) {
      setExportNote(`CSV export failed: ${(e as Error).message}`)
    }
  }

  async function onPng(): Promise<void> {
    setExportNote(null)
    // C8b STOP: the capture root must never include the expanded PopulationRows member
    // list (PII). Collapse it and wait two frames so React has committed AND painted.
    if (openPop !== null) {
      setOpenPop(null)
      await new Promise<void>(res => requestAnimationFrame(() => requestAnimationFrame(() => res())))
    }
    const el = captureRef.current
    if (!el) {
      setExportNote('PNG: capture root is absent — nothing was exported.')
      return
    }
    try {
      await downloadElementAsPng(el, `${filenameBase}.png`, { asOf })
      await logPngExport({ view: isDv ? 'dv_automation' : 'verdict', scope: sc.value, cohort_type: cohortType, wave_id: waveId, window_weeks: 12 })
    } catch (e) {
      setExportNote(`PNG export: ${(e as Error).message}`)
    }
  }

  const is503 = !!error && /\b503\b/.test(error)
  const populations = data?.populations ?? []
  const overall = populations.find(p => p.population === 'overall')
  const cohort = populations.find(p => p.population === 'cohort')
  const comparator = populations.find(p => p.population === 'not_in_cohort')
  const comparatorNone = data?.comparator.kind === 'none'
  const excl = data?.test_excluded

  // INV-1: the overall population is the fact rows in the window at this scope, so it
  // drills through lib/drill.ts. Every other population is a cohort-membership join
  // that the closed DRILL_KEYS vocabulary cannot express — stated, not silently widened.
  const drillOpts = { scope: sc.value, metricId: data?.metric_id, cohortType, trainedOn: data?.trained_on, windowWeeks: data?.window_weeks ?? 12 }
  const overallDrill = {
    before: effectDrill('before', 'denominator', drillOpts),
    after: effectDrill('after', 'denominator', drillOpts),
  }
  const populationBlocked = { blocked: POPULATION_NOT_A_ROWS_FILTER } as const

  return (
    <div className="eff-app" data-width="1440">
      <div className="eff-head">
        <div className="eff-controls">
          <div className="eff-seg" role="group" aria-label="Scope">
            {(shell?.scope.options ?? []).map(o => (
              <button
                key={o.value}
                type="button"
                className="ui-btn ui-btn--sm"
                aria-pressed={o.value === (scope ?? shell?.scope.default)}
                disabled={o.disabled_reason !== null}
                title={o.disabled_reason ?? undefined}
                onClick={() => writeScopeHash(o.value)}
              >
                {o.label}
              </button>
            ))}
            {!shell && <button type="button" className="ui-btn ui-btn--sm" aria-pressed="true">Scope: National</button>}
          </div>
          {!isDv && (
            <>
              <span className="eff-caption">
                <span className="eff-faint">Wave</span>
                <span className="eff-seg eff-seg--xs" role="group" aria-label="Wave">
                  {siblingWaves.map(w => (
                    <button key={w.wave_id} type="button" className="ui-btn ui-btn--sm" aria-pressed={w.wave_id === (waveId ?? data?.wave_id)} onClick={() => setWaveId(w.wave_id)}>
                      Wave {w.wave_no}
                    </button>
                  ))}
                  {siblingWaves.length === 0 && (
                    <button type="button" className="ui-btn ui-btn--sm" disabled title={loading ? 'Loading wave choices' : 'no wave for this cohort type yet — waves are created on #waves'}>Wave —</button>
                  )}
                </span>
              </span>
              <span className="eff-caption">
                Trained <span className="eff-mono">{data?.trained_on ?? '—'}</span>
                {data?.provisional && <span className="ui-badge eff-badge-accent">latest period provisional</span>}
              </span>
              <span className="eff-caption">
                <span className="eff-faint">Filters</span> cohort type {tabLabel.toLowerCase()} · wave {waveNo ?? '—'} · scope {sc.label} · window 12 weeks
              </span>
            </>
          )}
          {isDv && (
            <>
              <span className="eff-caption">
                Automation live <span className="eff-mono">—</span> <span className="ui-badge eff-badge-accent">post 31–60d provisional</span>
              </span>
              <span className="eff-caption">
                <span className="eff-faint">Filters</span> cohort type DV watchlist automation · scope {sc.label} · windows 30d either side, then 31–60d
              </span>
            </>
          )}
          <div className="eff-floor">
            <span className="eff-asof">Data as of <span className="eff-mono">{fmtAsOfIst(asOf)}</span> IST</span>
            <a className="ui-btn ui-btn--secondary ui-btn--sm" href="#definitions">Definitions</a>
            <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" onClick={onCsv} title={`${filenameBase}.csv`}>CSV</button>
            <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" onClick={onPng} title={`${filenameBase}.png`}>PNG</button>
          </div>
        </div>
        <div className="eff-tabs" role="tablist" aria-label="Cohort type">
          {COHORT_TABS.map(t => (
            <button key={t.code} type="button" role="tab" aria-selected={t.code === cohortType} onClick={() => { setCohortType(t.code); setWaveId(null); setOpenPop(null) }}>
              {t.label}
            </button>
          ))}
        </div>
      </div>

      {exportNote && <p className="eff-cap" style={{ padding: '8px 21px 0' }}>{exportNote}</p>}

      {isDv ? (
        <div ref={captureRef} data-eff-capture>
          <DvAutomationTab scope={sc.value} />
        </div>
      ) : is503 ? (
        <div className="eff-empty">
          <strong>Fact table / cohort tables not built.</strong>
          <span>{error}</span>
          <span>Apply MEA-1 (specialist_wbr.order_fact build) and V2-WAVES migration 200. This screen never falls back to the scorecard, a sheet, or locked mock figures.</span>
        </div>
      ) : error ? (
        <div className="eff-empty"><span>{error}</span></div>
      ) : (
        <>
          <div ref={captureRef} data-eff-capture>
            <div className="eff-verdict">
              {/* With no closed wave every slot in the sentence is null, and
                  composing it anyway produced a paragraph that read "the trained
                  group improved — — FieldSpecialist went from — to — per 1000 … the —
                  never trained rose from — to —". Technically honest, unreadable
                  in practice, and it was the whole screen on 2026-08-31 when the
                  cohort tables were empty (cohort_wave = 0). #waves already gets
                  this right — one plain sentence and the action that fixes it —
                  so say the same thing here instead of a skeleton. */}
              {noWave ? (
                <div className="eff-empty-wave">
                  <SummaryBullets items={[`No closed ${tabLabel.toLowerCase()} wave yet.`]} />
                  <p className="eff-body">
                    This verdict compares a trained cohort against a comparator, so it needs a wave
                    that has closed and whose outcome window has elapsed. Until then there is nothing
                    to measure — the figures below stay em dashes rather than becoming zeros.
                  </p>
                  <p className="eff-body">
                    <a className="eff-link" href="#waves">Create and close a wave on Waves</a> to start
                    the first one.
                  </p>
                </div>
              ) : (
                <SummaryBullets items={summaryPoints(slots ? composeEffectSentence(slots) : loading ? 'Loading the verdict…' : '—')} />
              )}
              {data?.degraded && !noWave && <p className="eff-body">{data.degraded.reason}. Every rate above is an em dash until a wave for this cohort type closes and its outcome window elapses.</p>}
              {data && (data.late_joiners_excluded_n ?? 0) > 0 && (
                <p className="eff-body">
                  <span className="eff-mono">{data.late_joiners_excluded_n}</span> cohort members joined after the baseline window started; they stay in the cohort and the member list but are excluded from the before/after numerator and denominator (R-6).
                </p>
              )}
              <div className="eff-rowlinks">
                <RowsLink n={cohort?.before_numerator ?? null} link={populationBlocked} suffix="numerator" />
                <RowsLink n={cohort?.before_denominator ?? null} link={populationBlocked} suffix="denominator" />
                <span className="eff-faint">
                  Test entities excluded: <span className="eff-mono">{num(excl?.specialist)}</span> FieldSpecialist, <span className="eff-mono">{num(excl?.hubs)}</span> hubs. Active: drew at least one completed order in the window.
                </span>
              </div>
            </div>

            <div className="eff-block">
              <div className="eff-block-head">
                <h2 className="eff-h2">Three populations, {tabLabel.toLowerCase()} per 1000 completed orders</h2>
                <span className="eff-cap">{data?.window_label ?? 'Window 12 weeks before and after training (default)'} — printed on every export.</span>
              </div>
              <table className="eff-table">
                <thead>
                  <tr aria-hidden="true" style={{ height: 0 }}>
                    <th style={{ height: 0, padding: 0, border: 0, width: 430 }} />
                    <th style={{ height: 0, padding: 0, border: 0, width: 104 }} />
                    <th style={{ height: 0, padding: 0, border: 0, width: 104 }} />
                    <th style={{ height: 0, padding: 0, border: 0, width: 150 }} />
                    <th style={{ height: 0, padding: 0, border: 0, width: 130 }} />
                    <th style={{ height: 0, padding: 0, border: 0, width: 130 }} />
                    <th style={{ height: 0, padding: 0, border: 0 }} />
                  </tr>
                  <tr>
                    <th className="eff-left">Population</th>
                    <th className="eff-sep"><span className="eff-dotted" title={`${tabLabel} per 1000 completed orders in the 12 weeks before the training date. Events are attributed by event date.`}>Before</span></th>
                    <th><span className="eff-dotted" title={`${tabLabel} per 1000 completed orders in the 12 weeks after the training date.`}>After</span></th>
                    <th><span className="eff-dotted" title="After minus before. Colour states a state: green at or better than the comparator, red needs action, grey no material movement. It is never a rank.">Change</span></th>
                    <th className="eff-muted eff-sep">Rows before</th>
                    <th className="eff-muted">Rows after</th>
                    <th className="eff-left eff-sep">Act</th>
                  </tr>
                </thead>
                <tbody>
                  <PopRow
                    row={overall}
                    label="Overall"
                    sub={<>· all FieldSpecialist in scope, n <span className="eff-mono">{num(overall?.n_specialists)}</span></>}
                    drill={overallDrill}
                    cityFloor={cityFloor}
                    act="—"
                    open={openPop === 'overall'}
                    onToggle={() => setOpenPop(openPop === 'overall' ? null : 'overall')}
                  />
                  <PopRow
                    row={cohort}
                    label="Cohort"
                    sub={<>· trained in wave {waveNo ?? '—'}, n=<span className="eff-mono">{num(slots?.cohort_n)}</span></>}
                    drill={{ before: populationBlocked, after: populationBlocked }}
                    cityFloor={cityFloor}
                    act="—"
                    open={openPop === 'cohort'}
                    onToggle={() => setOpenPop(openPop === 'cohort' ? null : 'cohort')}
                  />
                  <tr>
                    <td className="eff-left">
                      Never trained <span className="eff-sub">· no training of any type, n=<span className="eff-mono">{num(slots?.never_trained_n)}</span></span>
                    </td>
                    {cityFloor || noWave ? (
                      <td className="eff-hatch eff-sep" colSpan={3}>{cityFloor ? CITY_FLOOR_COPY : '—'}</td>
                    ) : (
                      <>
                        <td className="eff-sep">{rate(slots?.never_trained_before_rate)}</td>
                        <td>{rate(slots?.never_trained_after_rate)}</td>
                        <td className={`eff-change ${slots?.never_trained_after_rate != null && slots?.never_trained_before_rate != null ? (slots.never_trained_after_rate > slots.never_trained_before_rate ? 'eff-band--worsened' : slots.never_trained_after_rate < slots.never_trained_before_rate ? 'eff-band--improved' : 'eff-band--flat') : 'eff-band--none'}`}>
                          {fmtChange(slots?.never_trained_before_rate ?? null, slots?.never_trained_after_rate ?? null)} · <span className="eff-mono">—</span>%
                        </td>
                      </>
                    )}
                    <td className="eff-sep"><RowsLink n={null} link={populationBlocked} /></td>
                    <td><RowsLink n={null} link={populationBlocked} /></td>
                    <td className="eff-act">—</td>
                  </tr>
                  <tr className="eff-last">
                    <td className="eff-left">
                      <span className="eff-dotted" title="The natural comparator: FieldSpecialist who qualified under the same selection rule as the cohort but were not selected, and had no intervention of any type in the window. Not randomised — nobody is held back for measurement.">
                        Not in cohort — natural comparator
                      </span>{' '}
                      <span className="eff-sub">
                        {comparatorNone && comparator ? `· ${comparator.label}` : <>· qualified, unselected, no intervention, n <span className="eff-mono">{num(comparator?.n_specialists)}</span></>}
                      </span>
                    </td>
                    {cityFloor ? (
                      <td className="eff-hatch eff-sep" colSpan={3}>{CITY_FLOOR_COPY}</td>
                    ) : (
                      <>
                        <td className={`eff-sep${comparatorNone ? ' eff-faint' : ''}`}>{rate(comparator?.before_rate_per_1000)}</td>
                        <td className={comparatorNone ? 'eff-faint' : ''}>{rate(comparator?.after_rate_per_1000)}</td>
                        <td className={`eff-change ${comparator ? bandClass(comparator) : 'eff-band--none'}`}>
                          {comparatorNone ? '—' : <>{fmtChange(comparator?.before_rate_per_1000 ?? null, comparator?.after_rate_per_1000 ?? null)} · <span className="eff-mono">{num(comparator?.change_pct)}</span>%</>}
                        </td>
                      </>
                    )}
                    <td className="eff-sep"><RowsLink n={comparator?.before_denominator ?? null} link={populationBlocked} /></td>
                    <td><RowsLink n={comparator?.after_denominator ?? null} link={populationBlocked} /></td>
                    <td className="eff-act">
                      {cityFloor ? 'not offered below the floor' : comparatorNone ? '—' : <Nom1Cta filters={filters} n={comparator?.n_specialists ?? null} />}
                    </td>
                  </tr>
                  {openPop && (
                    <tr>
                      <td className="eff-left" colSpan={7} style={{ fontWeight: 400 }}>
                        <PopulationRows filters={filters} population={openPop} open />
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
              <div className="eff-lines-sm">
                <span>{data?.attribution_line ?? 'Events are attributed by event date against the training date.'}</span>
                <span>{data?.limitation_line ?? 'A natural comparator is not randomised; part of the cohort\'s fall is regression to the mean, so the effect is a range, not a point.'}</span>
                <span>
                  Recurrence: <span className="eff-mono">{num(data?.recurrence.k)}</span> of <span className="eff-mono">{num(data?.recurrence.n)}</span>{' '}
                  {cityFloor || data?.recurrence.floor_state !== 'ok' ? '— not computed below the floor.' : <>(<span className="eff-mono">{num(data?.recurrence.pct)}</span>%)</>}
                </span>
              </div>
              {cityFloor ? (
                <p className="eff-cap">A suppressed cell means n too low, never zero. The rows link stays live so the underlying events can still be read at city scope.</p>
              ) : (
                <p className="eff-note">
                  When no qualified-but-unselected group exists for a wave, this row reads "no natural comparator for this wave — the cohort's fall cannot be separated from regression to the mean" and Overall becomes the only comparison. Nobody is held back for measurement: there is no hold-out row, control or field on this screen.
                </p>
              )}
            </div>
          </div>

          <div className="eff-below">
            <WaveOverWave data={data} filters={filters} />
            <HmoRankedTable scope={sc.value} />
          </div>
        </>
      )}

      {!isDv && <InductionGrid scope={sc.value} certified={certified} onCertified={setCertified} />}
    </div>
  )
}

function PopRow({ row, label, sub, drill, cityFloor, act, open, onToggle }: { row: PopulationRow | undefined; label: string; sub: React.ReactNode; drill: { before: DrillLink; after: DrillLink }; cityFloor: boolean; act: string; open: boolean; onToggle: () => void }): React.JSX.Element {
  const suppressed = !row || row.floor_state !== 'ok'
  return (
    <tr>
      <td className="eff-left">
        <button type="button" className="eff-rows" style={{ cursor: 'pointer', color: 'inherit', fontWeight: 600 }} onClick={onToggle} aria-expanded={open} title="show members">{label}</button>{' '}
        <span className="eff-sub">{sub}</span>
      </td>
      {cityFloor ? (
        <td className="eff-hatch eff-sep" colSpan={3}>{CITY_FLOOR_COPY}</td>
      ) : (
        <>
          <td className={`eff-sep${suppressed ? ' eff-faint' : ''}`}>{rate(row?.before_rate_per_1000)}</td>
          <td className={suppressed ? 'eff-faint' : ''}>{rate(row?.after_rate_per_1000)}</td>
          <td className={`eff-change ${row ? bandClass(row) : 'eff-band--none'}`}>
            {suppressed && row?.floor_state === 'n_too_low' ? (
              <>n too low · n <span className="eff-mono">{num(row.before_denominator)}</span>/<span className="eff-mono">{num(row.after_denominator)}</span></>
            ) : (
              <>{fmtChange(row?.before_rate_per_1000 ?? null, row?.after_rate_per_1000 ?? null)} · <span className="eff-mono">{num(row?.change_pct)}</span>%</>
            )}
          </td>
        </>
      )}
      <td className="eff-sep"><RowsLink n={row?.before_denominator ?? null} link={drill.before} /></td>
      <td><RowsLink n={row?.after_denominator ?? null} link={drill.after} /></td>
      <td className="eff-act">{act}</td>
    </tr>
  )
}

/** The not-in-cohort CTA needs the NOM-1 payload, which rides /population/rows (C3). */
function Nom1Cta({ filters, n }: { filters: EffectFilters; n: number | null }): React.JSX.Element {
  const { shell } = useV2Shell()
  const candidateUrl = n && n > 0
    ? `${verdictUrl(filters).replace('/verdict?', '/population/rows?')}&population=not_in_cohort&limit=2000`
    : null
  return <Nom1Payload key={`${candidateUrl ?? ''}:${shell?.identity.email ?? ''}`} candidateUrl={candidateUrl} />
}

function Nom1Payload({ candidateUrl }: { candidateUrl: string | null }): React.JSX.Element {
  const { data, loading, error } = useApi<import('../../api/effect').EffectPopulationRows>(candidateUrl)
  if (loading) return <span className="eff-sub">Loading candidates…</span>
  if (error) return <span className="eff-sub">Candidates unavailable.</span>
  if (!data?.nom1_payload || data.total <= 0) return <></>
  return <CreateWave2Button payload={data.nom1_payload} n={data.total} rows={data.rows} />
}

function WaveOverWave({ data, filters }: { data: EffectVerdictResponse | null; filters: EffectFilters }): React.JSX.Element {
  const current = data?.wave_no ?? null
  const next = data?.sibling_waves.find(w => current != null && w.wave_no === current + 1) ?? null
  const nextClosed = !!next && WAVE_CLOSED.has(next.state_code)
  const { data: other } = useApi<EffectVerdictResponse>(nextClosed && next ? verdictUrl({ ...filters, wave_id: next.wave_id }) : null)
  const slots = data?.sentence_slots
  const rows: Array<{ label: string; before: number | null; after: number | null; cls: string; other?: [number | null, number | null] }> = [
    { label: 'Overall', before: slots?.overall_before_rate ?? null, after: slots?.overall_after_rate ?? null, cls: 'eff-change--muted', other: [other?.sentence_slots.overall_before_rate ?? null, other?.sentence_slots.overall_after_rate ?? null] },
    { label: `Cohort, n=${num(slots?.cohort_n)}`, before: slots?.cohort_before_rate ?? null, after: slots?.cohort_after_rate ?? null, cls: 'eff-change--success', other: [other?.sentence_slots.cohort_before_rate ?? null, other?.sentence_slots.cohort_after_rate ?? null] },
    { label: `Never trained, n=${num(slots?.never_trained_n)}`, before: slots?.never_trained_before_rate ?? null, after: slots?.never_trained_after_rate ?? null, cls: 'eff-change--danger', other: [other?.sentence_slots.never_trained_before_rate ?? null, other?.sentence_slots.never_trained_after_rate ?? null] },
    { label: 'Not in cohort, comparator', before: slots?.comparator_before_rate ?? null, after: slots?.comparator_after_rate ?? null, cls: 'eff-faint', other: [other?.sentence_slots.comparator_before_rate ?? null, other?.sentence_slots.comparator_after_rate ?? null] },
  ]
  const nextNo = current != null ? current + 1 : 2
  return (
    <div className="eff-card">
      <h2 className="eff-h2">Wave over wave</h2>
      <table className="eff-table">
        <thead>
          <tr>
            <th className="eff-left">Population</th>
            <th colSpan={3} className="eff-sep">Wave {current ?? '—'}</th>
            <th colSpan={3} className="eff-sep">
              Wave {nextNo} {!nextClosed && <span style={{ fontWeight: 400, color: 'var(--text-faint)' }}>not yet closed</span>}
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map(r => (
            <tr key={r.label}>
              <td className="eff-left">{r.label}</td>
              <td className="eff-sep">{rate(r.before)}</td>
              <td>{rate(r.after)}</td>
              <td className={r.cls}>{fmtChange(r.before, r.after)}</td>
              {nextClosed && other ? (
                <>
                  <td className="eff-sep">{rate(r.other?.[0])}</td>
                  <td>{rate(r.other?.[1])}</td>
                  <td className={r.cls}>{fmtChange(r.other?.[0] ?? null, r.other?.[1] ?? null)}</td>
                </>
              ) : (
                <td colSpan={3} className="eff-wave2 eff-sep">wave {nextNo} not yet closed</td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      <WaterfallAudit filters={filters} enabled={!!data && data.wave_id != null} />
    </div>
  )
}
