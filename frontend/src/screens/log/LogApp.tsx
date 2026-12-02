import { isCompleteAttendee } from "./logHelpers"
import { SummaryBullets } from '../../components/SummaryBullets'
import { summaryPoints } from '../../lib/summary'
// V2-LOG C6 — #log shell: four steps, two entry modes, sticky sync strip.
// The outbox (C5) is the trainer's truth; the endpoint is the database's truth.
// Visual SoT: specs/217-specialist-360-v2/design/V2-LOG.html (390 primary, 1440
// fallback, states 1-8). Hash family: #log · #log/place/{hub_id} ·
// #log/new?specialist=&course= (R65 pre-tick — no local intervention sheet exists).
// design-gate: ignore — vendored pack in specs/217-specialist-360-v2/design/.
import { useEffect, useMemo, useState } from 'react'
import { useApi } from '../../api/client'
import { searchFleet, useCourses, usePlaces, type FleetHit, type LogCourse, type LogPlace } from '../../api/log'
import { waveDetailUrl, type WaveDetailResponse } from '../../api/waves'
import { flushOutbox, getOutboxCounts } from '../../lib/offlineOutbox'
import { istDateKey } from '../../lib/time'
import { useSpecialistTheme } from '../../lib/specialistTheme'
import { composeLogSentence } from './composeLogSentence'
import { CourseSheet } from './CourseSheet'
import { ModeChoice } from './ModeChoice'
import { PeopleStep, type AttendeeDraft } from './PeopleStep'
import { PlaceSheet } from './PlaceSheet'
import { ReviewSave } from './ReviewSave'
import { TodaySessions } from './TodaySessions'
import './log.css'

type EntryMode = 'field' | 'training_centre'

function useOnline(): boolean {
  const [online, setOnline] = useState(typeof navigator === 'undefined' ? true : navigator.onLine)
  useEffect(() => {
    const up = () => { setOnline(true); void flushOutbox() }
    const down = () => setOnline(false)
    window.addEventListener('online', up)
    window.addEventListener('offline', down)
    return () => { window.removeEventListener('online', up); window.removeEventListener('offline', down) }
  }, [])
  return online
}

function useOutbox() {
  const [counts, setCounts] = useState(() => getOutboxCounts())
  useEffect(() => {
    const h = () => setCounts(getOutboxCounts())
    window.addEventListener('v2-log-outbox-change', h)
    return () => window.removeEventListener('v2-log-outbox-change', h)
  }, [])
  return counts
}

function parseSub(sub: string): { placeId: number | null; prefillSpecialist: number | null; prefillCourse: string | null; waveId: number | null } {
  const placeMatch = sub.match(/^\/place\/(\d+)/)
  if (placeMatch) return { placeId: Number(placeMatch[1]), prefillSpecialist: null, prefillCourse: null, waveId: null }
  if (sub.startsWith('/new')) {
    const qs = new URLSearchParams(sub.split('?')[1] ?? '')
    const specialist = qs.get('specialist')
    return {
      placeId: null,
      prefillSpecialist: specialist ? Number(specialist) : null,
      prefillCourse: qs.get('course'),
      waveId: qs.has('wave') ? Number(qs.get('wave')) : null,
    }
  }
  return { placeId: null, prefillSpecialist: null, prefillCourse: null, waveId: null }
}

function fmtOccurred(iso: string): string {
  const d = new Date(iso)
  return new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata' }).format(d)
}

// ISO → the browser-local "YYYY-MM-DDTHH:mm" a datetime-local input wants.
function toLocalInput(iso: string): string {
  const d = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

// Training-centre mode: add people from the whole fleet by search (state 6).
function AddPeople({ value, onChange }: { value: AttendeeDraft[]; onChange: (next: AttendeeDraft[]) => void }) {
  const [q, setQ] = useState('')
  const [hits, setHits] = useState<FleetHit[]>([])
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    if (q.trim().length < 2) { setHits([]); return }
    const ac = new AbortController()
    searchFleet(q.trim(), ac.signal)
      .then(r => setHits(r.results ?? []))
      .catch(e => { if (!ac.signal.aborted) setError((e as Error).message) })
    return () => ac.abort()
  }, [q])
  const add = (h: FleetHit) => {
    if (value.some(v => v.specialist_id === h.specialist_id)) return
    onChange([...value, {
      specialist_id: h.specialist_id, emp_id: h.emp_id ?? '', name: h.name, is_hmo: false,
      due_state: null, expires_on: null, failed_on: null,
      ticked: true, attended: true, result: null, score: null, remark: null,
    }])
  }
  return (
    <section className="log-step">
      <div className="log-label">Step 2 of 3 · Add people</div>
      <input className="log-input" value={q} onChange={e => setQ(e.target.value)} placeholder="Search a name or emp id across the fleet" />
      {error && <div className="log-error">{error}</div>}
      {hits.map(h => (
        <button className="log-row-button" type="button" key={h.specialist_id} onClick={() => add(h)}>
          <span><strong>{h.name}</strong><small>{h.hub_name ?? '—'} · search result</small></span>
          <span className="log-chip">Add</span>
        </button>
      ))}
    </section>
  )
}

