import { SummaryBullets } from '../../components/SummaryBullets'
import { summaryPoints } from '../../lib/summary'
// DefsApp.tsx — V2-DEFS: Definitions and reconciliation (spec 217, C1).
// Route family `#definitions` / `#definitions:{metric_id}` (colon form, C6).
// Translated from specs/217-specialist-360-v2/design/V2-DEFS.html (vendored pack);
// design-gate: ignore — the pack lives under specs/…/design/, not up-tree.
//
// Live-data rules: every slot renders live or em dash; the registry (MEA-8) is
// absent today so the list renders C2's 503 detail verbatim — never invented
// rows. Reconciliation / restatements / issues serve from build_run + mig 205.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Icon } from '../../components/Icon'
import { apiDownload, ApiPostError } from '../../api/client'
import {
  DefinitionsApiError,
  closeIssue,
  exportCsvUrl,
  getReconciliation,
  listDefinitions,
  openIssue,
  type DefinitionsResponse,
  type GuardStateValue,
  type OpenIssueRow,
  type ReconciliationResponse,
} from '../../api/definitions'
import { downloadElementAsPng } from '../../lib/export-utils'
import { useV2Shell } from '../../lib/v2shell'
import { CloseIssueSheet } from './CloseIssueSheet'
import { DefinitionEntry } from './DefinitionEntry'
import { IssuesPanel } from './IssuesPanel'
import { OpenIssueSheet } from './OpenIssueSheet'
import { ReconciliationPanel } from './ReconciliationPanel'
import { DASH, asOfStamp, composeDefsSentence, fmtIst, groupByFamily, slot } from './defsHelpers'
import './defs.css'

interface Props {
  /** decoded metric id from `#definitions:{metric_id}`, or null for the list */
  metricId: string | null
}

type Sheet = { kind: 'open'; metricId: string; locked: boolean } | { kind: 'close'; issue: OpenIssueRow } | null

