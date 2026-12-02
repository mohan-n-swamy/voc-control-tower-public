import { SummaryBullets } from '../../components/SummaryBullets'
// V2-WAVES screen (spec 217, C1/C2) — pixel source: design/V2-WAVES.html.
// The cohort owner's write surface: create a wave, confirm members, track
// completion, close. Desktop 1440 only (R64). Every figure on this screen is
// live endpoint data or an em dash — no fixtures, no invented copy.
import { useEffect, useMemo, useRef, useState } from 'react'
import { useApi } from '../../api/client'
import { downloadElementAsPng } from '../../lib/export-utils'
import { rankOf, useV2Shell } from '../../lib/v2shell'
import {
  closeWave,
  confirmMember,
  coverageUrl,
  downloadCoverageCsv,
  downloadMembersCsv,
  getCoverageRows,
  rosterAppend,
  waveDetailUrl,
  wavesListUrl,
  type CoverageLine,
  type CoverageResponse,
  type CoverageRowsQuery,
  type CoverageRowsResponse,
  type WaveDetailResponse,
  type WaveListResponse,
  type WaveMember,
  type WaveRow,
} from '../../api/waves'
import { CloseWaveConfirm } from './CloseWaveConfirm'
import { ClosedWaveArchive } from './ClosedWaveArchive'
import { CreateWaveSheet } from './CreateWaveSheet'
import { NotSelectedDialog } from './NotSelectedDialog'
import { RosterUploadSheet } from './RosterUploadSheet'
import { WaveCourseSheet } from './WaveCourseSheet'
import { readWaveNomination, type WaveNomination } from './waveNomination'
import { BADGE_CLASS, composeVerdictLines, composeWaveSentence, fmtDay, pctCell, value, waveLogHref } from './wavesHelpers'
import './waves.css'

const STATE_BADGE: Record<string, string> = {
  Draft: 'wv-badge-neutral',
  Open: 'wv-badge-card',
  Trained: 'wv-badge-accent',
  Closed: 'wv-badge-success',
}

function isoWeekOf(d: Date): string {
  const t = new Date(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()))
  t.setUTCDate(t.getUTCDate() + 4 - (t.getUTCDay() || 7))
  const yearStart = new Date(Date.UTC(t.getUTCFullYear(), 0, 1))
  const week = Math.ceil(((t.getTime() - yearStart.getTime()) / 86400000 + 1) / 7)
  return `${t.getUTCFullYear()}-W${String(week).padStart(2, '0')}`
}

function CoverageCells({ line, onRows }: { line: CoverageLine; onRows: (q: Omit<CoverageRowsQuery, 'scope' | 'period'>) => void }): React.JSX.Element {
  const drill = (stream: 'mple' | 'offline', side: 'numerator' | 'denominator') => (
    <a href="#waves" onClick={e => { e.preventDefault(); onRows({ line: line.line_code, collection_mode: line.collection_mode, stream, side }) }}>
      → {side === 'numerator' ? 'num' : 'den'}
    </a>
  )
  return (
    <>
      {line.mple_applicable
        ? <td className="wv-num wv-faint">{pctCell(line.certified_mple_pct, line.certified_mple_num, line.certified_mple_den)}</td>
        : <td className="wv-num wv-cell-caption">not applicable, in-person item</td>}
      {line.line_code === 'at_home_in_person'
        ? <td className="wv-num wv-faint">{value(line.at_home_in_person_count)} attendance rows</td>
        : line.offline_applicable
          ? <td className="wv-num wv-faint">{pctCell(line.certified_offline_pct, line.certified_offline_num, line.certified_offline_den)}</td>
          : <td className="wv-num wv-cell-caption">not applicable, online item</td>}
      <td className="wv-num wv-faint">{value(line.in_one_stream_only_n)}</td>
      <td className="wv-num wv-faint">{value(line.rostered_idle_n)}</td>
      <td className="wv-num wv-cell-caption" style={{ whiteSpace: 'nowrap' }}>
        {line.mple_applicable ? drill('mple', 'numerator') : drill('offline', 'numerator')} · {line.mple_applicable ? drill('mple', 'denominator') : drill('offline', 'denominator')}
      </td>
    </>
  )
}

