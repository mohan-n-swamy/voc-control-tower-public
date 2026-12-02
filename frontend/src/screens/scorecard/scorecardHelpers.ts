/**
 * V2-SCORECARD sentence composer (C3) + drill-link helpers.
 *
 * Every number is a slot (R43): null → em dash, never 0. No LLM on this path.
 * TEMPLATES is byte-identical to the Python twin
 * src/services/specialist_360_api/scorecard_sentence.py (the CSV header) — a pytest
 * parses this file and asserts the two stay equal, so the screen and the export
 * cannot disagree. Locked shapes: design/prompts/V2-SCORECARD.txt:53-58.
 */

import type { SentenceSlots } from '../../api/scorecard'

export const DASH = '—'

export const NO_SCOPE_MESSAGE =
  'No hubs are assigned to you in the hub register. Ask the logistics lead to set the HMO on your hubs; until then this page has no scope to show.'

export const FLOOR_CLAUSE = 'your own rate is not shown below the floor'

export const LOCKED_PROBE_CAPTION = 'locked probe figure, 2026-08-28'

// Slot syntax: {name}. Keep in lock-step with scorecard_sentence.py TEMPLATES.
export const TEMPLATES: Record<string, string> = {
  'hmo_all_clear.headline': 'No action flagged by available scorecard measures this {period_noun}.',
  'hmo_all_clear.b1':
    'Your {hub_count} hubs and {specialist_count} FieldSpecialist: {hematoma_count} hematomas, {painful_prick_count} painful pricks across {painful_prick_people} people, {repeated_clause}.',
  'hmo_all_clear.b2':
    '{violation_count} violations and {overdue_course_count} courses overdue. Your team is at or better than the {city_name} average on available measures.',
  'hmo_all_clear.b2_unavailable': '{violation_count} violations. Your team is at or better than the {city_name} average on available measures.',
  'hmo_all_clear.b3':
    'Your own VPP {own_vpp} on {own_orders} completed orders (response {own_response_pct}%); team {team_vpp} on {team_orders} (response {team_response_pct}%).',
  'hmo_all_clear.b3_floor':
    'Your own VPP: {floor_clause} ({own_orders} completed orders, response {own_response_pct}%); team {team_vpp} on {team_orders} (response {team_response_pct}%).',
  'hmo_all_clear.b4': 'Data to {data_to}; last {period_noun} is provisional.',
  'hmo_all_clear.b4_settled': 'Data to {data_to}.',
  'hmo_not_clear.headline': 'One thing to act on: {flagged_specialist_name} ({flagged_hub} hub).',
  'hmo_not_clear.b1':
    '{flagged_pricks_this_week} painful pricks last {period_noun} and {flagged_pricks_prior_week} the {period_noun} before, all on {flagged_segment}.',
  'hmo_not_clear.b2_none': 'No intervention logged.',
  'hmo_not_clear.b2_logged': 'Intervention logged.',
  'hmo_not_clear.b2_unknown': 'Intervention state {dash}.',
  'hmo_not_clear.b3_discipline':
    'Your team is below the city average on discipline: on-time arrival {ontime_unit}% against {ontime_city}%.',
  'hmo_not_clear.b3_other': 'Your team is below the city average on {duty_flagged}.',
  'hmo_not_clear.b3_clear': 'Your team is at or better than the city average on available measures.',
  'hmo_not_clear.b4': 'At or better than the city average: {other_duties}.',
  'city.headline': '{city_name}: {teams_needing_action} of {hmo_team_count} HMO teams need action this {period_noun}.',
  'city.flag_performance':
    '{hub} (HMO {hmo}) is below the city average on performance for the {weeks_below} {period_noun} running.',
  'city.flag_discipline': '{hub} (HMO {hmo}) is below on discipline: on-time arrival {ontime_unit}% against {ontime_city}%.',
  'city.flag_learning': '{hub} (HMO {hmo}) is below on learning.',
  'city.occ_clear': 'The ServiceHub group ({occ_hub_count} hubs, no HMO by design) is at the city average on available measures.',
  'city.occ_below': 'The ServiceHub group ({occ_hub_count} hubs, no HMO by design) is below the city average on {occ_below_duties}.',
  'city.no_hmo': '{no_hmo_athome_count} At-Home hubs have no HMO on record: ask the logistics lead.',
  'national.headline': '{cities_flagged} of {cities_total} cities have an HMO team persistently below their own city average.',
  'national.b1': 'Below on performance for {consecutive_weeks} consecutive {period_noun}s.',
  'national.b2': '{city_share_city} carries {city_share_of_flagged} of the {flagged_team_total} flagged teams.',
}

const DUTIES: readonly string[] = ['performance', 'discipline', 'learning']

