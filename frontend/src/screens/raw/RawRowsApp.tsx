import { SummaryBullets } from '../../components/SummaryBullets'
// RawRowsApp.tsx — the single raw-rows surface (#rows, #rows/{filters-token}); spec 217
// V2-RAW C1 + C6. Eleven entry points land here through lib/drill.ts; this file is the
// only consumer of parseDrillToken. Desktop 1440 only (R64) — no max-width rule in raw.css.
//
// Data: GET /specialist-360/v1/rows (api/rows.ts). No fixture data on this path: the fact
// table absent renders the server's 503 STOP string, never a fallback list.
//
// design-gate: ignore — pixel translation of the vendored artboard
// specs/217-specialist-360-v2/design/V2-RAW.html (chrome · context chips · verdict · saved
// filters · table · definitions); no new design.
import { useEffect, useMemo, useRef, useState } from 'react'
import { apiDownload } from '../../api/client'
import {
  EXPORT_PURPOSES,
  logPngExport,
  rowsCsvUrl,
  rowsListUrl,
  rowKey,
  useRows,
  type ExportPurpose,
  type RowsQuery,
  type RowsResponse,
} from '../../api/rows'
import { drillHref, parseDrillToken, type DrillContext } from '../../lib/drill'
import { downloadElementAsPng } from '../../lib/export-utils'
import { apiScopeValue, useV2Shell } from '../../lib/v2shell'
import { COLUMN_COUNT } from './rawColumns'
import { RawRowsTable } from './RawRowsTable'
import { RowExpansion } from './RowExpansion'
import {
  EM_DASH,
  EMPTY_STATE_TEXT,
  NEEDS_LIVE_WIRE,
  exportBasename,
  fmtAsOfIST,
  fmtN,
  formatFilters,
  paginationText,
  rawFooterLines,
  sentenceParts,
  tableTitle,
} from './rawHelpers'
import './raw.css'
import { FleetRows } from '../fleet/FleetRows'

const PAGE_SIZE = 50
const SORT_LABEL: Record<string, string> = {
  e_date_desc: 'sorted by event date, newest first',
  e_date_asc: 'sorted by event date, oldest first',
  nps_asc: 'sorted by NPS, lowest first',
  created_desc: 'sorted by created time, newest first',
}

