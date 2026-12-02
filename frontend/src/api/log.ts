import { useEffect, useMemo, useState } from 'react'
import { apiFetch, apiPost, apiDownload } from './client'
import type { CorrectionRequest, SessionCreateRequest } from '../lib/offlineOutbox'

export type WriteGate = { trainer_tier_present: boolean; writes_enabled: boolean }
export type Envelope = { as_of: string; write_gate: WriteGate }
export type PlaceKind = 'hub' | 'occ' | 'training_centre'
export type CourseKind = 'certifying' | 'non_certifying'

export type LogPlace = { place_id: number; place_name: string; place_kind: PlaceKind; city_code: string; channel: string; is_active: boolean }
export type LogCourse = { course_name: string; kind: CourseKind; delivery_mode: 'in_person'; max_score: number | null; validity_months: number | null }
export type LogPerson = { specialist_id: number; emp_id: string; name: string; is_hmo: boolean; due_state: 'never' | 'valid' | 'due' | 'failed' | null; expires_on: string | null; failed_on: string | null }
export type LogAttendee = { attendance_id: number | null; specialist_id: number; emp_id: string; name: string; attended: boolean; result: 'pass' | 'fail' | 'done' | null; score: number | null; remark: string | null; state_code: number; state_alias: string; superseded_by_id: number | null; supersedes_id: number | null; void_reason: string | null; intervention_id: number | null }
export type LogSession = { session_id: number; occurred_at: string; course_name: string; entry_mode: 'field' | 'training_centre'; trainer: { specialist_id: number | null; name: string | null; emp_id: string | null }; logged_by: string; state_code: number; state_alias: string; counts: { attended: number; passed: number; failed: number; done: number; absent: number }; attendees: LogAttendee[] }

type State<T> = { data: T | null; error: string | null; loading: boolean }
export type ApiHook<T> = State<T> & { reload: () => void }
const initial = <T,>(): State<T> => ({ data: null, error: null, loading: true })

function useGet<T>(url: string | null): ApiHook<T> {
  const [state, setState] = useState<State<T>>(initial<T>())
  const [version, setVersion] = useState(0)
  useEffect(() => {
    if (!url) { setState({ data: null, error: null, loading: false }); return }
    const ac = new AbortController()
    setState(initial<T>())
    apiFetch<T>(url, ac.signal)
      .then(data => setState({ data, error: null, loading: false }))
      .catch(e => { if (!ac.signal.aborted) setState({ data: null, error: (e as Error).message, loading: false }) })
    return () => ac.abort()
  }, [url, version])
  return { ...state, reload: () => setVersion(v => v + 1) }
}

// Training-centre mode adds people from the whole fleet by search (design state 6).
// Reuses the shell's search endpoint — no second roster source is invented.
export type FleetHit = { specialist_id: number; name: string; emp_id: string | null; hub_name: string | null }
export const searchFleet = (q: string, signal?: AbortSignal) =>
  apiFetch<{ results: FleetHit[] }>(`/specialist-360/v1/specialist/_search?q=${encodeURIComponent(q)}`, signal)

export function usePlaces(q: string) {
  return useGet<Envelope & { places: LogPlace[] }>(`/specialist-360/v1/log/places?q=${encodeURIComponent(q)}`)
}

export function useCourses() {
  return useGet<Envelope & { courses: LogCourse[] }>('/specialist-360/v1/log/courses')
}

export function usePlacePeople(placeId: number | null, courseName: string | null) {
  const url = useMemo(() => placeId && courseName ? `/specialist-360/v1/log/places/${placeId}/people?course=${encodeURIComponent(courseName)}` : null, [placeId, courseName])
  return useGet<Envelope & { people: LogPerson[]; roster_source: 'hub_specialists'; scheduler_tasks: 'NEEDS_LIVE_WIRE' }>(url)
}

export function useTodaySessions(placeId: number | null, day: string) {
  const url = placeId ? `/specialist-360/v1/log/sessions?place_id=${placeId}&date=${encodeURIComponent(day)}` : null
  return useGet<Envelope & { sessions: LogSession[] }>(url)
}

export const postSession = (body: SessionCreateRequest) => apiPost<SessionCreateRequest, unknown>('/specialist-360/v1/log/sessions', body)
export const postCorrection = (attendanceId: number, body: CorrectionRequest) => apiPost<CorrectionRequest, unknown>(`/specialist-360/v1/log/attendance/${attendanceId}/correction`, body)
export const downloadSessionsCsv = (placeId: number, day: string) => apiDownload(`/specialist-360/v1/log/sessions/export.csv?place_id=${placeId}&date=${encodeURIComponent(day)}`, `log-${placeId}-${day}.csv`)
