/**
 * specialistData.ts — types only.
 *
 * 2026-05-16 Phase-2 fixture-rip: removed `SPECIALIST_LEADERBOARD`,
 * `SPECIALIST_PROFILE`, `SPECIALIST_SEARCH_RESULTS`, `DRAW_DETAIL` data constants.
 * Type definitions (LeaderboardRow, ProfileChip, ProfileViolation,
 * ProfileTraining, ProfileQuote, Profile) preserved so E1/E2 screens can keep
 * their props without owning their own type files.
 *
 * Audit: docs/audits/2026-05-16-phase2-fixture-rip-audit.md.
 */

export interface LeaderboardRow {
  rank: number
  emp_id: string
  specialist_id: number
  name: string
  hub: string
  city: string
  value: number
  unit: string
  draws: number
  surveys?: number  // mig 109: NPS-completed survey count in window
  tenure: string
}

export interface ProfileChip {
  key: string
  label: string
  k90: number | string
  lifetime: number | string
  unit: string
}

export interface ProfileViolation {
  date: string
  reason: string
  category: string
  issue: string
  points: number
  request_id: string
}

export interface ProfileTraining {
  name: string
  kind: string
  status: string
  score: number | null
  date: string
}

export interface ProfileQuote {
  quote: string
  request_id: string
  nps: number
  date: string
}

/**
 * The shape consumed by E2Profile. Built from a live
 * `SpecialistProfileResponse` — see E2Profile.tsx `liveToProfile`.
 *
 * (was previously `typeof SPECIALIST_PROFILE` which depended on a fixture object;
 * post-rip it is a real interface so the page can declare its props without
 * importing fixture data.)
 */
export interface Profile {
  emp_id: string
  specialist_id: number
  name: string
  initials: string
  photo_url: string | null
  is_hmo: boolean
  stripe: string
  status: 'active' | 'exited'
  hub: string
  city: string
  shift: string
  doj: string
  tenure: string
  dob_year: number
  phone_last4: string
  hmo_name: string
  hmo_email: string
  sparse: boolean
  chips: ProfileChip[]
  violations: ProfileViolation[]
  training: ProfileTraining[]
  feedback_best: ProfileQuote[]
  feedback_worst: ProfileQuote[]
  /** Rejoin history — sibling specialist_ids under same person_id (mobile+name+city
   *  exact match, mig 107). Empty array when no rejoins. */
  prior_employments: ProfilePriorEmployment[]
}

export interface ProfilePriorEmployment {
  specialist_id: number
  emp_id: string | null
  doj: string | null
  leaver_date: string | null
  hub_name: string | null
  sub_function: string | null
  employment_type: string | null
  status: string | null
}

/* ─────────────────────────────────────────────────────────────────────
 * DEMO-ONLY: used by E3Draw walkthrough — NOT in pilot. Will be removed
 * when E3 draw drill-down wires to a real /v1/draw/{request_id} endpoint.
 * ───────────────────────────────────────────────────────────────────── */

export const DRAW_DETAIL = {
  request_id: 'BLR1007556',
  scheduled_at: '12 May 2026 · 08:30',
  arrived_time: '08:48',
  minutes_late: 18,
  nps: 2,
  nps_max: 5,
  nps_comment: 'Pricked me 3 times before getting blood. Very painful. He didn\'t even apologise.',
  vpp_painful: true,
  vpp_scale: 6,
  specialist_name: 'Rajesh Kumar',
  specialist_id: 10234,
  specialist_emp: 'EH12345',
  specialist_hub: 'BLR-EastHub',
  patient_name: '[ANANYA K]',
  patient_mobile_last4: '4488',
  attempts: 3,
  voc_complaint_count: 1,
  voc_case_id: 'VOC-26-04532',
}
