/**
 * govHelpers.ts — pure functions for V2-GOV (spec 217, C3 / C6 / C8b / C9).
 *
 * The first-sentence TEMPLATE lives here and only here (hld §6, second
 * design-it-twice): the server returns slot values, this file composes. A null
 * slot renders an em dash, never 0 and never an invented figure (R43, prompt
 * §UNKNOWABLE). No PNG helper is imported anywhere in this folder (F2 carve-out).
 */
import type { FeedState, JobState, PartitionState } from '../../api/governance'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'

export const DASH = '—'

export interface GovSentenceSlots {
  exit_view_count: number | null
  exit_download_count: number | null
  exit_people_count: number | null
  all_with_purpose: boolean | null
  joiner_export_count: number | null
  pii_reveal_count: number | null
  /** three, in order: fact build · sheet render · reconciliation */
  job_states: JobState[] | null
  /** rendered "02:40 IST"-shaped from the live as_of, never a literal */
  as_of_ist: string | null
  /** 'difficult-vein' today; null = every feed fresh */
  not_wired_feed: string | null
  pending_scope_changes: number | null
}

export const EMPTY_SLOTS: GovSentenceSlots = {
  exit_view_count: null,
  exit_download_count: null,
  exit_people_count: null,
  all_with_purpose: null,
  joiner_export_count: null,
  pii_reveal_count: null,
  job_states: null,
  as_of_ist: null,
  not_wired_feed: null,
  pending_scope_changes: null,
}

/** Locked literal copy — design/V2-GOV.html verdict + write surfaces. */
export const COPY = {
  csvOnly: 'CSV only on this screen. A log is a record, not a picture: there is no PNG export of the access log.',
  noPng: 'no PNG — a log is not a chart',
  revokeStays: 'Their exports and views stay in the log.',
  revokeSecond: 'Revoking removes future access, not the record of past access.',
  rebuildConfirm: 'the nightly build will recompute this partition; screens show it as degraded until then.',
  dormantFlag: 'dormant, no use in 60 days',
  notAvailable: 'not available at your tier',
} as const

export const JOB_LABEL: Record<string, string> = {
  'fact build': 'Nightly fact build',
  'sheet render': 'Sheet render',
  reconciliation: 'Reconciliation',
}

export const FEED_LABEL: Record<string, string> = {
  'scorecard sync': 'Scorecard sync',
  'penalty sync': 'Penalty sync',
  'MPLE module sync': 'MPLE module sync',
  'people (Darwinbox)': 'People (Darwinbox)',
  'hematoma (Customer VOC ingest)': 'Hematoma (Customer VOC ingest)',
  'difficult vein': 'Difficult vein',
}

export const FEED_NOTE: Record<string, string> = {
  'scorecard sync': 'Writes the hub and FieldSpecialist scorecards.',
  'penalty sync': 'Writes penalty events against FieldSpecialist records.',
  'MPLE module sync': 'Certification shares lag when this runs late. Owner: the learning platform.',
  'people (Darwinbox)': 'Joins, moves and leavers. Feeds the pending scope-change list.',
  'hematoma (Customer VOC ingest)': 'VOC-verified hematoma reports.',
  'difficult vein': `Scheduler DV feed: ${NEEDS_LIVE_WIRE}. Dashed values are unknown, not zero.`,
}

export function n(v: number | null | undefined): string {
  return v === null || v === undefined ? DASH : String(v)
}

export function fmtIstTime(iso: string | null | undefined): string | null {
  if (!iso) return null
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return null
  const parts = new Intl.DateTimeFormat('en-IN', {
    timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hour12: false,
  }).format(d)
  return `${parts} IST`
}

/** "27 Aug 02:15 IST" — chrome-bar stamp shape from the mock. */
export function fmtIstStamp(iso: string | null | undefined): string {
  if (!iso) return DASH
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return DASH
  const f = new Intl.DateTimeFormat('en-IN', {
    timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false,
  }).formatToParts(d)
  const p = Object.fromEntries(f.map(x => [x.type, x.value]))
  return `${p.day} ${p.month} ${p.hour}:${p.minute} IST`
}

/** "Jul 2026" from "2026-07-01". */
export function fmtMonth(iso: string | null | undefined): string {
  if (!iso) return DASH
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return new Intl.DateTimeFormat('en-GB', { timeZone: 'UTC', month: 'short', year: 'numeric' }).format(d)
}

function jobsClause(states: JobState[] | null): string {
  if (!states || states.length !== 3) return `Nightly fact build, sheet render and reconciliation all ${DASH}`
  if (states.every(s => s === 'green')) return 'Nightly fact build, sheet render and reconciliation all green'
  return `Nightly fact build ${states[0]}, sheet render ${states[1]} and reconciliation ${states[2]}`
}

/** The four verdict bullets, in the mock's order. */
export function composeGovBullets(s: GovSentenceSlots): [string, string, string, string] {
  const purposed = s.all_with_purpose === null ? DASH : s.all_with_purpose ? 'all with a purpose' : 'NOT all with a purpose'
  const feeds = s.not_wired_feed === null
    ? (s.job_states === null ? `every feed ${DASH}` : 'every feed fresh')
    : `every feed fresh except ${s.not_wired_feed} (${NEEDS_LIVE_WIRE})`
  return [
    `${n(s.exit_view_count)} exit-evidence views and ${n(s.exit_download_count)} exit-evidence downloads by ${n(s.exit_people_count)} people, ${purposed}.`,
    `${n(s.joiner_export_count)} joiner-list exports and ${n(s.pii_reveal_count)} PII reveals.`,
    `${jobsClause(s.job_states)} as of ${s.as_of_ist ?? DASH} today; ${feeds}.`,
    `${n(s.pending_scope_changes)} scope changes pending from Darwinbox.`,
  ]
}

