import { describe, expect, it } from 'vitest'
import { buildSessionBody } from './logHelpers'
import type { ReviewSaveProps } from './ReviewSave'

describe('wave training save payload', () => {
  it('preserves wave identity and explicit attendance without sending nomination as a pass', () => {
    const props = {
      waveId: 7, placeId: 12, placeKind: 'hub', occurredAt: '2026-09-05T10:00:00Z',
      courseName: 'Safety', trainerSpecialistId: null, entryMode: 'field',
      attendees: [
        { specialist_id: 101, attended: true, result: 'fail', score: 100, remark: null },
        { specialist_id: 102, attended: false, result: null, score: null, remark: null },
      ],
    } as ReviewSaveProps
    const body = buildSessionBody(props, 'retry-same-session')
    expect(body.wave_id).toBe(7)
    expect(body.client_ref).toBe('retry-same-session')
    expect(body.trainer_specialist_id).toBeNull()
    expect(body.attendees.map(a => [a.attended, a.result])).toEqual([[true, 'fail'], [false, null]])
  })
})
