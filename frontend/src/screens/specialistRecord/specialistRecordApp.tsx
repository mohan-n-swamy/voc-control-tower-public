import { istDateKey } from '../../lib/time'
import { SummaryBullets } from '../../components/SummaryBullets'
import { summaryPoints } from '../../lib/summary'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
/**
 * V2-specialist — the FieldSpecialist record (spec 217, pack/V2-specialist C2/C3/C13/C14/C15).
 * Faithful implementation of specs/217-specialist-360-v2/design/V2-specialist.html (the
 * vendored auteur pack): identity header · R43 first sentence · one-scroll strip
 * (heat-map row, four-series trend, exposure) · interventions · training record ·
 * below the fold · raw rows · definitions. Phone 390 primary, desktop 1440 fallback (R64).
 * design-gate: ignore — implements the vendored pack in specs/217-specialist-360-v2/design/.
 *
 * Route: #specialist:{id} (legacy #specialist-profile:{id} / #e2:{id} still resolve — R69).
 * Mounted inside V2Shell from App.tsx; E2Profile stays the flag-off fallback.
 *
 * Writes owned here: ITV-4 correction · not-an-intervention (2330) · DV clinical
 * refusal (2430) · trainer-request Acquire/withdraw/decline. Log intervention and
 * Exit evidence are HAND-OFFS (R65; V2-EXIT owns exit evidence, R49 gate included).
 */
import { useCallback, useEffect, useState } from 'react'
import {
  ACCESS_PURPOSES,
  downloadRecordCsv,
  getInterventions,
  getRecord,
  getTrainerRequests,
  type AccessPurpose,
  type InterventionRow,
  type InterventionsResponse,
  type RecordResponse,
  type TrainerRequestRow,
} from '../../api/specialistRecord'
import { downloadElementAsPng } from '../../lib/export-utils'
import { BelowFold } from './BelowFold'
import { CorrectionSheet } from './CorrectionSheet'
import { ExposureBars } from './ExposureBars'
import { HeatmapRowBlock } from './HeatmapRowBlock'
import { InterventionsTable } from './InterventionsTable'
import { ClinicalRefusalSheet, NotInterventionSheet } from './JudgementSheets'
import {
  TIER_RANK,
  composeFirstSentence,
  dash,
  exitEvidenceHash,
  fmtAsOf,
  logHandoffHash,
  tenure,
} from './recordHelpers'
import { TrainerRequestList, TrainerRequestSheet, TerminalMoveSheet } from './TrainerRequestSheet'
import { TrendBlock } from './TrendBlock'
import { TrainingRecordBlock } from './TrainingRecordBlock'
import { AcademyTrainingStrip } from './AcademyTrainingStrip'
import { SheetShell } from './SheetShell'
import './app-ds.css'
import './record.css'

type SheetState =
  | { kind: 'none' }
  | { kind: 'correct'; row: InterventionRow }
  | { kind: 'not_intervention'; row: InterventionRow }
  | { kind: 'dv_refusal'; eventId: number }
  | { kind: 'acquire' }
  | { kind: 'terminal'; request: TrainerRequestRow; move: 'withdraw' | 'decline' }

