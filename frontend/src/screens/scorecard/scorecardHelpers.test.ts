/**
 * C3 character pins for composeScorecardSentence (design/prompts/V2-SCORECARD.txt:53-58).
 * The prompt's example numbers (3.1, 640, 5,900, 91, 96, 71 …) live ONLY here —
 * never in scorecardHelpers.ts or the Python twin (C9 §2.1).
 */
import { describe, expect, it } from 'vitest'
import type { SentenceSlots } from '../../api/scorecard'
import { composeScorecardLines, composeScorecardSentence, FLOOR_CLAUSE, NO_SCOPE_MESSAGE, TEMPLATES } from './scorecardHelpers'

const BASE: SentenceSlots = { variant: 'hmo_all_clear', period_type: 'week', is_provisional: true, as_of: null }

describe('composeScorecardSentence', () => {
  it('unresolved equals the locked C2 sentence byte-for-byte', () => {
    expect(composeScorecardSentence({ ...BASE, variant: 'unresolved' })).toBe(
      'No hubs are assigned to you in the hub register. Ask the logistics lead to set the HMO on your hubs; until then this page has no scope to show.',
    )
    expect(NO_SCOPE_MESSAGE).toBe(
      'No hubs are assigned to you in the hub register. Ask the logistics lead to set the HMO on your hubs; until then this page has no scope to show.',
    )
  })

  it('all-null slots render em dashes in every figure slot, never 0', () => {
    const text = composeScorecardSentence(BASE)
    expect(text).toContain('No action flagged by available scorecard measures this week.')
    expect(text).toMatch(/—/)
    expect(text).not.toMatch(/\b0\b/)
    expect(text).not.toContain('{')
  })

  it('full-slots hmo_all_clear pins character-for-character', () => {
    const slots: SentenceSlots = {
      ...BASE,
      hub_count: 6,
      specialist_count: 41,
      hematoma_count: 0,
      painful_prick_count: 3,
      painful_prick_people: 3,
      painful_prick_repeated: 0,
      violation_count: 0,
      overdue_course_count: 0,
      own_below_floor: false,
      own_vpp: 3.1,
      own_orders: 640,
      own_response_pct: 8.1,
      team_vpp: 4.0,
      team_orders: 5900,
      team_response_pct: 7.7,
      city_name: 'Bengaluru',
      data_to: '2026-08-24',
      is_provisional: true,
    }
    expect(composeScorecardSentence(slots)).toBe(
      'No action flagged by available scorecard measures this week. ' +
        'Your 6 hubs and 41 FieldSpecialist: 0 hematomas, 3 painful pricks across 3 people, none repeated. ' +
        '0 violations. Your team is at or better than the Bengaluru average on available measures. ' +
        'Your own VPP 3.1 on 640 completed orders (response 8.1%); team 4.0 on 5,900 (response 7.7%). ' +
        'Data to Mon 24 Aug; last week is provisional. Learning is unavailable; training compliance has not been assessed.',
    )
  })

  it('own n below the floor substitutes the locked floor clause, never a number', () => {
    const text = composeScorecardSentence({ ...BASE, own_below_floor: true, own_orders: 42 })
    expect(text).toContain(FLOOR_CLAUSE)
    expect(text).toContain('your own rate is not shown below the floor')
    expect(text).not.toContain('Your own VPP —')
  })

  it('is_provisional=false drops the provisional clause', () => {
    const text = composeScorecardSentence({ ...BASE, is_provisional: false, data_to: '2026-08-24' })
    expect(text).not.toContain('provisional')
  })

  it('hmo_not_clear draws the flagged FieldSpecialist with intervention + gap clauses', () => {
    const text = composeScorecardSentence({
      ...BASE,
      variant: 'hmo_not_clear',
      flagged_specialist_name: 'Ramesh K',
      flagged_hub: 'Westside',
      flagged_pricks_this_week: 3,
      flagged_pricks_prior_week: 2,
      flagged_segment: 'adults',
      intervention_logged: false,
      duty_flagged: 'discipline',
      ontime_unit: 91,
      ontime_city: 96,
    })
    expect(text).toBe(
      'One thing to act on: Ramesh K (Westside hub). ' +
        '3 painful pricks last week and 2 the week before, all on adults. ' +
        'No intervention logged. ' +
        'Your team is below the city average on discipline: on-time arrival 91.0% against 96.0%. ' +
        'At or better than the city average: Performance. Learning is unavailable; training compliance has not been assessed.',
    )
  })

  it('city variant: ServiceHub clause + no-HMO clause always close the bullets', () => {
    const lines = composeScorecardLines({
      ...BASE,
      variant: 'city',
      city_name: 'Bengaluru',
      teams_needing_action: 2,
      hmo_team_count: 9,
      named_flags: [
        { hub: 'Westside', hmo: 'Ramesh K', duty: 'performance', weeks_below: 3, ontime_unit: null, ontime_city: null },
        { hub: 'Northgate', hmo: 'Priya S', duty: 'discipline', weeks_below: null, ontime_unit: 88, ontime_city: 96 },
      ],
      occ_hub_count: null, // NOT locked (71) → em dash
      no_hmo_athome_count: 13,
    })
    expect(lines.headline).toBe('Bengaluru: 2 of 9 HMO teams need action this week.')
    expect(lines.bullets[0]).toBe('Westside (HMO Ramesh K) is below the city average on performance for the 3rd week running.')
    expect(lines.bullets[1]).toBe('Northgate (HMO Priya S) is below on discipline: on-time arrival 88.0% against 96.0%.')
    expect(lines.bullets[2]).toBe('The ServiceHub group (— hubs, no HMO by design) is at the city average on available measures.')
    expect(lines.bullets[3]).toBe('13 At-Home hubs have no HMO on record: ask the logistics lead.')
  })

  it('national variant pins', () => {
    const text = composeScorecardSentence({
      ...BASE,
      variant: 'national',
      cities_total: 6,
      cities_flagged: 3,
      consecutive_weeks: 3,
      flagged_team_total: 5,
      city_share_city: 'Bengaluru',
      city_share_of_flagged: 2,
    })
    expect(text).toBe(
      '3 of 6 cities have an HMO team persistently below their own city average. ' +
        'Below on performance for 3 consecutive weeks. ' +
        'Bengaluru carries 2 of the 5 flagged teams. Learning is unavailable; training compliance has not been assessed.',
    )
  })

  it('templates carry no literal example figures (they live only in tests)', () => {
    const joined = Object.values(TEMPLATES).join(' ')
    for (const forbidden of ['3.1', '640', '5,900', '91%', '96%', ' 71 ', ' 13 ', '9 of 112']) {
      expect(joined).not.toContain(forbidden)
    }
  })
})

for (const learning_state of [undefined, 'blocked_pending_probe', 'partial'] as const) {
  it(`never calls unavailable Learning clear (${learning_state})`, () => {
    const text = composeScorecardSentence({ ...BASE, learning_state, overdue_course_count: 0 })
    expect(text).toContain('Learning is unavailable')
    expect(text).not.toContain('courses overdue')
    expect(text).not.toContain('all three duties')
  })
}