export default function DefsApp({ metricId }: Props): React.JSX.Element {
  const { asOf } = useV2Shell()
  const [query, setQuery] = useState('')
  const [issueMetric, setIssueMetric] = useState<string | null>(null)
  const [list, setList] = useState<DefinitionsResponse | null>(null)
  const [listError, setListError] = useState<{ status: number; detail: string } | null>(null)
  const [recon, setRecon] = useState<ReconciliationResponse | null>(null)
  const [reconError, setReconError] = useState<string | null>(null)
  const [sheet, setSheet] = useState<Sheet>(null)
  const [exportError, setExportError] = useState<string | null>(null)
  const captureRef = useRef<HTMLDivElement>(null)

  const loadList = useCallback((q: string, signal?: AbortSignal) => {
    return listDefinitions({ q: q.trim() || undefined }, signal)
      .then(r => { setList(r); setListError(null) })
      .catch(e => {
        if ((e as Error)?.name === 'AbortError') return
        setList(null)
        setListError(e instanceof DefinitionsApiError ? { status: e.status, detail: e.detail } : { status: 0, detail: String((e as Error)?.message ?? e) })
      })
  }, [])

  const loadRecon = useCallback(() => {
    return getReconciliation(8)
      .then(r => { setRecon(r); setReconError(null) })
      .catch(e => { setRecon(null); setReconError(e instanceof DefinitionsApiError ? e.detail : String((e as Error)?.message ?? e)) })
  }, [])

  useEffect(() => {
    const ac = new AbortController()
    void loadList(query, ac.signal)
    return () => ac.abort()
  }, [query, loadList])

  useEffect(() => { void loadRecon() }, [loadRecon])

  // Deep link: scroll to and expand the target entry once the list has it.
  useEffect(() => {
    if (!metricId || !list) return
    const el = document.getElementById(`def-${metricId}`)
    if (el) el.scrollIntoView({ block: 'start' })
  }, [metricId, list])

  const families = useMemo(() => groupByFamily(list?.entries ?? []), [list])
  const shown = list?.entries.length ?? 0
  const q = query.trim()
  const unknownTarget = Boolean(metricId && list && !list.entries.some(e => e.metric_id === metricId))
  const guardByMetric = useMemo(() => {
    const m: Record<string, GuardStateValue> = {}
    for (const i of recon?.open_issues ?? []) m[i.metric_id] = i.guard_state
    return m
  }, [recon])
  const testEx = list?.test_excluded
  const testExText = testEx?.specialist != null && testEx?.hubs != null
    ? `${testEx.specialist} FieldSpecialist, ${testEx.hubs} hubs`
    : `${DASH} FieldSpecialist, ${DASH} hubs`
  const asOfIso = list?.as_of ?? recon?.as_of ?? asOf?.as_of ?? null

  const onCsv = async () => {
    setExportError(null)
    try {
      await apiDownload(exportCsvUrl({ q: q || undefined }), `definitions_${asOfStamp(asOfIso)}.csv`)
    } catch (e) {
      setExportError(listError?.detail ?? String((e as Error)?.message ?? e))
    }
  }
  const onPng = async () => {
    setExportError(null)
    const el = captureRef.current
    if (!el) return
    try {
      await downloadElementAsPng(el, `definitions_${asOfStamp(asOfIso)}`, { asOf: asOfIso, footer: false })
    } catch (e) {
      setExportError(String((e as Error)?.message ?? e))
    }
  }

  return (
    <div className="defs-app" data-width="1440" data-defs-capture ref={captureRef}>
      <div className="defs-chrome">
        <div className="defs-chrome-left">
          <span className="defs-kicker">FieldSpecialist 360</span>
          <span className="defs-vrule" />
          <span className="defs-title">Definitions and reconciliation</span>
          <span className="defs-code">V2-DEFS</span>
        </div>
        <div className="defs-chrome-right">
          <span className="defs-asof">Data as of {fmtIst(asOfIso)}</span>
        </div>
      </div>

      <div className="defs-context">
        <span className="defs-context-label">Context</span>
        <span className="defs-chip">Registry: all families</span>
        <span className="defs-chip">Period: ISO weeks since 1 Jan 2026</span>
        <span className="defs-chip">Scope: National · all cities · all hubs</span>
        <span className="defs-chip">{q ? `Filters: search “${q}”` : 'Filters: none'}</span>
        <span className="defs-chip defs-chip-inset">Test entities excluded: {testExText}</span>
      </div>

      <div className="defs-verdict">
        <div className="defs-verdict-main">
          <div data-testid="defs-sentence"><SummaryBullets items={summaryPoints(composeDefsSentence(list?.sentence_slots))} /></div>
        </div>
        <div className="defs-verdict-side">
          <div className="defs-verdict-btns">
            <button type="button" className="defs-btn defs-btn-sm" onClick={onCsv}><Icon name="download" size={14} />CSV</button>
            <button type="button" className="defs-btn defs-btn-sm" onClick={onPng}><Icon name="image" size={14} />PNG</button>
          </div>
          <p className="defs-csv-note">This CSV feeds the sheet's definitions tab.</p>
          {exportError && <p className="defs-error" role="alert">{exportError}</p>}
          <button type="button" className="defs-btn defs-btn-accent" onClick={() => setSheet({ kind: 'open', metricId: metricId ?? '', locked: false })}>Open issue</button>
        </div>
      </div>

      <div className="defs-search">
        <div className="defs-search-box">
          <span className="defs-search-label">Search</span>
          <input aria-label="Search metric id, name or source table" value={query} onChange={e => setQuery(e.target.value)} />
          {query && <button type="button" className="defs-btn-link" onClick={() => setQuery('')}>clear</button>}
        </div>
        <span className="defs-result-line">
          {listError
            ? ''
            : q
              ? `${shown} of ${slot(list?.sentence_slots, 'metric-count')} metrics match “${q}”`
              : `Showing ${list ? shown : DASH} metrics`}
        </span>
      </div>

      <div className="defs-list">
        {unknownTarget && metricId && (
          <div className="defs-empty defs-stop" role="status">
            <p className="defs-empty-title">no definition for {metricId}</p>
            <p className="defs-empty-body">The registry holds every defined metric; a missing one has not been registered yet. The metric owner adds it in the registry, not on this screen.</p>
          </div>
        )}
        {listError ? (
          <div className="defs-empty defs-stop" role="alert" data-testid="defs-stop">
            <p className="defs-empty-title">{listError.status === 503 ? 'Registry not built' : `Definitions unavailable (${listError.status || 'network'})`}</p>
            <p className="defs-empty-body">
              {listError.status === 503
                ? 'The definitions list renders src/lib/wbr_metrics/registry.py and nothing else. Until MEA-8 lands there is no text to show; nothing here is substituted from the sheet script or the markdown registry.'
                : 'The definitions service did not answer. Reconciliation below still reads the nightly build result.'}
            </p>
            <p className="defs-stop-detail">{listError.detail}</p>
          </div>
        ) : families.map(fam => (
          <div key={fam.key}>
            <div className="defs-family-head">
              <p className="defs-family-label">{fam.label}</p>
              {fam.note && <span className="defs-family-note">{fam.note}</span>}
            </div>
            <div className="defs-card">
              {fam.entries.map(e => (
                <DefinitionEntry
                  key={e.metric_id}
                  entry={e}
                  target={e.metric_id === metricId}
                  onViewIssues={id => { setIssueMetric(id); document.getElementById('issues')?.scrollIntoView({ block: 'start' }) }}
                />
              ))}
            </div>
          </div>
        ))}
        {!listError && list && shown === 0 && (
          <div className="defs-empty">
            <p className="defs-empty-title">{q ? 'No metric matches that search.' : 'The registry holds no metrics.'}</p>
            <p className="defs-empty-body">The registry holds every defined metric; a missing one has not been registered yet. The metric owner adds it in the registry, not on this screen.</p>
          </div>
        )}
      </div>

      <ReconciliationPanel data={recon} error={reconError} />

      <IssuesPanel
        issues={recon?.open_issues ?? []}
        metricId={issueMetric}
        onClearFilter={() => setIssueMetric(null)}
        onOpen={() => setSheet({ kind: 'open', metricId: issueMetric ?? metricId ?? '', locked: !!issueMetric })}
        onClose={issue => setSheet({ kind: 'close', issue })}
      />

      {sheet && (
        <div className="defs-scrim" onClick={e => { if (e.target === e.currentTarget) setSheet(null) }}>
          <div className="defs-sheet" role="dialog" aria-modal="true" aria-label={sheet.kind === 'open' ? 'Open issue against a metric' : 'Close issue'}>
            <div className="defs-sheet-head">
              <p className="defs-h2">{sheet.kind === 'open' ? 'Open issue against a metric' : 'Close issue'}</p>
              <button type="button" className="defs-btn-link" onClick={() => setSheet(null)}>Close</button>
            </div>
            {sheet.kind === 'open' ? (
              <OpenIssueSheet
                metricId={sheet.metricId}
                metricLocked={sheet.locked}
                onSave={async (id, description) => {
                  try {
                    await openIssue(id, description)
                  } catch (e) {
                    throw new Error(e instanceof ApiPostError ? e.message : String((e as Error)?.message ?? e))
                  }
                  setSheet(null)
                  await Promise.all([loadRecon(), loadList(query)])
                }}
                onCancel={() => setSheet(null)}
              />
            ) : (
              <CloseIssueSheet
                issue={sheet.issue}
                guardState={guardByMetric[sheet.issue.metric_id] ?? sheet.issue.guard_state ?? 'not-computed'}
                onConfirm={async () => {
                  try {
                    await closeIssue(sheet.issue.issue_id)  // 200, or 409 with the server detail — never treated as success
                  } catch (e) {
                    throw new Error(e instanceof ApiPostError ? e.message : String((e as Error)?.message ?? e))
                  }
                  setSheet(null)
                  await Promise.all([loadRecon(), loadList(query)])
                }}
                onCancel={() => setSheet(null)}
              />
            )}
          </div>
        </div>
      )}
    </div>
  )
}