/**
 * Locked literal (prompt §FIRST SENTENCE, 02:40 IST variant):
 * "Last 30 days: {views} exit-evidence views and {downloads} exit-evidence downloads by {people} people,
 *  all with a purpose; {joiner} joiner-list exports; {reveals} PII reveals. Nightly fact build, sheet render
 *  and reconciliation all {green} as of {02:40 IST} today; every feed fresh except {difficult-vein (not wired)}.
 *  {3} scope changes pending from Darwinbox."
 */
export function composeGovSentence(s: GovSentenceSlots): string {
  const purposed = s.all_with_purpose === null ? DASH : s.all_with_purpose ? 'all with a purpose' : 'NOT all with a purpose'
  const feeds = s.not_wired_feed === null
    ? (s.job_states === null ? `every feed ${DASH}` : 'every feed fresh')
    : `every feed fresh except ${s.not_wired_feed} (${NEEDS_LIVE_WIRE})`
  return (
    `Last 30 days: ${n(s.exit_view_count)} exit-evidence views and ${n(s.exit_download_count)} exit-evidence downloads by ` +
    `${n(s.exit_people_count)} people, ${purposed}; ${n(s.joiner_export_count)} joiner-list exports; ` +
    `${n(s.pii_reveal_count)} PII reveals. ${jobsClause(s.job_states)} as of ${s.as_of_ist ?? DASH} today; ${feeds}. ` +
    `${n(s.pending_scope_changes)} scope changes pending from Darwinbox.`
  )
}

/** Mock headline: "Last 30 days: every access was purposed, every nightly job is green, and 3 scope changes are waiting on you." */
export function composeGovHeadline(s: GovSentenceSlots): string {
  const access = s.all_with_purpose === null ? `access purpose ${DASH}` : s.all_with_purpose ? 'every access was purposed' : 'NOT every access was purposed'
  const jobs = s.job_states === null
    ? `nightly job state ${DASH}`
    : s.job_states.every(j => j === 'green') ? 'every nightly job is green' : 'not every nightly job is green'
  const pending = s.pending_scope_changes === null ? `${DASH} scope changes are waiting on you` : `${s.pending_scope_changes} scope change${s.pending_scope_changes === 1 ? ' is' : 's are'} waiting on you`
  return `Last 30 days: ${access}, ${jobs}, and ${pending}.`
}

/** 3040 Suspended renders DEGRADED, never zero (lld §5). */
export function partitionStateLabel(state: PartitionState | number | null | undefined): string {
  if (state === 3040 || state === 'suspended') return 'degraded'
  if (state === 3030 || state === 'degraded') return 'degraded'
  if (state === null || state === undefined) return DASH
  return 'built'
}

export type Tone = 'green' | 'red' | 'accent' | 'wire' | 'neutral'

export function jobTone(state: JobState | null): Tone {
  if (state === 'green') return 'green'
  if (state === 'new failure') return 'red'
  if (state === 'known baseline') return 'accent'
  return 'neutral' // blind — never drawn green
}

export function feedTone(state: FeedState | null): Tone {
  if (state === 'fresh') return 'green'
  if (state === 'failed') return 'red'
  if (state === 'stale') return 'accent'
  if (state === 'not wired') return 'wire'
  return 'neutral'
}

export function partitionTone(state: PartitionState | null): Tone {
  if (state === 'built') return 'green'
  if (state === 'degraded' || state === 'suspended') return 'accent'
  return 'neutral'
}

export function scopeLabel(scopeType: string, scopeValue: string): string {
  if (scopeType === 'national') return 'National'
  if (scopeType === 'city') return `city ${scopeValue}`
  if (scopeType === 'hubs') {
    try {
      const ids = JSON.parse(scopeValue) as unknown
      if (Array.isArray(ids)) return `${ids.length} hub${ids.length === 1 ? '' : 's'}`
    } catch { /* fall through */ }
    return 'hubs'
  }
  return scopeValue
}

export const TIER_LABEL: Record<string, string> = {
  trainer: 'Trainer',
  hmo: 'HMO',
  logistic_manager: 'Logistic Manager',
  city_head: 'City head',
  training_team: 'Training lead',
  rbac_admin: 'RBAC admin',
  voc_agent: 'VoC agent',
  stakeholder: 'Stakeholder',
}

export function tierLabel(tier: string | null | undefined): string {
  if (!tier) return DASH
  return TIER_LABEL[tier] ?? tier
}

export const PENDING_KIND_LABEL: Record<string, string> = {
  join: 'Join',
  move: 'Move',
  leaver: 'Leaver with active grant',
}

export function unresolvedHmoSentence(count: number | null, total: number | null): string {
  return `Logistic Managers and city heads hold the city scope value; HMOs resolve from the hub register. ${n(count)} of ${n(total)} HMO ids currently do not resolve and are listed here. Dormant grants, no use in 60 days, are flagged for review rather than revoked automatically.`
}

/** Month floor for the rebuild sheet — R5. */
export const REBUILD_FLOOR = '2026-01'

export function monthKey(iso: string): string {
  return iso.slice(0, 7)
}
