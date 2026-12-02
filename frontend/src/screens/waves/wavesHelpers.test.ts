import { describe, expect, it } from 'vitest'
import { buildCloseBody, composeVerdictLines, composeWaveSentence, fmtDay, notSelectedProblem, pct, pctCell, value, waveLogHref } from './wavesHelpers'

const FULL = {
  wave_name: 'Hematoma wave 2',
  candidates_n: 61,
  confirmed_n: 48,
  not_selected_n: 13,
  not_selected_below_floor_n: 9,
  not_selected_exited_n: 4,
  training_date: '2026-09-15',
  mple_completed_n: 31,
  mple_total_n: 48,
  outstanding_n: 17,
  deadline_days: 6,
  wave_state: 'Open',
}

const NULLS = {
  wave_name: 'Hematoma wave 2',
  candidates_n: null,
  confirmed_n: null,
  not_selected_n: null,
  not_selected_below_floor_n: null,
  not_selected_exited_n: null,
  training_date: null,
  mple_completed_n: null,
  mple_total_n: null,
  outstanding_n: null,
  deadline_days: null,
  wave_state: null,
}

describe('composeWaveSentence (C3, R43)', () => {
  it('composes the locked literal from full slots', () => {
    expect(composeWaveSentence(FULL)).toBe(
      'Hematoma wave 2: 61 candidates, 48 confirmed, 13 not selected (9 below the n floor, 4 exited). Training date 2026-09-15. 31 of 48 completed the MPLE module (latest wave per course); 17 outstanding, deadline in 6 days. The 13 not selected form the natural comparator for this wave. Wave is Open.',
    )
  })

  it('renders missing numeric slots as dashes, never invented integers', () => {
    const s = composeWaveSentence(NULLS)
    expect(s).toContain('— candidates')
    expect(s).not.toContain('0 candidates')
  })

  it('carries no measurement-exclusion vocabulary', () => {
    expect(composeWaveSentence(NULLS).toLowerCase()).not.toMatch(/hold[-_]?out/)
  })
})

describe('composeVerdictLines (design state 1)', () => {
  it('separates saved offline outcomes and planned dates from online completion', () => {
    const slots = { ...FULL, delivery_mode: 'in_person' as const, training_date: null,
      planned_training_date: '2026-09-15', offline_recorded_n: 4, offline_unrecorded_n: 44,
      offline_attended_n: 3, offline_absent_n: 1, offline_passed_n: 1, offline_failed_n: 1, offline_done_n: 1 }
    const verdict = composeVerdictLines(slots)
    expect(verdict.lines[1]).toBe('Planned training date 15 Sep; actual date not recorded.')
    expect(verdict.lines[2]).toBe('4 of 48 have saved attendance; 44 unrecorded. 3 attended, 1 absent; 1 passed, 1 failed, 1 completed without assessment.')
    expect(composeWaveSentence(slots)).not.toContain('MPLE')
    expect(composeVerdictLines({ ...slots, offline_attended_n: 0 }).lines[2]).toContain('0 attended')
    expect(composeVerdictLines({ ...slots, offline_attended_n: null }).lines[2]).toContain('— attended')
  })
  it('splits the same slots into headline + four bullets', () => {
    const v = composeVerdictLines(FULL)
    expect(v.headline).toBe('Hematoma wave 2 is open.')
    expect(v.lines).toHaveLength(4)
    expect(v.lines[0]).toBe('61 candidates, 48 confirmed, 13 not selected (9 below the n floor, 4 exited).')
    expect(v.lines[1]).toBe('Training date 15 Sep.')
    expect(v.lines[3]).toBe('The 13 not selected form the natural comparator for this wave.')
  })
  it('null slots render as em dashes', () => {
    const v = composeVerdictLines(NULLS)
    expect(v.headline).toBe('Hematoma wave 2 is —.')
    expect(v.lines[0]).toContain('— candidates')
  })
})

describe('formatters', () => {
  it('pct / value / fmtDay / pctCell honest absences', () => {
    expect(pct(null)).toBe('—%')
    expect(pct(41.2)).toBe('41.2%')
    expect(value(null)).toBe('—')
    expect(fmtDay(null)).toBe('—')
    expect(fmtDay('2026-09-15')).toBe('15 Sep')
    expect(pctCell(null, null, null)).toBe('—% (— of —)')
  })
})

describe('buildCloseBody (C8b, R61)', () => {
  const saved = { attended: true, attended_on: '2026-09-05', result: 'fail', score: 100, max_score: 100 }
  it('blocks while any confirmed member lacks a saved result', () => {
    expect(buildCloseBody('in_person', '', [{ offline_attendance: saved }, { offline_attendance: null }])).toBeNull()
    expect(buildCloseBody('in_person', '', [{ offline_attendance: { ...saved, result: null } }])).toBeNull()
    expect(buildCloseBody('in_person', '', [])).toBeNull()
  })
  it('closes from saved failures and absences without posting another session or planned date', () => {
    expect(buildCloseBody('in_person', '2026-09-30', [
      { offline_attendance: saved },
      { offline_attendance: { ...saved, attended: false, result: null, score: null } },
    ])).toEqual({})
  })
  it('online close carries no session', () => {
    expect(buildCloseBody('online', '2026-09-15', [])).toEqual({ trained_on: '2026-09-15' })
    expect(buildCloseBody('online', '', [])).toBeNull()
  })
  it('links the configured wave and course to the sole training writer', () => {
    expect(waveLogHref({ wave_id: 7, course_name: 'Safety & Care' })).toBe('#log/new?wave=7&course=Safety%20%26%20Care')
  })
})

describe('notSelectedProblem (C6)', () => {
  it('mirrors the server contract', () => {
    expect(notSelectedProblem(null, '')).toBe('Pick a reason.')
    expect(notSelectedProblem('other', ' ')).toBe('Required when Other is chosen')
    expect(notSelectedProblem('other', 'left the city')).toBeNull()
    expect(notSelectedProblem('below_n_floor', '')).toBeNull()
  })
})