function MemberRow({ m, canWrite, onConfirm, onNotSelect }: {
  m: WaveMember
  canWrite: boolean
  onConfirm: (m: WaveMember) => void
  onNotSelect: (m: WaveMember) => void
}): React.JSX.Element {
  const idle = m.draws_n === 0
  const decision = (() => {
    if (m.state_code === 2210) {
      if (!canWrite) return <span className="wv-cell-caption">awaiting decision</span>
      return (
        <span className="wv-actions">
          <button type="button" className={idle ? 'ui-btn ui-btn--secondary ui-btn--sm' : 'ui-btn ui-btn--primary ui-btn--sm'} onClick={() => onConfirm(m)}>Confirm</button>
          <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" onClick={() => onNotSelect(m)}>Not selected</button>
        </span>
      )
    }
    if (m.state_code === 2220) return <span className="ui-badge wv-badge-card">Confirmed</span>
    if (m.state_code === 2230) return <span className="ui-badge wv-badge-card">Not selected · natural comparator</span>
    if (m.state_code === 2240) return <span className="ui-badge wv-badge-neutral">Not selected · exited</span>
    if (m.state_code === 2250) return <span className="ui-badge wv-badge-success">Archived</span>
    return <span className="wv-cell-caption">{m.state_code}</span>
  })()
  return (
    <>
      <tr className={idle ? 'wv-row-idle' : undefined}>
        <td className="wv-strong">
          {value(m.name)} <span className="wv-mono">EMP {value(m.emp_id)} · FieldSpecialist {m.specialist_id}</span>
          {m.previously_in_cohort && <> <span className="ui-badge wv-badge-neutral">Previously in cohort</span></>}
          {m.late_joiner && <> <span className="ui-badge wv-badge-accent" title="Joined after the baseline window opened — in the wave, excluded from before/after measurement (R-6).">Late joiner</span></>}
        </td>
        <td className="wv-faint">{value(m.hub)}</td>
        <td className="wv-faint">{value(m.city)}</td>
        {idle
          ? <td className="wv-num wv-cell-caption">no draws</td>
          : <td className="wv-num wv-faint">{value(m.draws_n)}</td>}
        {m.n_too_low && m.baseline_rate === null
          ? <td className="wv-num wv-cell-hatched wv-cell-hatched-card">n too low</td>
          : <td className="wv-num wv-faint">{value(m.baseline_rate)}</td>}
        <td className={idle ? 'wv-cell-caption' : 'wv-faint'}>{idle ? 'rostered, idle in the window' : value(m.reason)}</td>
        {m.mple_completion === null
          ? <td className="wv-faint">—</td>
          : m.mple_completion.status === 'completed'
            ? <td className="wv-faint">completed on {fmtDay(m.mple_completion.completed_on)}</td>
            : <td className="wv-cell-danger">outstanding</td>}
        {m.offline_attendance
          ? <td className="wv-faint">{m.offline_attendance.attended === false ? 'absent on' : 'attended on'} {fmtDay(m.offline_attendance.attended_on)} · {m.offline_attendance.score != null ? `${m.offline_attendance.score} of ${value(m.offline_attendance.max_score)}` : '—'} · {m.offline_attendance.result ?? 'not assessed'}</td>
          : <td className="wv-cell-hatched">no offline session yet</td>}
        <td className="wv-num">{decision}</td>
      </tr>
      {m.state_code === 2220 && (
        <tr className="wv-subrow wv-subrow--success">
          <td colSpan={9}>confirmed by {value(m.confirmed_by)} on {fmtDay(m.confirmed_at)} · append-only, a correction supersedes rather than edits</td>
        </tr>
      )}
      {(m.state_code === 2230 || m.state_code === 2240) && (
        <tr className="wv-subrow">
          <td colSpan={9}>not selected by {value(m.confirmed_by)} on {fmtDay(m.left_at)} · reason recorded: {value(m.not_selected_reason_text ?? m.not_selected_reason_code)}</td>
        </tr>
      )}
    </>
  )
}

export default function WavesApp({ waveId }: { waveId: number | null }): React.JSX.Element {
  const { shell, scope: shellScope } = useV2Shell()
  const city = shell?.scope.city ?? null
  const scopeParam = shellScope === 'city' && city ? city : 'national'
  return <WavesContent key={scopeParam} waveId={waveId} shell={shell} shellScope={shellScope} city={city} scopeParam={scopeParam} />
}