export function fmtInt(value: number | null | undefined): string {
  if (value === null || value === undefined) return DASH
  return Math.trunc(value).toLocaleString('en-US')
}

export function fmtRate(value: number | null | undefined): string {
  if (value === null || value === undefined) return DASH
  return value.toFixed(1)
}

const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

export function fmtDate(value: string | null | undefined): string {
  if (!value) return DASH
  const d = new Date(`${value.slice(0, 10)}T00:00:00Z`)
  if (Number.isNaN(d.getTime())) return DASH
  const wd = (d.getUTCDay() + 6) % 7
  return `${WEEKDAYS[wd]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`
}

function fill(key: string, slots: Record<string, string> = {}): string {
  let out = TEMPLATES[key]
  Object.entries(slots).forEach(([name, val]) => {
    out = out.split(`{${name}}`).join(val)
  })
  return out.split('{dash}').join(DASH)
}

function periodNoun(slots: SentenceSlots): string {
  if (slots.period_type === 'week') return 'week'
  if (slots.period_type === 'month') return 'month'
  return 'period'
}

function ordinal(n: number | null | undefined): string {
  if (n === null || n === undefined) return DASH
  const v = Math.trunc(n)
  const mod100 = v % 100
  const suffix = mod100 >= 10 && mod100 <= 20 ? 'th' : ({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[v % 10] ?? 'th'
  return `${v}${suffix}`
}

function joinDuties(duties: string[]): string {
  const caps = duties.map(d => d.charAt(0).toUpperCase() + d.slice(1))
  if (caps.length === 0) return DASH
  if (caps.length === 1) return caps[0]
  return `${caps.slice(0, -1).join(', ')} and ${caps[caps.length - 1].toLowerCase()}`
}

export interface SentenceLines {
  headline: string
  bullets: string[]
}

function composeAvailableScorecardLines(slots: SentenceSlots): SentenceLines {
  const availableDuties = slots.learning_state === 'live' ? DUTIES : DUTIES.filter(d => d !== 'learning')
  const noun = periodNoun(slots)
  if (slots.variant === 'unresolved') return { headline: NO_SCOPE_MESSAGE, bullets: [] }

  if (slots.variant === 'hmo_all_clear') {
    const repeated = slots.painful_prick_repeated
    const repeatedClause =
      repeated === null || repeated === undefined
        ? `repeats ${DASH}`
        : Math.trunc(repeated) === 0
          ? 'none repeated'
          : `${fmtInt(repeated)} repeated`
    const b3Key = slots.own_below_floor === true ? 'hmo_all_clear.b3_floor' : 'hmo_all_clear.b3'
    const b4Key = slots.is_provisional !== false ? 'hmo_all_clear.b4' : 'hmo_all_clear.b4_settled'
    return {
      headline: fill('hmo_all_clear.headline', { period_noun: noun }),
      bullets: [
        fill('hmo_all_clear.b1', {
          hub_count: fmtInt(slots.hub_count),
          specialist_count: fmtInt(slots.specialist_count),
          hematoma_count: fmtInt(slots.hematoma_count),
          painful_prick_count: fmtInt(slots.painful_prick_count),
          painful_prick_people: fmtInt(slots.painful_prick_people),
          repeated_clause: repeatedClause,
        }),
        fill(slots.learning_state === 'live' ? 'hmo_all_clear.b2' : 'hmo_all_clear.b2_unavailable', {
          violation_count: fmtInt(slots.violation_count),
          overdue_course_count: fmtInt(slots.overdue_course_count),
          city_name: slots.city_name ?? DASH,
        }),
        fill(b3Key, {
          floor_clause: FLOOR_CLAUSE,
          own_vpp: fmtRate(slots.own_vpp),
          own_orders: fmtInt(slots.own_orders),
          own_response_pct: fmtRate(slots.own_response_pct),
          team_vpp: fmtRate(slots.team_vpp),
          team_orders: fmtInt(slots.team_orders),
          team_response_pct: fmtRate(slots.team_response_pct),
        }),
        fill(b4Key, { data_to: fmtDate(slots.data_to), period_noun: noun }),
      ],
    }
  }

  if (slots.variant === 'hmo_not_clear') {
    const logged = slots.intervention_logged
    const b2Key =
      logged === null || logged === undefined ? 'hmo_not_clear.b2_unknown' : logged ? 'hmo_not_clear.b2_logged' : 'hmo_not_clear.b2_none'
    const duty = slots.duty_flagged ?? null
    let b3: string
    if (duty === 'discipline') {
      b3 = fill('hmo_not_clear.b3_discipline', {
        ontime_unit: fmtRate(slots.ontime_unit),
        ontime_city: fmtRate(slots.ontime_city),
      })
    } else if (duty && DUTIES.includes(duty)) {
      b3 = fill('hmo_not_clear.b3_other', { duty_flagged: duty })
    } else {
      b3 = fill('hmo_not_clear.b3_clear')
    }
    const others = availableDuties.filter(d => d !== duty)
    return {
      headline: fill('hmo_not_clear.headline', {
        flagged_specialist_name: slots.flagged_specialist_name ?? DASH,
        flagged_hub: slots.flagged_hub ?? DASH,
      }),
      bullets: [
        fill('hmo_not_clear.b1', {
          flagged_pricks_this_week: fmtInt(slots.flagged_pricks_this_week),
          flagged_pricks_prior_week: fmtInt(slots.flagged_pricks_prior_week),
          flagged_segment: slots.flagged_segment ?? DASH,
          period_noun: noun,
        }),
        fill(b2Key),
        b3,
        fill('hmo_not_clear.b4', { other_duties: joinDuties([...others]) }),
      ],
    }
  }

  if (slots.variant === 'city') {
    const bullets: string[] = []
    for (const flag of slots.named_flags ?? []) {
      const hub = flag.hub ?? DASH
      const hmo = flag.hmo ?? DASH
      if (flag.duty === 'discipline') {
        bullets.push(
          fill('city.flag_discipline', { hub, hmo, ontime_unit: fmtRate(flag.ontime_unit), ontime_city: fmtRate(flag.ontime_city) }),
        )
      } else if (flag.duty === 'learning') {
        bullets.push(fill('city.flag_learning', { hub, hmo }))
      } else {
        bullets.push(fill('city.flag_performance', { hub, hmo, weeks_below: ordinal(flag.weeks_below), period_noun: noun }))
      }
    }
    const occBelow = slots.occ_below_duties
    if (occBelow && occBelow.length > 0) {
      bullets.push(
        fill('city.occ_below', {
          occ_hub_count: fmtInt(slots.occ_hub_count),
          occ_below_duties: joinDuties([...occBelow]).toLowerCase(),
        }),
      )
    } else {
      bullets.push(fill('city.occ_clear', { occ_hub_count: fmtInt(slots.occ_hub_count) }))
    }
    bullets.push(fill('city.no_hmo', { no_hmo_athome_count: fmtInt(slots.no_hmo_athome_count) }))
    return {
      headline: fill('city.headline', {
        city_name: slots.city_name ?? DASH,
        teams_needing_action: fmtInt(slots.teams_needing_action),
        hmo_team_count: fmtInt(slots.hmo_team_count),
        period_noun: noun,
      }),
      bullets,
    }
  }

  // national
  return {
    headline: fill('national.headline', {
      cities_flagged: fmtInt(slots.cities_flagged),
      cities_total: fmtInt(slots.cities_total),
    }),
    bullets: [
      fill('national.b1', { consecutive_weeks: fmtInt(slots.consecutive_weeks), period_noun: noun }),
      fill('national.b2', {
        city_share_city: slots.city_share_city ?? DASH,
        city_share_of_flagged: fmtInt(slots.city_share_of_flagged),
        flagged_team_total: fmtInt(slots.flagged_team_total),
      }),
    ],
  }
}

export function composeScorecardLines(slots: SentenceSlots): SentenceLines {
  const lines = composeAvailableScorecardLines(slots)
  if (slots.variant !== 'unresolved' && slots.learning_state !== 'live') {
    lines.bullets.push('Learning is unavailable; training compliance has not been assessed.')
  }
  return lines
}

export function composeScorecardSentence(slots: SentenceSlots): string {
  const lines = composeScorecardLines(slots)
  return [lines.headline, ...lines.bullets].join(' ').trim()
}

// ---------------------------------------------------------------------------
// Drill + definition links (INV-1: the filter set travels verbatim to V2-RAW)
// ---------------------------------------------------------------------------

export function encodeFiltersVerbatim(filters: Record<string, string | number | null | undefined>): string {
  const params = new URLSearchParams()
  Object.entries(filters).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') params.set(key, String(value))
  })
  return params.toString()
}

export interface DrillContext {
  scope: string
  scope_value?: string | null
  period_type: string
  period_start: string
  period_end?: string | null
  unit_id?: string | null
}

/** `→ n` / `→ d` on every count and rate — numerator and denominator separately (R3/R20). */
export function drillHref(metricId: string, side: 'numerator' | 'denominator', ctx: DrillContext): string {
  return `#rows/${encodeFiltersVerbatim({ metric_id: metricId, side, ...ctx })}`
}

/** Definition affordance on every metric label (V2-DEFS). */
export function definitionHref(metricId: string): string {
  return `#definitions/${metricId}`
}
