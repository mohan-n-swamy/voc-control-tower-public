// C9 — C4b sentence pinned character-for-character (fixture figures live here only).
import { describe, expect, it } from 'vitest'
import { composeReportSentence, formatDateSpan, type ReportSlots } from './composeReportSentence'

const FULL_SLOTS: ReportSlots = {
  scope_label: 'National',
  period_type_label: 'ISO week',
  period_number: 34,
  period_start: '2026-08-18',
  period_end: '2026-08-24',
  is_provisional: true,
  vpp_per_1000: 4.6,
  mpp_per_1000: 2.1,
  hematoma_per_1000: 1.9,
  orders_completed: 41300,
  nps_surveys: 3250,
  nps_response_rate: 7.9,
  specialist_nps: 71,
  nps_detractors: 210,
  vpp_per_1000_pediatric: 6.8,
  vpp_per_1000_geriatric: 5.1,
  test_excluded_specialists: 430,
  test_excluded_hubs: 21,
}

const ALL_NULL: ReportSlots = {
  scope_label: null,
  period_type_label: null,
  period_number: null,
  period_start: null,
  period_end: null,
  is_provisional: false,
  vpp_per_1000: null,
  mpp_per_1000: null,
  hematoma_per_1000: null,
  orders_completed: null,
  nps_surveys: null,
  nps_response_rate: null,
  specialist_nps: null,
  nps_detractors: null,
  vpp_per_1000_pediatric: null,
  vpp_per_1000_geriatric: null,
  test_excluded_specialists: null,
  test_excluded_hubs: null,
}

describe('composeReportSentence (R43 locked template)', () => {
  it('full slots reproduce the locked first sentence character for character', () => {
    expect(composeReportSentence(FULL_SLOTS)).toBe(
      'National, ISO week 34 (18–24 Aug, provisional): VPP/1000 4.6, MPP/1000 2.1, Hematoma/1000 1.9 on 41,300 completed orders; 3,250 surveys (7.9% response), FieldSpecialist NPS 71, 210 detractors. Pediatric VPP 6.8, geriatric 5.1. Test entities excluded: 430 FieldSpecialist, 21 hubs.',
    )
  })

  it('all-null slots render em dashes in every figure position and keep the skeleton', () => {
    const s = composeReportSentence(ALL_NULL)
    expect(s).toBe(
      '—, — — (—): VPP/1000 —, MPP/1000 —, Hematoma/1000 — on — completed orders; — surveys (—% response), FieldSpecialist NPS —, — detractors. Pediatric VPP —, geriatric —. Test entities excluded: — FieldSpecialist, — hubs.',
    )
    expect(s).not.toMatch(/\b0\b/)
  })

  it('is_provisional=false drops the provisional tag', () => {
    expect(composeReportSentence({ ...FULL_SLOTS, is_provisional: false })).toContain('(18–24 Aug):')
  })

  it('date span crosses a month boundary honestly', () => {
    expect(formatDateSpan('2025-12-29', '2026-01-04')).toBe('29 Dec–4 Jan')
  })
})
