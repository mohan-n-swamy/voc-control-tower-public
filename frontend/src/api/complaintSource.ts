/**
 * complaintSource.ts — V2-COMPLAINT wire types + URL builders (spec 217, pack C2).
 *
 * Mirrors src/services/voc_complaints_api/routes_complaint_source.py snake_case
 * verbatim. Read-only: the panel's three writes (route · canonical category ·
 * attribution correction) are NOT served by this module — see
 * ComplaintSourcePanel.tsx for the honest disabled states.
 */

import { apiDownload } from './client'

export type Agreement = 'agree' | 'disagree' | 'unknown'
export type WireState = 'live' | 'needs_live_wire'

export interface CaseStatus {
  state_code: number      // E1a — 0810..0870 family
  alias: string
  pipeline_status: string | null
}

export interface SignalSide {
  metric_id: 'voc-complaints-linked' | 'painful-prick-events'
  label: string           // "VPP (verified complaints)" | "VPP (survey)" — never share a header
  count_8w: number | null // null → em dash, never 0-by-default
  denominator_n: number | null
  wire_state: WireState
  rows_href: string
  denominator_rows_href: string | null
}

export interface SpecialistRef {
  specialist_id: number
  emp_id: string | null
  name_canonical: string | null
  href: string
  doj: string | null
  employment_state: string | null
}

export interface HubRef {
  hub_id: number
  hub_name: string | null
  city: string | null
  href: string
}

export interface CohortBadge { cohort_id: number; cohort_name: string; cohort_type: string }

export interface InterventionRef {
  intervention_id: number
  type: string
  occurred_on: string
  logged_by: string
}

export interface RawRowRef {
  request_id: string
  alnum_request_id: string | null
  specialist_id: number | null
  hub: string | null
  city: string | null
  channel: string | null
  event_timestamp: string | null
  voc_case_id: number | null
  case_status: CaseStatus | null
  source: 'complaint' | 'survey'
}

export interface BelowFold {
  recent_raw_rows: RawRowRef[]
  hub_complaint_count_8w: number | null
  hub_survey_count_8w: number | null
  hub_denominator_n: number | null
  specialist_rows_href: string
  hub_rows_href: string
  hub_complaint_rows_href: string
  hub_denominator_rows_href: string
}

export interface SentenceSlots {
  'request-id': string | null
  'specialist-name': string | null
  'hub-name': string | null
  'verified-complaints': number | null
  'survey-painful-pricks': number | null
  draws: number | null
  weeks: number
  agreement: Agreement
  'cohort-name': string | null
  'cohort-type': string | null
  'intervention-type': string | null
  'intervention-date': string | null
  'route-recommendation': 'trainer' | 'hmo' | null
}

export interface SourcePanelResponse {
  voc_case_id: number
  case_status: CaseStatus
  sentence_slots: SentenceSlots
  specialist: SpecialistRef | null
  hub: HubRef | null
  channel: string | null
  signals: [SignalSide, SignalSide]
  agreement: Agreement
  cohort_badge: CohortBadge | null
  last_intervention: InterventionRef | null
  customer_comment_masked: string | null
  patient_number_masked: string | null
  nps_score: number | null
  below_fold: BelowFold
  route_recommendation: 'trainer' | 'hmo' | null
  as_of: string
  provisional: boolean
  period: { grain: string; since: string; until: string; weeks: number }
  test_excluded: { specialist: number; hubs: number }
  blocked_on: string[]
}

export const DASH = '—'

export function sourcePanelUrl(vocCaseId: number, weeks = 8): string {
  return `/voc-complaints/v1/voc/case/${vocCaseId}/source-panel?weeks=${weeks}`
}

export function sourcePanelCsvUrl(vocCaseId: number, weeks = 8): string {
  return `/voc-complaints/v1/voc/case/${vocCaseId}/source-panel/export.csv?weeks=${weeks}`
}

/** R2 / PUB-1: the browser hits the server URL; rows are never assembled from React state. */
export function downloadSourcePanelCsv(vocCaseId: number, weeks = 8): Promise<void> {
  return apiDownload(sourcePanelCsvUrl(vocCaseId, weeks), `source-panel_${vocCaseId}.csv`)
}

const n = (v: number | null | undefined): string => (v === null || v === undefined ? DASH : String(v))
const s = (v: string | null | undefined): string => (v ? v : DASH)

export interface ComposedSentence {
  headline: string      // "Request X was drawn by Y, Z hub — <agreement>."
  agreement: string     // the clause rendered in orange inside the headline
  bullets: [string, string, string]
}

/**
 * composeComplaintSentence — the one pure function per screen (shared lld §5.2).
 * Shape is the mock's verdict block (design/V2-COMPLAINT.html:91-95): headline +
 * three bullets. Every slot is a wire value or an em dash; nothing is invented
 * (hld §6 / prompt UNKNOWABLE). Agreement is data-driven, never hardcoded.
 */
export function composeComplaintSentence(slots: SentenceSlots): ComposedSentence {
  const agreement =
    slots.agreement === 'agree' ? 'the signals agree'
    : slots.agreement === 'disagree' ? 'the signals disagree'
    : DASH
  const headline = `Request ${s(slots['request-id'])} was drawn by ${s(slots['specialist-name'])}, ${s(slots['hub-name'])} hub — ${agreement}.`
  const window = `${slots.weeks} weeks`
  const cohort = slots['cohort-name']
    ? `In cohort ${slots['cohort-name']} (${s(slots['cohort-type'])})`
    : 'Not in any cohort'
  const intervention = slots['intervention-type']
    ? `last intervention ${slots['intervention-type']} on ${s(slots['intervention-date'])}`
    : 'no intervention logged'
  return {
    headline,
    agreement,
    bullets: [
      `${n(slots['verified-complaints'])} verified complaints and ${n(slots['survey-painful-pricks'])} survey painful pricks in ${window} on ${n(slots.draws)} draws`,
      `${cohort}; ${intervention}`,
      `Route recommended: ${s(slots['route-recommendation'])}`,
    ],
  }
}
