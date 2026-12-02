/**
 * V2-specialist C2/C16 — hash cutover assertions (spec 217).
 *
 *   #specialist:{digits} → screen e2 (the record)      — SCREEN-LIST:195
 *   bare #specialist     → screen e1 (search)          — never rebound
 *   legacy #specialist-profile:{id} and #e2:{id} resolve to e2 (R69)
 *   #specialist:{id}:exit keeps rest "id:exit" on e2 until V2-EXIT registers (master lld R-3)
 */
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { parseSlug, slugFor } from '../hash'

describe('V2-specialist hash contract', () => {
  it('#specialist:{digits} resolves to the record (e2)', () => {
    expect(parseSlug('specialist:592')).toEqual({ screen: 'e2', rest: '592' })
  })

  it('bare #specialist stays search (e1)', () => {
    expect(parseSlug('specialist')).toEqual({ screen: 'e1', rest: null })
  })

  it('legacy slugs still resolve (R69)', () => {
    expect(parseSlug('specialist-profile:592').screen).toBe('e2')
    expect(parseSlug('e2:592').screen).toBe('e2')
    expect(parseSlug('e1').screen).toBe('e1')
  })

  it('#specialist:{id}:exit carries the exit suffix through rest', () => {
    expect(parseSlug('specialist:592:exit')).toEqual({ screen: 'e2', rest: '592:exit' })
    expect(slugFor('e2', 592, 'exit')).toBe('specialist-profile:592:exit')
  })

  it('App.tsx mounts the record behind the V2_SPECIALIST_RECORD flag with E2Profile as fallback', () => {
    const app = readFileSync(resolve(__dirname, '../../App.tsx'), 'utf8')
    expect(app).toContain("case 'e2'")
    expect(app).toContain('VITE_V2_SPECIALIST_RECORD')
    expect(app).toContain('SpecialistRecordApp')
    expect(app).toContain('E2Profile') // flag-off rollback path kept (C2 postcondition)
    // 2026-09-10: force E2Profile until V2 restores photo/contact/NPS/age-mix/TrainingAcademy.
    expect(app).toContain('V2_SPECIALIST_RECORD_REQUESTED')
    expect(app).toMatch(/V2_SPECIALIST_RECORD_ON\s*=\s*false\s*&&\s*V2_SPECIALIST_RECORD_REQUESTED/)
  })
})