function WavesContent({ waveId, shell, shellScope, city, scopeParam }: {
  waveId: number | null
  shell: ReturnType<typeof useV2Shell>['shell']
  shellScope: ReturnType<typeof useV2Shell>['scope']
  city: string | null
  scopeParam: string
}): React.JSX.Element {
  const now = new Date()
  const [period, setPeriod] = useState('30d')
  const [showCreate, setShowCreate] = useState(false)
  const [showUpload, setShowUpload] = useState(false)
  const [showClose, setShowClose] = useState(false)
  const [showCourse, setShowCourse] = useState(false)
  const [createFromCandidates, setCreateFromCandidates] = useState(false)
  const [notSelecting, setNotSelecting] = useState<WaveMember | null>(null)
  const [hash, setHash] = useState(location.hash)
  const [nomination, setNomination] = useState<WaveNomination | null>(null)
  const [nominationError, setNominationError] = useState<string | null>(null)
  const [selectedCandidates, setSelectedCandidates] = useState<number[]>([])
  const [targetWaveId, setTargetWaveId] = useState('')
  const [addingCandidates, setAddingCandidates] = useState(false)
  const addingRef = useRef(false)
  const [rowsPanel, setRowsPanel] = useState<CoverageRowsResponse | 'loading' | null>(null)
  const [rowsPage, setRowsPage] = useState(1)
  const rowsRequest = useRef<AbortController | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const membersRef = useRef<HTMLDivElement>(null)
  const email = shell?.identity.email ?? ''
  useEffect(() => {
    const changed = () => setHash(location.hash)
    window.addEventListener('hashchange', changed)
    return () => window.removeEventListener('hashchange', changed)
  }, [])
  useEffect(() => {
    if (!email) return
    const result = readWaveNomination(hash, email, { getItem: key => window.sessionStorage.getItem(key) })
    setNomination(result.nomination)
    setNominationError(result.error)
    setSelectedCandidates(result.nomination?.candidates.map(c => c.specialist_id) ?? [])
    setTargetWaveId('')
  }, [hash, email])

  const list = useApi<WaveListResponse>(wavesListUrl(scopeParam))
  const selectedId = waveId ?? list.data?.waves[0]?.wave_id ?? null
  const detail = useApi<WaveDetailResponse>(selectedId ? waveDetailUrl(selectedId) : null)
  const coverage = useApi<CoverageResponse>(coverageUrl(scopeParam, period))
  useEffect(() => {
    setRowsPanel(null)
    setRowsPage(1)
    return () => { rowsRequest.current?.abort() }
  }, [scopeParam, period])

  const listCurrent = !!list.data && !list.loading && !list.error
  const listData = listCurrent ? list.data : null
  const detailCurrent = listCurrent && !!detail.data && !detail.loading && !detail.error && detail.data.wave.wave_id === selectedId
  const currentDetail = detailCurrent ? detail.data : null
  const canWrite = currentDetail?.can_write ?? listData?.can_write ?? false
  const asOf = currentDetail ? currentDetail.as_of : listData?.as_of ?? null
  const blockedOn = useMemo(() => {
    const all = [...(listData?.blocked_on ?? []), ...(currentDetail?.blocked_on ?? []), ...(coverage.data?.blocked_on ?? [])]
    return [...new Set(all)]
  }, [listData, currentDetail, coverage.data])
  const wave = currentDetail?.wave ?? null
  const editable = !!wave && [2110, 2120].includes(wave.state_code)
  const targetWaves = (listData?.waves ?? []).filter(w => [2110, 2120].includes(w.state_code) &&
    (!nomination?.cohort_type || w.cohort_type === nomination.cohort_type))
  const targetId = targetWaves.some(w => String(w.wave_id) === targetWaveId)
    ? targetWaveId
    : String(targetWaves.find(w => w.wave_id === selectedId)?.wave_id ?? targetWaves[0]?.wave_id ?? '')
  const members = currentDetail?.members ?? []
  const closedWaves = useMemo(() => (listData?.waves ?? []).filter(w => w.state_code === 2150), [listData])
  const isHmoView = (listData?.hmo_scope_hub_ids ?? null) !== null
  const lateJoiners = currentDetail?.late_joiners ?? null

  useEffect(() => {
    setShowUpload(false)
    setShowCourse(false)
    setShowClose(false)
    setNotSelecting(null)
  }, [selectedId])

  const refresh = () => { list.retry(); detail.retry() }

  function checkNomination() {
    const current = readWaveNomination(location.hash, email, { getItem: key => window.sessionStorage.getItem(key) })
    if (current.error || !current.nomination || !selectedCandidates.length ||
        selectedCandidates.some(id => !current.nomination!.candidates.some(c => c.specialist_id === id))) {
      throw new Error(current.error ?? 'Review a candidate list before adding members.')
    }
  }
  function consumedNomination() {
    if (nomination?.storage_key) {
      try { sessionStorage.removeItem(nomination.storage_key) } catch { /* append is replay-safe */ }
    }
  }
  async function addCandidates() {
    const target = targetWaves.find(w => String(w.wave_id) === targetId)
    if (addingRef.current || !canWrite || !listCurrent || !target || !selectedCandidates.length) return
    addingRef.current = true
    setAddingCandidates(true)
    setActionError(null)
    try {
      checkNomination()
      await rosterAppend(target.wave_id, selectedCandidates, 'screen_nominated')
      consumedNomination()
      location.hash = `#waves:${target.wave_id}`
      refresh()
    } catch (e) {
      setActionError((e as Error).message)
    } finally {
      addingRef.current = false
      setAddingCandidates(false)
    }
  }

  async function doConfirm(m: WaveMember) {
    if (!detailCurrent || !selectedId || !canWrite || !editable) return
    setActionError(null)
    try {
      await confirmMember(selectedId, m.member_id)
      refresh()
    } catch (e) {
      setActionError(String((e as Error)?.message ?? e))
    }
  }

  async function exportPng() {
    if (!detailCurrent || !membersRef.current) return
    await downloadElementAsPng(membersRef.current, `waves-chase-${selectedId ?? 'list'}.png`, {
      asOf: asOf ?? undefined,
      levels: [],
    })
  }

  async function openRows(q: Omit<CoverageRowsQuery, 'scope' | 'period'>) {
    rowsRequest.current?.abort()
    const ctrl = new AbortController()
    rowsRequest.current = ctrl
    setRowsPage(1)
    setRowsPanel('loading')
    try {
      const rows = await getCoverageRows({ ...q, scope: scopeParam, period }, ctrl.signal)
      if (!ctrl.signal.aborted) setRowsPanel(rows)
    } catch {
      if (!ctrl.signal.aborted) setRowsPanel(null)
    }
  }

  const waveTitle = wave ? `${wave.badge_label} wave ${wave.wave_no}` : '—'
  const verdict = currentDetail ? composeVerdictLines(currentDetail.sentence_slots) : null

  function scopeStripText(): React.JSX.Element {
    return (
      <strong>
        {shellScope === 'city' && city ? `National · ${city} (city)` : `National · ${city ?? '—'} (city)`} · your hubs ({listData?.hmo_scope_hub_ids?.length ?? '—'})
      </strong>
    )
  }

  return (
    <div className="waves-app" data-width="1440">
      <header className="wv-topbar">
        <div className="wv-topbar-left">
          <img src={`${import.meta.env.BASE_URL}assets/phonebook-brand/logo-horizontal-color.png`} alt="Northstar Operations" />
          <span className="wv-crumb-app">FieldSpecialist 360</span>
          <span className="wv-crumb-sep">/</span>
          <span className="wv-crumb-here">Cohorts and waves</span>
        </div>
        <div className="wv-topbar-right">
          <span className="wv-role">{canWrite ? 'Cohort owner' : isHmoView ? 'HMO · read-only memberships' : 'Read-only'}</span>
          {canWrite && <button type="button" className="ui-btn ui-btn--primary ui-btn--sm" onClick={() => { setCreateFromCandidates(false); setShowCreate(true) }}>Create wave</button>}
        </div>
      </header>

      <div className="wv-scopebar">
        <div className="wv-scopebar-left">
          <span className="wv-scope-item">Scope {scopeStripText()}</span>
          <span className="wv-scope-divider" />
          <span className="wv-scope-item">Period <strong>selection window {fmtDay(wave?.selection_window_start)} to {fmtDay(wave?.selection_window_end)}</strong></span>
          <span className="wv-scope-divider" />
          <span className="wv-scope-item">Filters <strong>cohort type {value(wave?.cohort_type)} · wave {value(wave?.wave_no)}</strong></span>
          <span className="wv-scope-divider" />
          <span className="wv-scope-item">Data as of <strong>{asOf ? fmtDay(asOf) : '—'}</strong></span>
          {currentDetail?.provisional === true && <span className="ui-badge wv-badge-accent">Selection window provisional</span>}
        </div>
        <div className="wv-scopebar-right">
          <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" disabled={!detailCurrent} onClick={() => detailCurrent && selectedId && downloadMembersCsv(selectedId)}>CSV · members</button>
          <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" disabled={!detailCurrent} onClick={exportPng}>PNG · chase list</button>
        </div>
      </div>

      <div className="wv-content">
        {blockedOn.length > 0 && (
            <div className="wv-note">{blockedOn.join(' · ')}. Unavailable values appear as —.</div>
        )}
        {actionError && <p className="wv-error">{actionError}</p>}

        <div className="wv-stack-xl">
          {/* wave list */}
          <div className="ui-card" style={{ padding: 'var(--space-lg)' }}>
            <div className="wv-card-head">
              <h2>Waves</h2>
              <span className="wv-card-head-note">{listData ? listData.waves.length : '—'} total</span>
            </div>
            {list.error && <p className="wv-error">{list.error}</p>}
            <table>
              <thead>
                <tr>
                  <th>Cohort type</th><th>Wave</th><th>Scope</th><th>State</th><th>Training date</th>
                  <th className="wv-num">Members</th>
                  <th className="wv-num"><span className="wv-help" title="Completion: share of confirmed members who finished the course, read as the latest wave per course.">Completion</span></th>
                </tr>
              </thead>
              <tbody>
                {listData?.waves.map(w => (
                  <WaveListRow key={w.wave_id} w={w} selected={w.wave_id === selectedId} />
                ))}
                {listData && listData.waves.length === 0 && (
                  <tr><td colSpan={7} className="wv-empty">
                    {isHmoView && !canWrite
                      ? `${listData.hmo_empty_message ?? 'no members of your team are in an open wave'} — an open wave is one at state Open (2120), still confirming members.`
                      : canWrite ? 'No waves yet. The cohort tables are live and empty — Create wave starts the first one.' : 'No waves yet.'}
                  </td></tr>
                )}
              </tbody>
            </table>
          </div>

          {/* selected wave */}
          <div className="wv-stack-xl">
            <div className="wv-verdict" title={currentDetail ? composeWaveSentence(currentDetail.sentence_slots) : undefined}>
              <div className="wv-verdict-overline">Verdict</div>
              <SummaryBullets className="summary-bullets--inverse" items={verdict ? [verdict.headline, ...verdict.lines] : ['—']} />
            </div>

            <div className="ui-card" ref={membersRef}>
              <div className="wv-card-head">
                <h2>Members · {waveTitle}</h2>
                <div className="wv-card-actions">
                  {canWrite && editable && <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" onClick={() => setShowUpload(true)}>Add members</button>}
                  {currentDetail?.course_editable && <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" onClick={() => setShowCourse(true)}>Configure course</button>}
                  {detailCurrent && (canWrite || rankOf(shell?.identity?.tier) >= rankOf('trainer')) && wave?.delivery_mode === 'in_person' && wave.course_name && ![2150, 2160].includes(wave.state_code) && (
                    <a className="ui-btn ui-btn--secondary ui-btn--sm" href={waveLogHref(wave)}>Record training</a>
                  )}
                  <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" disabled={!detailCurrent} onClick={() => detailCurrent && selectedId && downloadMembersCsv(selectedId)}>CSV · members</button>
                  <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" disabled={!detailCurrent} onClick={exportPng}>PNG · chase list</button>
                  {canWrite && wave && wave.state_code !== 2150 && (
                    <button type="button" className="ui-btn ui-btn--primary ui-btn--sm" onClick={() => setShowClose(true)}>Close wave</button>
                  )}
                </div>
              </div>
              {wave && <p className="wv-note">Course: {wave.course_name ?? 'Not configured'} · {wave.delivery_mode === 'in_person' ? 'In person' : 'Online (MPLE)'}</p>}
              {detail.loading && <p className="wv-note">Loading selected wave…</p>}
              {detail.error && <p className="wv-error">{detail.error}</p>}
              <div className="wv-scroll-x">
                <table>
                  <thead>
                    <tr>
                      <th>Name</th><th>Hub</th><th>City</th>
                      <th className="wv-num"><span className="wv-help" title="Draws: completed orders in the selection window. Active means at least one completed order; a roster entry is never enough.">Draws (n)</span></th>
                      <th className="wv-num"><span className="wv-help" title="Baseline rate: the metric that put this person in the cohort, measured over the selection window.">Baseline rate</span></th>
                      <th>Reason</th>
                      <th><span className="wv-help" title="MPLE completion: read as the latest wave per course, never from the is_latest_wave flag.">MPLE completion</span></th>
                      <th><span className="wv-help" title="Offline attendance: training_offline rows written by the offline training record. A separate stream from MPLE, never blended.">Offline attendance</span></th>
                      <th className="wv-num">Decision</th>
                    </tr>
                  </thead>
                  <tbody>
                    {members.map(m => (
                      <MemberRow key={m.member_id} m={m} canWrite={canWrite && editable} onConfirm={doConfirm} onNotSelect={setNotSelecting} />
                    ))}
                    {currentDetail && members.length === 0 && (
                      <tr><td colSpan={9} className="wv-empty">
                        {currentDetail.hmo_empty_message ?? 'No members yet. Use Add members to upload a roster, including a one-person CSV.'}
                      </td></tr>
                    )}
                  </tbody>
                </table>
              </div>
              <div className="wv-table-captions">
                <span>{currentDetail?.comparator_note ?? 'Not-selected candidates are recorded and form the natural comparator; nobody is held back for measurement.'}</span>
                <span>MPLE and offline are two columns from two sources and are never blended into one completion figure.</span>
                {lateJoiners && lateJoiners.n > 0 && (
                  <span>{lateJoiners.n} {lateJoiners.reason} — shown as excluded, never silently dropped and never counted as zero.</span>
                )}
              </div>
            </div>
          </div>
        </div>

        {/* candidates */}
        <div className="ui-card">
          <div className="wv-card-head">
            <h2>Candidates for review</h2>
            <div className="wv-card-actions">
              <span className="wv-card-head-note">{nomination?.source === 'effectiveness' ? 'Training effectiveness' : nomination ? 'Heat map' : 'Send candidates from Training effectiveness or Heat map'}</span>
              <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" disabled={!canWrite || !detailCurrent || !editable} onClick={() => setShowUpload(true)}>Upload roster</button>
            </div>
          </div>
          {nominationError && <p className="wv-error" role="alert">{nominationError}</p>}
          {nomination && <p className="wv-note">Review {nomination.candidates.length} candidates. {selectedCandidates.length} selected. {nomination.selection_rule} No membership changes until you create a wave or add selected candidates.</p>}
          <div className="wv-scroll-x">
            <table style={{ minWidth: 1120 }}>
              <thead>
                <tr>
                  <th>Name</th><th>Hub</th><th>City</th>
                  <th className="wv-num">Draws (n)</th><th className="wv-num">Baseline rate</th>
                  <th className="wv-num">Select</th>
                </tr>
              </thead>
              <tbody>
                {nomination?.candidates.map(c => <tr key={c.specialist_id}>
                  <td><a href={`#specialist:${c.specialist_id}`} target="_blank" rel="noreferrer">{c.name ?? `FieldSpecialist ${c.specialist_id}`}</a> <span className="wv-mono">EMP {value(c.emp_id)} · FieldSpecialist {c.specialist_id}</span></td>
                  <td>{value(c.hub)}</td><td>{value(c.city)}</td><td className="wv-num">{value(c.draws_n)}</td><td className="wv-num">{value(c.baseline_rate)}</td>
                  <td className="wv-num"><input type="checkbox" aria-label={`Select FieldSpecialist ${c.specialist_id}`} disabled={!canWrite || addingCandidates} checked={selectedCandidates.includes(c.specialist_id)} onChange={e => setSelectedCandidates(ids => e.target.checked ? [...ids, c.specialist_id] : ids.filter(id => id !== c.specialist_id))} /></td>
                </tr>)}
                {!nomination && <tr><td colSpan={6} className="wv-empty">No candidates to review. Send a list from Training effectiveness or Heat map. Uploaded rosters are reviewed in the upload sheet and then appear in Members.</td></tr>}
              </tbody>
            </table>
          </div>
          {nomination && (canWrite || list.loading) && <div className="wv-card-actions">
            <select aria-label="Target wave" className="ui-input ui-input--sm" style={{ width: 'auto' }} disabled={!canWrite || !listCurrent || addingCandidates} value={targetId} onChange={e => setTargetWaveId(e.target.value)}>
              {!targetWaves.length && <option value="">No compatible Draft or Open wave</option>}
              {targetWaves.map(w => <option key={w.wave_id} value={w.wave_id}>{w.badge_label} wave {w.wave_no} · {w.scope}</option>)}
            </select>
            <button type="button" className="ui-btn ui-btn--primary ui-btn--sm" disabled={!canWrite || !selectedCandidates.length || !targetId || !listCurrent || addingCandidates} onClick={addCandidates}>Add selected to wave</button>
            <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" disabled={!canWrite || !selectedCandidates.length || addingCandidates} onClick={() => { setCreateFromCandidates(true); setShowCreate(true) }}>Create wave with selected</button>
          </div>}
        </div>

        {/* coverage */}
        <div className="ui-card">
          <div className="wv-card-head">
            <h2>Coverage against the training contract</h2>
            <div className="wv-card-actions">
              <span className="wv-card-head-note">Every share is "% of those who drew in the period", with the rostered-idle count beside it.</span>
              <select className="ui-input ui-input--sm" style={{ width: 'auto' }} value={period} onChange={e => setPeriod(e.target.value)} aria-label="Coverage period">
                <option value="30d">Rolling 30 days</option>
                <option value={isoWeekOf(now)}>This week ({isoWeekOf(now)})</option>
                <option value={`${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`}>This month</option>
              </select>
              <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" onClick={() => downloadCoverageCsv(scopeParam, period)}>CSV · coverage</button>
            </div>
          </div>
          {coverage.error && <p className="wv-error">{coverage.error}</p>}
          <div className="wv-scroll-x">
            <table style={{ minWidth: 1240 }}>
              <thead>
                <tr>
                  <th>Contract item</th><th>Cadence</th><th>Channel</th>
                  <th className="wv-num"><span className="wv-help" title="Certified (MPLE): online course completion mirrored in TrainingAcademy. Never blended with the offline stream.">Certified (MPLE)</span></th>
                  <th className="wv-num"><span className="wv-help" title="Certified (offline): training_offline attendance rows written by the offline training record. Never blended with MPLE.">Certified (offline)</span></th>
                  <th className="wv-num"><span className="wv-help" title="In one stream only: certified in exactly one of the two streams. A finding, not a total.">In one stream only</span></th>
                  <th className="wv-num">Rostered, idle</th>
                  <th className="wv-num">Rows</th>
                </tr>
              </thead>
              <tbody>
                {(() => {
                  const lines = coverage.data?.lines ?? []
                  const groups = new Map<string, CoverageLine[]>()
                  lines.forEach(l => {
                    const g = groups.get(l.line_code) ?? []
                    g.push(l)
                    groups.set(l.line_code, g)
                  })
                  return [...groups.values()].flatMap(group => group.map((l, i) => (
                    <tr key={`${l.line_code}-${l.collection_mode}`}>
                      {i === 0 && (
                        <>
                          <td className="wv-strong" rowSpan={group.length} style={{ verticalAlign: 'middle' }}>
                            {l.display_name}{l.is_cohort_type && <> <span className="wv-cell-caption">cohort type</span></>}
                          </td>
                          <td rowSpan={group.length} style={{ verticalAlign: 'middle' }}>{l.cadence}</td>
                        </>
                      )}
                      <td>{l.collection_mode === 'occ' ? 'ServiceHub' : 'At-Home'}</td>
                      <CoverageCells line={l} onRows={openRows} />
                    </tr>
                  )))
                })()}
                {coverage.data && coverage.data.lines.length === 0 && (
                  <tr><td colSpan={8} className="wv-empty">no coverage lines returned</td></tr>
                )}
              </tbody>
            </table>
          </div>
          <div className="wv-table-captions">
            <span>{coverage.data ? `Denominator: ${coverage.data.denominator_definition}. Test entities excluded once at the fact table: ${value(coverage.data.test_excluded.specialist)} FieldSpecialist, ${value(coverage.data.test_excluded.hubs)} hubs.` : 'Coverage is unavailable. Unavailable values appear as —.'}</span>
            <span>"In one stream only" is a finding, not a total: it counts people certified in exactly one of the two streams.</span>
          </div>
          {rowsPanel && (
            <div className="wv-note" role="region" aria-label="Coverage people">
              <div className="wv-card-actions">
                <button type="button" disabled={rowsPanel === 'loading' || rowsPage === 1} onClick={() => setRowsPage(p => p - 1)}>Previous page</button>
                <span>{rowsPanel === 'loading' ? 'Loading rows…' : `Page ${rowsPage} of ${Math.max(1, Math.ceil(rowsPanel.rows.length / 50))}`}</span>
                <button type="button" disabled={rowsPanel === 'loading' || rowsPage * 50 >= rowsPanel.rows.length} onClick={() => setRowsPage(p => p + 1)}>Next page</button>
                <button type="button" onClick={() => { rowsRequest.current?.abort(); setRowsPanel(null) }}>Close rows</button>
              </div>
              {rowsPanel === 'loading' ? 'loading rows…' : (
                <>
                  <strong>{rowsPanel.n} rows</strong> · {rowsPanel.line} · {rowsPanel.collection_mode} · {rowsPanel.stream} {rowsPanel.side} · {rowsPanel.definition}
                  <div className="wv-scroll-x" style={{ marginTop: 'var(--space-sm)' }}>
                    <table>
                      <thead><tr><th>FieldSpecialist</th><th>Emp id</th><th>Name</th><th>Hub</th><th>City</th><th className="wv-num">Draws</th></tr></thead>
                      <tbody>
                        {rowsPanel.rows.slice((rowsPage - 1) * 50, rowsPage * 50).map((r, i) => (
                          <tr key={r.specialist_id ?? i}><td>{value(r.specialist_id)}</td><td className="wv-mono-cell">{value(r.emp_id as string)}</td><td>{value(r.name as string)}</td><td>{value(r.hub_name as string)}</td><td>{value(r.city as string)}</td><td className="wv-num">{value(r.draws as number)}</td></tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </div>
          )}
        </div>

        {/* archive */}
        <ClosedWaveArchive closedWaves={closedWaves} />

        {/* definitions */}
        <details className="ui-disc">
          <summary>Definitions<span>Collapsed by default</span></summary>
          <div className="ui-disc__body">
            <dl className="ui-defs">
              <dt>Active</dt><dd>Drew at least one completed order in the window: 30 days rolling, or the previous calendar period on weekly and monthly views. Never a roster or HR flag. Rostered FieldSpecialist with no draws stay in the table as a greyed no-draws row.</dd>
              <dt>MPLE completion</dt><dd>Read as the latest wave per course, never from the is_latest_wave flag, which goes stale when a course is re-run.</dd>
              <dt>Offline attendance</dt><dd>training_offline rows written only by the offline training record. A separate column and a separate stream; certified (MPLE) and certified (offline) are never blended.</dd>
              <dt>Natural comparator</dt><dd>The not-selected candidates. They are recorded with a reason and used for comparison. Nobody is held back from training in order to be measured; this screen has no field that could withhold anyone.</dd>
              <dt>n too low</dt><dd>The denominator is under the metric floor, so no rate renders. It does not mean zero events.</dd>
              <dt>Test entities</dt><dd>Excluded once at the fact table, not by a name pattern on any screen. Test entities excluded: {value(listData?.test_excluded.specialist)} FieldSpecialist, {value(listData?.test_excluded.hubs)} hubs.</dd>
            </dl>
          </div>
        </details>
      </div>

      {showCreate && (
        <CreateWaveSheet
          city={city}
          candidateIds={createFromCandidates ? selectedCandidates : []}
          initialCohortType={createFromCandidates ? nomination?.cohort_type : null}
          initialSelectionRule={createFromCandidates ? nomination?.selection_rule : ''}
          beforeCreate={createFromCandidates ? checkNomination : undefined}
          onClose={() => setShowCreate(false)}
          onCreated={r => { if (createFromCandidates) consumedNomination(); setShowCreate(false); location.hash = `#waves:${r.wave_id}`; refresh() }}
        />
      )}
      {notSelecting && currentDetail && selectedId && (
        <NotSelectedDialog
          waveId={selectedId}
          waveTitle={`Members · ${waveTitle}`}
          member={notSelecting}
          onClose={() => setNotSelecting(null)}
          onSaved={() => { setNotSelecting(null); refresh() }}
        />
      )}
      {showUpload && currentDetail && editable && selectedId && (
        <RosterUploadSheet
          key={selectedId}
          waveId={selectedId}
          onClose={() => setShowUpload(false)}
          onAppended={() => { setShowUpload(false); refresh() }}
        />
      )}
      {showCourse && currentDetail && wave && <WaveCourseSheet key={wave.wave_id} wave={wave} onClose={() => setShowCourse(false)} onSaved={() => { setShowCourse(false); refresh() }} />}
      {showClose && currentDetail && wave && (
        <CloseWaveConfirm
          key={wave.wave_id}
          wave={wave}
          members={members}
          onClose={() => setShowClose(false)}
          onSubmit={async body => {
            await closeWave(wave.wave_id, body)
            setShowClose(false)
            refresh()
          }}
        />
      )}
    </div>
  )
}

function WaveListRow({ w, selected }: { w: WaveRow; selected: boolean }): React.JSX.Element {
  const completion = w.delivery_mode === 'in_person' ? w.completion_offline_pct : w.completion_mple_pct
  const stream = w.delivery_mode === 'in_person' ? 'offline' : 'MPLE'
  return (
    <>
      <tr className={selected ? 'wv-row-selected' : undefined}>
        <td><span className={`ui-badge ${BADGE_CLASS[w.badge_color] ?? 'wv-badge-neutral'}`}>{w.badge_label}</span></td>
        <td className="wv-strong"><a href={`#waves:${w.wave_id}`}>Wave {w.wave_no}</a></td>
        <td>{w.scope === 'national' ? 'National' : `${w.scope} (city)`}</td>
        <td><span className={`ui-badge ${STATE_BADGE[w.state_label] ?? 'wv-badge-neutral'}`}>{w.state_label}</span></td>
        <td className="wv-faint">{w.trained_on ? fmtDay(w.trained_on) : w.trained_on_planned ? `Planned ${fmtDay(w.trained_on_planned)}` : '—'}</td>
        <td className="wv-num wv-faint">{w.member_count ?? '—'}</td>
        <td className="wv-num wv-faint" title={`${stream} stream — the wave's own delivery stream; the two streams are never summed`}>
          {completion === null || completion === undefined ? '—%' : `${completion.toFixed(1)}%`}
        </td>
      </tr>
      {w.backfilled && (
        <tr className="wv-subrow"><td colSpan={7}>Wave {w.wave_no} backfilled from the WBR sheet on 28 Aug.</td></tr>
      )}
    </>
  )
}