export default function LogApp({ sub = '' }: { sub?: string }) {
  return <LogSession key={sub} sub={sub} />
}

function LogSession({ sub }: { sub: string }) {
  const [theme, toggleTheme] = useSpecialistTheme()
  const entry = useMemo(() => parseSub(sub), [sub])
  const online = useOnline()
  const counts = useOutbox()

  const [mode, setMode] = useState<EntryMode | null>(entry.placeId !== null || entry.prefillSpecialist !== null || entry.waveId !== null ? 'field' : null)
  const [place, setPlace] = useState<LogPlace | null>(null)
  const [initialPlaceResolved, setInitialPlaceResolved] = useState(false)
  const [fleetSearch, setFleetSearch] = useState(false)
  const [course, setCourse] = useState<LogCourse | null>(null)
  const [attendees, setAttendees] = useState<AttendeeDraft[]>([])
  // Session occurred_at: default now, editable (hld §3); server 422s below 2026-01-01 (R5).
  const [occurredAt, setOccurredAt] = useState(() => new Date().toISOString()) // ist-lint-exempt: non-display — API instant; input and labels format separately.
  const validWaveId = entry.waveId !== null && Number.isSafeInteger(entry.waveId) && entry.waveId > 0
  const waveData = useApi<WaveDetailResponse>(validWaveId ? waveDetailUrl(entry.waveId!) : null)
  const wave = waveData.data?.wave

  useEffect(() => {
    if (!waveData.data || attendees.length > 0) return
    setAttendees(waveData.data.members.filter(m => m.state_code === 2220).map(m => ({
      specialist_id: m.specialist_id, emp_id: m.emp_id ?? '', name: m.name ?? m.emp_id ?? String(m.specialist_id),
      is_hmo: false, due_state: null, expires_on: null, failed_on: null,
      ticked: true, attended: true, result: null, score: null, remark: null,
    })))
  }, [waveData.data, attendees.length])

  // #log/place/{hub_id}: resolve the label from the place search (C2a).
  const placeLookup = usePlaces('')
  useEffect(() => {
    if (entry.placeId === null || initialPlaceResolved || place !== null || !placeLookup.data) return
    const found = placeLookup.data.places.find(p => p.place_id === entry.placeId)
    if (found) { setPlace(found); setInitialPlaceResolved(true) }
  }, [entry.placeId, initialPlaceResolved, place, placeLookup.data])

  // #log/new?course=: pre-select the course once the trainer-scoped list loads (R65).
  const courseLookup = useCourses()
  const requiredCourse = entry.waveId !== null ? wave?.course_name : entry.prefillCourse
  useEffect(() => {
    if (!requiredCourse || course !== null || !courseLookup.data) return
    const found = courseLookup.data.courses.find(c => c.course_name === requiredCourse)
    if (found) setCourse(found)
  }, [requiredCourse, course, courseLookup.data])

  // Training-centre mode fixes the place to the centre (state 6).
  useEffect(() => {
    if (mode !== 'training_centre' || place !== null || !placeLookup.data) return
    const centre = placeLookup.data.places.find(p => p.place_kind === 'training_centre')
    if (centre) setPlace(centre)
  }, [mode, place, placeLookup.data])

  // Flush queued saves whenever we come back to the screen online.
  useEffect(() => { if (online) void flushOutbox() }, [online])

  const waveProblem = entry.waveId === null ? null
    : !validWaveId ? 'Invalid wave id.'
      : waveData.error ? `Could not load wave: ${waveData.error}`
        : !wave ? 'Loading wave…'
          : wave.delivery_mode !== 'in_person' || !wave.course_name ? 'Configure an in-person course on this wave before recording training.'
            : [2150, 2160].includes(wave.state_code) ? 'This wave is closed; use the saved session correction flow.'
              : !waveData.data?.members.some(m => m.state_code === 2220) ? 'Confirm wave members before recording training.'
                : courseLookup.error ? courseLookup.error
                  : !courseLookup.data ? 'Loading wave course…'
                    : !courseLookup.data.courses.some(c => c.course_name === wave.course_name) ? 'The configured wave course is unavailable for your trainer account.'
                      : !courseLookup.data.write_gate.writes_enabled ? 'Training writes are not enabled.' : null

  const selected = attendees.filter(a => a.ticked)
  const tested = selected.filter(a => a.attended)
  const pending = selected.filter(a => !isCompleteAttendee(a, course?.kind ?? 'certifying', course?.max_score ?? null))

  const sentence = !online
    ? composeLogSentence('offline')
    : mode === 'training_centre'
      ? composeLogSentence('training_centre', {
          'occurred-label': fmtOccurred(occurredAt),
          'course-label': course?.course_name ?? null,
          'added-n': selected.length || null,
          'pending-n': pending.length,
        })
      : composeLogSentence('field', {
          'place-label': place?.place_name ?? null,
          'occurred-label': fmtOccurred(occurredAt),
          'course-label': course?.course_name ?? null,
          'present-n': selected.length || null,
          'tested-n': tested.length || null,
          'passed-n': selected.filter(a => a.result === 'pass').length || null,
          'failed-n': selected.filter(a => a.result === 'fail').length || null,
          'queued-n': counts.queued || null,
          'synced-n': counts.synced || null,
        })

  const step: 'mode' | 'place' | 'course' | 'people' = mode === null
    ? 'mode'
    : mode === 'field' && place === null
      ? 'place'
      : course === null
        ? 'course'
        : 'people'

  return (
    <div className="v2-shell log-theme" data-theme={theme}>
    <div className="log-app">
      {validWaveId && <a className="log-row-button" href={`#waves:${entry.waveId}`}>Back to wave {entry.waveId}</a>}
      <div className="log-syncstrip">
        <button type="button" className="log-correct-btn" aria-label="Dark theme" aria-pressed={theme === 'dark'} onClick={toggleTheme}>
          {theme === 'dark' ? 'Light theme' : 'Dark theme'}
        </button>
        <span className="log-dot is-queued">Queued {counts.queued || '—'}</span>
        <span className="log-dot is-syncing">Syncing {counts.syncing || '—'}</span>
        <span className="log-dot is-synced">Synced {counts.synced || '—'}</span>
        {online && (
          <span className="log-lastsync">
            Last sync {counts.lastSyncTime ? fmtOccurred(counts.lastSyncTime) : '—'}
          </span>
        )}
      </div>
      {!online && <div className="log-offline-banner">No signal — saving to this device</div>}
      {(place !== null || course !== null) && (
        <div className="log-summary">
          <div className="log-summary-head">
            <span>{mode === 'training_centre' ? 'Training centre' : place?.place_name ?? '—'}</span>
            <button type="button" className="log-correct-btn" onClick={() => { setPlace(null); setCourse(null); setAttendees([]); setFleetSearch(false); if (mode === 'field' && entry.waveId === null) setMode(null) }}>Change</button>
          </div>
          <span style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <input
              type="datetime-local"
              aria-label="Session date and time"
              className="log-input"
              style={{ minHeight: 44, width: 'auto', fontSize: 12 }}
              value={toLocalInput(occurredAt)}
              onChange={e => { if (e.target.value) setOccurredAt(new Date(e.target.value).toISOString()) }} // ist-lint-exempt: non-display — serialize browser-local input as an API instant.
            />
            <span>· {course?.course_name ?? 'course not set'}</span>
          </span>
          <span>Trainer — <code>EMP —</code> · logged by you</span>
        </div>
      )}
      <div className="log-body">
        {waveProblem ? <div className="log-error">{waveProblem}</div> : <>
        {step !== 'mode' && <SummaryBullets items={summaryPoints(sentence)} />}
        {step === 'mode' && <ModeChoice onPick={setMode} />}
        {step === 'place' && <PlaceSheet onPick={p => { setPlace(p); if (entry.waveId !== null) setMode(p.place_kind === 'training_centre' ? 'training_centre' : 'field') }} />}
        {step === 'course' && entry.waveId === null && <CourseSheet onPick={setCourse} />}
        {step === 'people' && place !== null && course !== null && (
          <>
            {fleetSearch && <AddPeople value={attendees} onChange={setAttendees} />}
            {mode === 'training_centre' && entry.waveId === null ? (
              <AddPeople value={attendees} onChange={setAttendees} />
            ) : (
              <PeopleStep
                placeId={place.place_id}
                courseName={course.course_name}
                courseKind={course.kind}
                maxScore={course.max_score}
                entryMode={mode ?? 'field'}
                value={attendees}
                onChange={setAttendees}
                rosterSource={entry.waveId !== null ? 'manual' : fleetSearch ? 'fleet_search' : 'hub_specialists'}
                onPickAnotherPlace={() => { setPlace(null); setAttendees([]); setFleetSearch(false) }}
                onSearchFleet={() => setFleetSearch(true)}
              />
            )}
            <ReviewSave
              waveId={entry.waveId}
              placeId={place.place_id}
              placeKind={place.place_kind}
              placeLabel={mode === 'training_centre' ? 'Training centre' : place.place_name}
              courseName={course.course_name}
              courseKind={course.kind}
              maxScore={course.max_score}
              entryMode={mode ?? 'field'}
              occurredAt={occurredAt}
              trainerSpecialistId={null}
              trainerName=""
              trainerEmpId=""
              attendees={attendees}
              online={online}
              onQueued={() => { if (online) void flushOutbox() }}
            />
            <TodaySessions
              placeId={place.place_id}
              placeLabel={mode === 'training_centre' ? 'Training centre' : place.place_name}
              day={istDateKey(occurredAt)}
              courseKind={course.kind}
              maxScore={course.max_score}
              online={online}
            />
          </>
        )}
        </>}
      </div>
    </div>
    </div>
  )
}