function firstOfThisMonth(): string {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-01`
}

/** No token → the general list: persona-default scope, completed orders this month. */
function standaloneContext(scope: string): DrillContext {
  return { metric_id: 'orders-completed', side: 'denominator', scope, period_type: 'month', period_start: firstOfThisMonth(), filters: {} }
}

function parseSub(sub: string): { ctx: DrillContext | null; parseError: string | null; drilled: boolean } {
  if (!sub.startsWith('/') || sub.length < 2) return { ctx: null, parseError: null, drilled: false }
  try {
    return { ctx: parseDrillToken(decodeURIComponent(sub.slice(1))), parseError: null, drilled: true }
  } catch (e) {
    return { ctx: null, parseError: String((e as Error)?.message ?? e), drilled: true }
  }
}

export default function RawRowsApp({ sub }: { sub: string }): React.JSX.Element {
  if (sub.startsWith('/fleet-coverage/')) return <FleetRows key={sub} kind="coverage" token={sub.slice('/fleet-coverage/'.length)} />
  if (sub.startsWith('/fleet-active/')) return <FleetRows key={sub} kind="active" token={sub.slice('/fleet-active/'.length)} />
  return <OrderRawRowsApp sub={sub} />
}

function OrderRawRowsApp({ sub }: { sub: string }): React.JSX.Element {
  const { shell, scope: shellScope } = useV2Shell()
  const parsed = useMemo(() => parseSub(sub), [sub])
  const personaScope = apiScopeValue(shellScope, shell?.scope.city ?? null, shell?.identity?.specialist_id ?? null) ?? 'national'
  const ctx = parsed.ctx ?? standaloneContext(personaScope)

  const [paging, setPaging] = useState({ key: '', page: 1 })
  const [sort, setSort] = useState('e_date_desc')
  const [q, setQ] = useState('')
  const [purpose, setPurpose] = useState<ExportPurpose | ''>('')
  const [exportNote, setExportNote] = useState<string | null>(null)
  const [expanded, setExpanded] = useState<string | null>(null)
  const [defsOpen, setDefsOpen] = useState(false)
  const criteria = JSON.stringify([ctx, q, sort])
  const page = paging.key === criteria ? paging.page : 1
  const setPage = (next: number) => setPaging({ key: criteria, page: next })

  const query: RowsQuery = { ...ctx, q: q || undefined, sort, page, page_size: PAGE_SIZE }
  const url = parsed.parseError ? null : rowsListUrl(query)
  const { data, loading, error, savedFilters = [] } = useRows(url)
  const knownFilters = data?.saved_filters ?? savedFilters
  const missingActive = (ctx.saved_filter?.split(',') ?? []).filter(key => !knownFilters.some(sf => sf.key === key))
  const filterOptions = [...knownFilters, ...missingActive.map(key => ({ key, label: key.replaceAll('_', ' '), wire_state: 'live', reason: null }))]
  const [selection, setSelection] = useState<{ url: string | null; keys: Set<string> }>({ url: null, keys: new Set() })
  const selected = selection.url === url ? selection.keys : new Set<string>()
  const selectedRows = data?.rows.filter(r => selected.has(rowKey(r))) ?? []
  useEffect(() => {
    setSelection({ url, keys: new Set() })
    setExpanded(null)
  }, [url])
  const selectRow = (key: string) => {
    const keys = new Set(selected)
    if (keys.has(key)) keys.delete(key)
    else keys.add(key)
    setSelection({ url, keys })
  }

  const pngRef = useRef<HTMLDivElement>(null)

  const go = (next: DrillContext) => {
    setPage(1)
    setExpanded(null)
    location.hash = drillHref(next)
  }
  const flipSide = (side: 'numerator' | 'denominator') => go({ ...ctx, side })
  const activeSaved = ctx.saved_filter?.split(',') ?? []
  const toggleSaved = (key: string) => go({ ...ctx, saved_filter: (activeSaved.includes(key) ? activeSaved.filter(k => k !== key) : [...activeSaved, key]).join(',') || undefined })

  const onCsv = () => {
    if (!data || loading) return
    if (!purpose) {
      setExportNote('Choose a purpose before exporting — every export is access-logged with one.')
      return
    }
    setExportNote(null)
    apiDownload(rowsCsvUrl(query, purpose, selectedRows.map(({ request_id, specialist_id }) => ({ request_id, specialist_id }))), `${exportBasename(data.context)}.csv`).catch(e =>
      setExportNote(`CSV export failed: ${String((e as Error)?.message ?? e)}`),
    )
  }
  const onPng = async () => {
    if (!pngRef.current || !data) return
    if (!purpose) {
      setExportNote('Choose a purpose before exporting — every export is access-logged with one.')
      return
    }
    setExportNote(null)
    try {
      await logPngExport({
        kind: 'png',
        purpose,
        metric_id: data.context.metric_id,
        side: data.context.side,
        scope: data.context.scope,
        period_label: data.context.period_label,
        filters: formatFilters(data.context),
      })
      // footer:false — the shared footer is the TrainingAcademy ladder legend; this screen
      // renders its own stamp (rawFooterLines) inside the captured block.
      await downloadElementAsPng(pngRef.current, `${exportBasename(data.context)}.png`, { footer: false })
    } catch (e) {
      setExportNote(`PNG export failed: ${String((e as Error)?.message ?? e)}`)
    }
  }

  return (
    <div className="raw-app" data-width="1440">
      <div className="raw-artboard" ref={pngRef}>
        <Chrome data={data} />
        {data ? <ContextChips data={data} /> : null}

        {data?.degraded ? (
          <div className="raw-banner raw-banner-danger" role="alert">
            <strong>{data.degraded.state_alias} ({data.degraded.state_code})</strong> — {data.degraded.message}
            {data.degraded.partitions.length ? ` · partitions: ${data.degraded.partitions.join(', ')}` : ''}. The rows below are incomplete, not empty.
          </div>
        ) : null}
        {data?.inactive_note ? (
          <div className="raw-banner">
            {data.inactive_note} · <a href="#governance">Governance</a>
          </div>
        ) : null}
        {data?.superseded_note ? <div className="raw-banner">{data.superseded_note}</div> : null}

        <Verdict data={data} side={ctx.side} selectionCount={selectedRows.length} loading={loading} onFlip={flipSide} onCsv={onCsv} onPng={onPng} purpose={purpose} setPurpose={setPurpose} exportNote={exportNote} />

        {filterOptions.length ? (
          <div className="raw-saved">
            <span className="raw-eyebrow-inline">Saved filters</span>
            {filterOptions.map(sf => {
              const active = activeSaved.includes(sf.key)
              const unwired = sf.wire_state === 'needs_live_wire'
              return (
                <button
                  key={sf.key}
                  type="button"
                  className={`raw-chip-btn${active ? ' raw-chip-on' : ''}${unwired ? ' raw-chip-dashed' : ''}`}
                  aria-pressed={active}
                  aria-disabled={unwired && !active}
                  title={unwired ? sf.reason ?? undefined : undefined}
                  onClick={() => (unwired && !active ? setExportNote(sf.reason) : toggleSaved(sf.key))}
                >
                  {sf.label}
                </button>
              )
            })}
            {filterOptions.some(sf => sf.wire_state === 'needs_live_wire') ? <span className="raw-mono raw-danger" title="Missing source data means the count is unknown, not zero.">{NEEDS_LIVE_WIRE}</span> : null}
          </div>
        ) : null}

            <div className="raw-controls">
              <label className="raw-control">
                Search
                <input
                  type="search"
                  value={q}
                  placeholder="request id, emp id, name"
                  onChange={e => {
                    setQ(e.target.value)
                    setPage(1)
                  }}
                />
              </label>
              <label className="raw-control">
                Sort
                <select value={sort} onChange={e => setSort(e.target.value)}>
                  {Object.entries(SORT_LABEL).map(([k, v]) => (
                    <option key={k} value={k}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
              <div className="raw-pager">
                <button type="button" className="raw-btn" disabled={loading || page <= 1} onClick={() => setPage(page - 1)}>
                  Previous
                </button>
                <button type="button" className="raw-btn" disabled={loading || !data || page * PAGE_SIZE >= data.total_rows} onClick={() => setPage(page + 1)}>
                  Next
                </button>
              </div>
            </div>

        {parsed.parseError ? (
          <div className="raw-stop">
            <p className="raw-stop-title">This link cannot be read.</p>
            <p className="raw-stop-body">{parsed.parseError}</p>
          </div>
        ) : null}

        {error ? (
          <div className="raw-stop" role="alert">
            <p className="raw-stop-title">
              {error.status === 503 ? 'STOP — the data behind this screen is not available.' : `Request failed${error.status ? ` (${error.status})` : ''}.`}
            </p>
            <p className="raw-stop-body">{error.detail ?? error.message}</p>
            {error.reason === 'needs_live_wire' ? <p className="raw-mono raw-danger">{NEEDS_LIVE_WIRE}. Missing source data means the count is unknown, not zero.</p> : null}
          </div>
        ) : null}

        {loading && !data ? <p className="raw-loading">Loading rows {EM_DASH}</p> : null}

        {data && data.rows.length === 0 && !data.degraded ? (
          <div className="raw-empty-state">
            <p className="raw-empty-title">No rows match.</p>
            <p className="raw-empty-body">
              {EMPTY_STATE_TEXT.slice('No rows match. '.length)} {data.context.scope_label} has {fmtN(data.context.denominator_n)}{' '}
              {String(data.context.sentence_slots['denominator-phrase'] ?? 'rows')} in {data.context.period_label}: widen the date range, clear the saved filter, or check the metric definition.
            </p>
            <p className="raw-small">
              <a href={data.context.definition_url}>Definitions: {data.context.metric_label}</a>
            </p>
          </div>
        ) : null}

        {data && (data.rows.length > 0 || data.degraded) ? (
          <div>
            <div className="raw-table-head">
              <p className="raw-table-title">{tableTitle(data.context)}</p>
              <p className="raw-pagination">
                {paginationText(data.page, data.page_size, data.total_rows, data.rows.length, COLUMN_COUNT)} · {SORT_LABEL[sort]}
              </p>
            </div>
            <RawRowsTable rows={data.rows} expandedRequestId={expanded} onExpand={id => setExpanded(prev => (prev === id ? null : id))} selected={selected} onSelect={selectRow} onSelectPage={() => setSelection({ url, keys: selectedRows.length === data.rows.length ? new Set() : new Set(data.rows.map(rowKey)) })} />
            <div className="raw-table-foot">
              <span className="raw-muted">Scroll the table sideways to reach the Cohort and PII groups; the page never scrolls sideways.</span>
              <span className="raw-faint">Em dash = value not recorded at source. No figure on this screen is invented.</span>
            </div>
            <div className="raw-png-footer">
              {rawFooterLines(data.context).map(line => (
                <span key={line}>{line}</span>
              ))}
            </div>
          </div>
        ) : null}
      </div>

      {data && expanded ? (
        (() => {
          const idx = data.rows.findIndex(r => r.request_id === expanded)
          return idx >= 0 ? <RowExpansion row={data.rows[idx]} index={idx} onCollapse={() => setExpanded(null)} /> : null
        })()
      ) : null}

      <div className="raw-defs" id="definitions">
        <button type="button" className="raw-defs-toggle" onClick={() => setDefsOpen(o => !o)} aria-expanded={defsOpen}>
          <span>Definitions</span>
          <span className="raw-muted raw-small">{defsOpen ? 'Hide' : 'Show'}</span>
        </button>
        {defsOpen && data ? (
          <div className="raw-defs-grid">
            <div>
              <p className="raw-def-term">
                <a href={data.context.definition_url}>{data.context.metric_label}</a>
              </p>
              <p className="raw-def-body">
                Numerator: {String(data.context.sentence_slots['numerator-phrase'] ?? EM_DASH)}. Denominator: {String(data.context.sentence_slots['denominator-phrase'] ?? EM_DASH)}. Rates are suppressed below 30 completed orders and read “n too low”. The full definition, with the side predicate this list ran, is on the Definitions screen.
              </p>
            </div>
            <div>
              <p className="raw-def-term">Test entities</p>
              <p className="raw-def-body">
                Excluded once at the fact table, not by a name pattern on any screen. Currently excluded: {fmtN(data.context.test_excluded.specialist)} FieldSpecialist, {fmtN(data.context.test_excluded.hubs)} hubs.
              </p>
            </div>
            <div>
              <p className="raw-def-term">Provisional period</p>
              <p className="raw-def-body">
                The latest period stays provisional until the month closes and late surveys land.{data.context.is_provisional ? ` ${data.context.period_label} is provisional.` : ''}
              </p>
            </div>
            <div>
              <p className="raw-def-term">Numerator and denominator</p>
              <p className="raw-def-body">
                The same columns and the same filters; only the side predicate changes. Both sides are drillable separately, and the CSV header and filename carry the side.
              </p>
            </div>
          </div>
        ) : null}
      </div>
    </div>
  )
}

function Chrome({ data }: { data: RowsResponse | null }): React.JSX.Element {
  const ctx = data?.context
  return (
    <div className="raw-chrome">
      <div className="raw-chrome-left">
        <span className="raw-eyebrow-inline">FieldSpecialist 360</span>
        <span className="raw-vrule" aria-hidden="true" />
        <span className="raw-chrome-title">Raw rows</span>
        <span className="raw-mono raw-faint">V2-RAW</span>
      </div>
      <div className="raw-chrome-right">
        <span className="raw-muted raw-small">Data as of {ctx ? fmtAsOfIST(ctx.as_of) : EM_DASH} IST</span>
        {ctx?.is_provisional ? <span className="raw-pill-accent">{ctx.period_label} provisional</span> : null}
      </div>
    </div>
  )
}

function ContextChips({ data }: { data: RowsResponse }): React.JSX.Element {
  const ctx = data.context
  return (
    <div className="raw-context">
      <span className="raw-eyebrow-inline">Context</span>
      <span className="raw-chip">
        Metric: {ctx.metric_label} <a href={ctx.definition_url}>def</a>
      </span>
      <span className="raw-chip">Period: {ctx.period_label}</span>
      <span className="raw-chip">Scope: {ctx.scope_label}</span>
      <span className="raw-chip">Side: {ctx.side}</span>
      <span className="raw-chip">Filters: {formatFilters(ctx)}</span>
      <span className="raw-chip raw-chip-inset">
        Test entities excluded: {fmtN(ctx.test_excluded.specialist)} FieldSpecialist, {fmtN(ctx.test_excluded.hubs)} hubs
      </span>
      {ctx.is_provisional ? <span className="raw-chip raw-chip-inset">provisional</span> : null}
    </div>
  )
}

interface VerdictProps {
  data: RowsResponse | null
  side: 'numerator' | 'denominator'
  selectionCount: number
  loading: boolean
  onFlip: (side: 'numerator' | 'denominator') => void
  onCsv: () => void
  onPng: () => void
  purpose: ExportPurpose | ''
  setPurpose: (p: ExportPurpose | '') => void
  exportNote: string | null
}

function Verdict({ data, side, selectionCount, loading, onFlip, onCsv, onPng, purpose, setPurpose, exportNote }: VerdictProps): React.JSX.Element {
  const slots = data?.context.sentence_slots ?? {}
  const { headline, bullets } = sentenceParts(slots)
  return (
    <div className="raw-verdict">
      <div className="raw-verdict-text">
        <SummaryBullets items={[headline, ...bullets]} />
        <p className="raw-verdict-note">
          Rate floor: rates suppressed below 30 completed orders.{data?.context.is_provisional ? ` ${data.context.period_label} is provisional until the month closes.` : ''} Every figure above is a registry slot; a slot without a value renders as an em dash.
        </p>
      </div>
      <div className="raw-verdict-actions">
        <div className="raw-segmented" role="group" aria-label="Side">
          <button type="button" className={side === 'numerator' ? 'raw-seg-on' : ''} aria-pressed={side === 'numerator'} onClick={() => onFlip('numerator')}>
            Numerator ({data ? fmtN(data.context.numerator_n) : EM_DASH})
          </button>
          <span className="raw-seg-rule" aria-hidden="true" />
          <button type="button" className={side === 'denominator' ? 'raw-seg-on' : ''} aria-pressed={side === 'denominator'} onClick={() => onFlip('denominator')}>
            Denominator ({data ? fmtN(data.context.denominator_n) : EM_DASH})
          </button>
        </div>
        <div className="raw-export-row">
          <label className="raw-control raw-control-inline">
            Purpose
            <select value={purpose} onChange={e => setPurpose(e.target.value as ExportPurpose | '')} aria-label="Export purpose">
              <option value="">choose</option>
              {EXPORT_PURPOSES.map(p => (
                <option key={p} value={p}>
                  {p}
                </option>
              ))}
            </select>
          </label>
          <button type="button" className="raw-btn" disabled={!data || loading} onClick={onCsv}>
            {selectionCount ? `CSV · selected (${selectionCount})` : 'CSV · current page'}
          </button>
          <button type="button" className="raw-btn" disabled={!data || loading} onClick={onPng}>
            PNG
          </button>
        </div>
        {exportNote ? <p className="raw-small raw-danger raw-export-note">{exportNote}</p> : null}
      </div>
    </div>
  )
}