export default function SpecialistRecordApp({ specialistId, onBack }: { specialistId?: number; onBack?: () => void }) {
  const [purpose, setPurpose] = useState<AccessPurpose>('capacity review')
  const [record, setRecord] = useState<RecordResponse | null>(null)
  const [recordError, setRecordError] = useState<string | null>(null)
  const [interventions, setInterventions] = useState<InterventionsResponse | null>(null)
  const [itvError, setItvError] = useState<string | null>(null)
  const [requests, setRequests] = useState<TrainerRequestRow[]>([])
  const [sheet, setSheet] = useState<SheetState>({ kind: 'none' })
  const [reloadTick, setReloadTick] = useState(0)

  const reload = useCallback(() => { setSheet({ kind: 'none' }); setReloadTick(t => t + 1) }, [])

  useEffect(() => {
    if (!specialistId) return
    const ac = new AbortController()
    setRecord(null)
    setRecordError(null)
    getRecord(specialistId, purpose, ac.signal)
      .then(setRecord)
      .catch(e => { if (!ac.signal.aborted) setRecordError(String((e as Error)?.message ?? e)) })
    return () => ac.abort()
  }, [specialistId, purpose, reloadTick])

  useEffect(() => {
    if (!specialistId) return
    const ac = new AbortController()
    setInterventions(null)
    setItvError(null)
    getInterventions(specialistId, ac.signal)
      .then(setInterventions)
      .catch(e => { if (!ac.signal.aborted) setItvError(String((e as Error)?.message ?? e)) })
    getTrainerRequests(specialistId, ac.signal)
      .then(r => setRequests(r.rows))
      .catch(() => { /* the request strip simply stays empty on a read failure */ })
    return () => ac.abort()
  }, [specialistId, reloadTick])

  if (!specialistId) {
    // Guard: a record without an id goes back to search (#specialist) — C2.
    return (
      <div className="er-app" data-screen="V2-specialist">
        <div className="ui-empty">
          <p className="ui-empty__title">No FieldSpecialist selected</p>
          <a className="ui-btn ui-btn--secondary" href="#specialist" onClick={() => onBack?.()}>Back to search</a>
        </div>
      </div>
    )
  }

  const rank = record ? record.viewer.rank : 0
  const canWrite = rank >= TIER_RANK.hmo // Acquire · correct · judgement marks (master lld §6)
  const canTerminal = rank >= TIER_RANK.trainer // withdraw own / decline routed (server re-checks)
  const canExit = rank >= TIER_RANK.city_head // C15: city head and above
  const viewerEmail = record?.viewer.email ?? ''
  const ident = record?.identity
  const composed = record ? composeFirstSentence(record.sentence) : null
  const asOfDay = istDateKey(record?.as_of ?? new Date().toISOString()) // ist-lint-exempt: non-display — intermediate ISO instant; istDateKey selects the India day.

  const onCsv = () => { void downloadRecordCsv(specialistId, asOfDay) }
  const onPng = () => {
    const el = document.querySelector<HTMLElement>('[data-screen="V2-specialist"]')
    if (!el) return // honest no-op; never invent a canvas (C14b)
    void downloadElementAsPng(el, `specialist_record_${specialistId}_${asOfDay}.png`, { asOf: record?.as_of ?? null })
  }

  return (
    <div className="er-app" data-screen="V2-specialist">
      <div className="er-topline">
        <span className="er-asof">
          Data as of <strong>{record ? fmtAsOf(record.as_of) : '—'}</strong>
          {record?.is_provisional ? ' · provisional' : ''}
        </span>
        <div className="er-actions">
          <label className="er-purpose">
            Opening for
            <select className="ui-input" value={purpose} onChange={e => setPurpose(e.target.value as AccessPurpose)} aria-label="Access purpose">
              {ACCESS_PURPOSES.map(p => <option key={p} value={p}>{p}</option>)}
            </select>
          </label>
          <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" onClick={onCsv}>CSV</button>
          <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" onClick={onPng}>PNG</button>
        </div>
      </div>

      {recordError ? <div className="er-error">{recordError}</div> : null}

      <header className="er-header">
        <div className="er-header-main">
          <div className="er-name-row">
            <h1>{ident ? ident.name : '—'}</h1>
            <span className="er-mono">EMP {dash(ident?.emp_id)}</span>
            <span className="er-mono">FieldSpecialist {specialistId}</span>
          </div>
          <div className="er-place">
            {dash(ident?.hub)} hub · {dash(ident?.city)} (city) · tenure {tenure(ident?.tenure_months ?? null)}
          </div>
          <div className="er-chips">
            <span className="ui-badge" style={{ color: 'light-dark(var(--neutral-150), var(--text-body))', background: 'var(--surface-inset)' }}>
              Channel {dash(ident?.channel)}
            </span>
            {record?.badges.map(b => (
              <span
                key={`${b.cohort_type}-${b.label}`}
                className="ui-badge"
                style={{ color: 'light-dark(var(--red-700), var(--text-danger))', background: 'var(--surface-danger-soft)' }}
                title={`Cohort badge · ${b.cohort_type}`}
              >
                {b.label}{b.wave_no ? ` wave ${b.wave_no}` : ''}
              </span>
            ))}
            {ident?.is_hmo ? (
              <span className="ui-badge" style={{ color: 'light-dark(var(--blue-700), var(--chart-3))', background: 'var(--surface-info-soft)' }}>HMO</span>
            ) : null}
          </div>
        </div>
        <div className="er-header-aside">
          <span className="er-note">Unit is one person. No scope switch on this screen.</span>
          <span className="er-note">Active: drew at least one completed order in the last 30 days.</span>
        </div>
      </header>

      <AcademyTrainingStrip key={specialistId} specialistId={specialistId} employeeCode={ident?.emp_id} identityLoading={!record && !recordError} identityUnavailable={!!recordError} onRetryIdentity={reload} />

      <section className="er-verdict" aria-label="Verdict">
        <div className="er-overline">Verdict</div>
        {composed ? (
          composed.template_id === 'supported' ? (
            <>
              <SummaryBullets className="summary-bullets--inverse" items={[composed.headline, ...composed.bullets]} />
              <div className="er-foot">
                <span>{composed.foot}</span>
                <span>DeepSeek narrative: {NEEDS_LIVE_WIRE}. Narrative sits outside this sentence and never writes or restates a figure.</span>
              </div>
            </>
          ) : (
            <>
              <SummaryBullets className="summary-bullets--inverse" items={summaryPoints(composed.text)} />
              <div className="er-foot"><span>{composed.foot}</span></div>
            </>
          )
        ) : (
          <SummaryBullets className="summary-bullets--inverse" items={['—']} />
        )}
      </section>

      <HeatmapRowBlock specialistId={specialistId} />
      <TrendBlock
        specialistId={specialistId}
        canJudge={canWrite}
        onMarkDvRefusal={eventId => setSheet({ kind: 'dv_refusal', eventId })}
        onCsv={onCsv}
        onPng={onPng}
      />
      <ExposureBars specialistId={specialistId} />

      <TrainerRequestList rows={requests} canTerminal={canTerminal} onMove={(request, move) => setSheet({ kind: 'terminal', request, move })} />

      <InterventionsTable
        data={interventions}
        specialistId={specialistId}
        canWrite={canWrite}
        loading={!interventions && !itvError}
        error={itvError}
        onCorrect={row => setSheet({ kind: 'correct', row })}
        onMarkNotIntervention={row => setSheet({ kind: 'not_intervention', row })}
      />

      <TrainingRecordBlock specialistId={specialistId} />
      <BelowFold specialistId={specialistId} />

      <div className="er-ctas">
        {canWrite ? (
          <div className="er-ctas-row">
            <button type="button" className="ui-btn ui-btn--secondary" onClick={() => setSheet({ kind: 'acquire' })}>Request a trainer</button>
          </div>
        ) : null}
        {canExit ? (
          <div className="er-ctas-row">
            <a className="ui-btn ui-btn--secondary" href={`#${exitEvidenceHash(specialistId)}`}>Exit evidence</a>
          </div>
        ) : null}
        <a className="ui-btn ui-btn--primary er-primary" href={`#${logHandoffHash(specialistId)}`}>Log intervention</a>
      </div>
      <span className="er-cap">
        Read-only on a phone except the hand-off buttons. Tapping Log intervention opens the offline training record with
        this person pre-ticked.
      </span>

      {sheet.kind === 'correct' ? (
        <CorrectionSheet specialistId={specialistId} row={sheet.row} onClose={() => setSheet({ kind: 'none' })} onDone={reload} />
      ) : null}
      {sheet.kind === 'not_intervention' ? (
        <NotInterventionSheet specialistId={specialistId} row={sheet.row} viewerEmail={viewerEmail} onClose={() => setSheet({ kind: 'none' })} onDone={reload} />
      ) : null}
      {sheet.kind === 'dv_refusal' ? (
        <ClinicalRefusalSheet specialistId={specialistId} eventId={sheet.eventId} viewerEmail={viewerEmail} onClose={() => setSheet({ kind: 'none' })} onDone={reload} />
      ) : null}
      {sheet.kind === 'acquire' ? (
        canWrite ? (
          <TrainerRequestSheet specialistId={specialistId} onClose={() => setSheet({ kind: 'none' })} onDone={reload} />
        ) : (
          <SheetShell overline="Trainer request" title="Not permitted" onClose={() => setSheet({ kind: 'none' })}>
            <p>Raising a trainer request needs the HMO tier or above (G-9). Your tier: {record?.viewer.tier ?? '—'}.</p>
          </SheetShell>
        )
      ) : null}
      {sheet.kind === 'terminal' ? (
        <TerminalMoveSheet specialistId={specialistId} request={sheet.request} move={sheet.move} onClose={() => setSheet({ kind: 'none' })} onDone={reload} />
      ) : null}
    </div>
  )
}
