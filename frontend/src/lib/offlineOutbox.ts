import { apiPost } from '../api/client'

export type ResultValue = 'pass' | 'fail' | 'done' | null

export type SessionCreateRequest = {
  client_ref: string
  place_id: number
  place_kind: 'hub' | 'occ' | 'training_centre'
  occurred_at: string
  course_name: string
  wave_id?: number | null
  trainer_specialist_id: number | null
  entry_mode: 'field' | 'training_centre'
  attendees: {
    specialist_id: number
    attended: boolean
    result: ResultValue
    score: number | null
    remark: string | null
  }[]
}

export type CorrectionRequest = {
  attended: boolean
  result: ResultValue
  score: number | null
  remark: string | null
  void_reason: string
}

export type OutboxEntry = {
  client_ref: string
  kind: 'session_create' | 'attendance_correction'
  payload: SessionCreateRequest | CorrectionRequest
  url: string
  enqueued_at: string
  state: 'queued' | 'syncing' | 'synced' | 'failed'
  last_attempt_at?: string
  server_ids?: { session_id?: number; attendance_ids?: number[] }
}

const KEY = 'voc-ct-log-outbox-v1'

function read(): OutboxEntry[] {
  if (typeof localStorage === 'undefined') return []
  try {
    const parsed = JSON.parse(localStorage.getItem(KEY) || '[]')
    return Array.isArray(parsed) ? parsed : []
  } catch {
    return []
  }
}

function write(entries: OutboxEntry[]): void {
  if (typeof localStorage === 'undefined') return
  localStorage.setItem(KEY, JSON.stringify(entries))
}

export function getOutboxEntries(): OutboxEntry[] {
  return read()
}

export function getOutboxCounts(): { queued: number; syncing: number; synced: number; failed: number; lastSyncTime: string | null } {
  const entries = read()
  return {
    queued: entries.filter(e => e.state === 'queued' || e.state === 'failed').length,
    syncing: entries.filter(e => e.state === 'syncing').length,
    synced: entries.filter(e => e.state === 'synced').length,
    failed: entries.filter(e => e.state === 'failed').length,
    lastSyncTime: entries.filter(e => e.state === 'synced').at(-1)?.last_attempt_at ?? null,
  }
}

export function enqueueSession(payload: SessionCreateRequest): string {
  const entries = read()
  const entry: OutboxEntry = {
    client_ref: payload.client_ref,
    kind: 'session_create',
    payload,
    url: '/specialist-360/v1/log/sessions',
    enqueued_at: new Date().toISOString(),
    state: 'queued',
  }
  write([...entries.filter(e => e.client_ref !== payload.client_ref), entry])
  window.dispatchEvent(new Event('v2-log-outbox-change'))
  return payload.client_ref
}

export function enqueueCorrection(attendanceId: number, clientRef: string, payload: CorrectionRequest): string {
  const entries = read()
  write([...entries, {
    client_ref: clientRef,
    kind: 'attendance_correction',
    payload,
    url: `/specialist-360/v1/log/attendance/${attendanceId}/correction`,
    enqueued_at: new Date().toISOString(),
    state: 'queued',
  }])
  window.dispatchEvent(new Event('v2-log-outbox-change'))
  return clientRef
}

export async function flushOutbox(): Promise<void> {
  const entries = read()
  for (const entry of entries) {
    if (entry.state === 'synced' || entry.state === 'syncing') continue
    const syncing = read().map(e => e.client_ref === entry.client_ref ? { ...e, state: 'syncing' as const, last_attempt_at: new Date().toISOString() } : e)
    write(syncing)
    try {
      const res = await apiPost<typeof entry.payload, { session_id?: number; attendance_ids?: number[] }>(entry.url, entry.payload)
      write(read().map(e => e.client_ref === entry.client_ref ? { ...e, state: 'synced', server_ids: res, last_attempt_at: new Date().toISOString() } : e))
    } catch {
      write(read().map(e => e.client_ref === entry.client_ref ? { ...e, state: 'queued', last_attempt_at: new Date().toISOString() } : e))
    }
  }
  window.dispatchEvent(new Event('v2-log-outbox-change'))
}

export const OUTBOX_STORAGE_KEY = KEY
