/**
 * fleetHelpers.test.ts — pins the R43 template character-for-character (C3), the C8
 * not-yet-split render, and the period arithmetic. The probe figures below live ONLY in
 * this fixture (prompt §FIRST SENTENCE); fleetHelpers.ts carries no numeric literal.
 */
import { describe, it, expect } from 'vitest'
import {
  composeFleetSentence,
  formatChannelCell,
  isoWeekKey,
  stepPeriod,
  slotStatus,
  windowLabel,
  rowsLabel,
  type FleetSentenceSlots,
} from './fleetHelpers'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const PROBE: FleetSentenceSlots = {
  period_label: 'Week 34',
  scope_label: 'national',
  drew_n: 942,
  at_home_n: 612,
  occ_n: 283,
  not_yet_split_n: 47,
  rostered_idle_n: 602,
  joiners_n: 23,
  joiners_at_home_n: 14,
  joiners_occ_n: 7,
  joiners_e_clinic_n: 2,
  certified_before_first_draw_n: 19,
  certified_before_first_draw_of: 23,
  refresher_certified_pct: 91,
  test_excluded_specialists: 430,
  test_excluded_hubs: 21,
}

const LOCKED =
  'Week 34, national: 942 FieldSpecialist drew at least one completed order — 612 At-Home, 283 ServiceHub, 47 in channels not yet split. ' +
  '602 more are on the roster with no draws this period. 23 joined this week (14 · 7 · 2); 19 of 23 certified before first draw. ' +
  'Post-induction refresher: 91% of those who drew hold an active certification. Test entities excluded: 430 FieldSpecialist, 21 hubs.'

describe('composeFleetSentence (R43, SCREENS-BY-JOB.md:191)', () => {
  it('reproduces the locked sentence from the probe sample, character for character', () => {
    expect(composeFleetSentence(PROBE)).toBe(LOCKED)
  })

  it('renders every null slot as an em dash and the refresher clause as "— not wired"; never NaN, never 0', () => {
    const nulls: FleetSentenceSlots = {
      ...PROBE,
      drew_n: null, at_home_n: null, occ_n: null, not_yet_split_n: null, rostered_idle_n: null,
      joiners_n: null, joiners_at_home_n: null, joiners_occ_n: null, joiners_e_clinic_n: null,
      certified_before_first_draw_n: null, certified_before_first_draw_of: null,
      refresher_certified_pct: null, test_excluded_specialists: null, test_excluded_hubs: null,
    }
    const s = composeFleetSentence(nulls)
    expect(s).toBe(
      'Week 34, national: — FieldSpecialist drew at least one completed order — —' +
      ' At-Home, — ServiceHub, — in channels not yet split. — more are on the roster with no draws this period. ' +
      '— joined this week (— · — · —); — of — certified before first draw. ' +
      'Post-induction refresher: — not wired of those who drew hold an active certification. Test entities excluded: — FieldSpecialist, — hubs.',
    )
    expect(s).not.toMatch(/NaN|undefined|\b0\b/)
    expect(slotStatus(nulls)).toContain('not wired')
    expect(slotStatus(PROBE)).toContain('live registry slot')
  })

  it('production helper file carries none of the probe literals', () => {
    const src = readFileSync(resolve(__dirname, 'fleetHelpers.ts'), 'utf8')
    expect(src).not.toMatch(/\b(942|612|283|602|430)\b/)
  })
})

describe('formatChannelCell (C8, GAP-5 / MEA-7)', () => {
  it('renders the literal for a not-yet-split channel, never 0, — or empty', () => {
    const out = formatChannelCell({ channel: 'e_clinic', split_state: 'channel_not_yet_split', active_n: null })
    expect(out).toBe('channel not yet split')
    expect(out).not.toBe('0')
    expect(out).not.toBe('—')
    expect(out).not.toBe('')
  })
  it('renders a wired count, and an em dash for a null count', () => {
    expect(formatChannelCell({ channel: 'at_home', split_state: null, active_n: 12 })).toBe('12')
    expect(formatChannelCell({ channel: 'at_home', split_state: null, active_n: null })).toBe('—')
  })
})

describe('period helpers', () => {
  it('ISO week keys and stepping', () => {
    expect(isoWeekKey(new Date(2026, 7, 19))).toBe('2026-W34')
    expect(stepPeriod('2026-W34', -1)).toBe('2026-W33')
    expect(stepPeriod('2026-W01', -1)).toBe('2025-W52')
    expect(stepPeriod('2026-08', -8)).toBe('2025-12')
    expect(stepPeriod('2026-12', 1)).toBe('2027-01')
  })
  it('labels', () => {
    expect(windowLabel('2026-08-17', '2026-08-23')).toBe('17 to 23 Aug')
    expect(windowLabel('2026-08-31', '2026-09-06')).toBe('31 Aug to 6 Sep')
    expect(rowsLabel(12)).toBe('→ 12 rows')
    expect(rowsLabel(null)).toBe('→ — rows')
  })
})
