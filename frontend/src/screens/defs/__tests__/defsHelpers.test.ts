import { describe, expect, it } from 'vitest'

import { composeDefsSentence, groupByFamily, stateChip } from '../defsHelpers'
import type { DefinitionEntry } from '../../../api/definitions'

describe('composeDefsSentence (R43, hld §6)', () => {
  it('full sentence with the exception clause and a restatement', () => {
    expect(composeDefsSentence({
      'metric-count': 112, 'diff-week': 'W31', 'diff-metric': 'VPP/1000', 'diff-dimension': 'Hyderabad',
      'app-value': 5.2, 'sheet-value': 5.4, 'open-issue-ref': '#14',
      'test-excluded-specialist': 430, 'test-excluded-hubs': 21,
      'restatement-date': '8 Sep', 'restatement-rule': 'test-entity exclusion landed',
    })).toBe(
      '112 metrics defined. App and sheet agree for every ISO week since 1 Jan 2026 except W31 (VPP/1000, Hyderabad: app 5.2, sheet 5.4 — open issue #14). '
      + 'Test entities excluded from every number: 430 FieldSpecialist, 21 hubs. One restatement on record: 8 Sep, test-entity exclusion landed, before and after per tab below.',
    )
  })
  it('null diff_week omits the exception clause entirely — never "except —"', () => {
    const s = composeDefsSentence({ 'metric-count': 3, 'diff-week': null, 'test-excluded-specialist': 7, 'test-excluded-hubs': 2 })
    expect(s).toBe('3 metrics defined. App and sheet agree for every ISO week since 1 Jan 2026. Test entities excluded from every number: 7 FieldSpecialist, 2 hubs. No restatements on record.')
    expect(s).not.toContain('except')
  })
  it('null slots render em dashes, never 0', () => {
    const s = composeDefsSentence({})
    expect(s.startsWith('— metrics defined.')).toBe(true)
    expect(s).toContain('— FieldSpecialist, — hubs')
    expect(s).not.toContain(' 0 ')
  })
})

describe('groupByFamily', () => {
  const e = (metric_id: string, family: string): DefinitionEntry => ({
    metric_id, display_name: metric_id, family, display_order: 1, rule: '', numerator: '', denominator: '', exclusions: '',
    sql_literal: '', source_tables: [], grains: [], dimensions: [], divergences: [], unit: '', precision: 0, state_code: 2820, issue_count_open: 0,
  })
  it('keeps API order and does not re-sort (R19 is the server contract)', () => {
    const g = groupByFamily([e('vpp-per-1000', 'A'), e('mpp-per-1000', 'A'), e('trainer-incentive-vpp-per-1000', 'E')])
    expect(g.map(x => x.key)).toEqual(['A', 'E'])
    expect(g[0].entries.map(x => x.metric_id)).toEqual(['vpp-per-1000', 'mpp-per-1000'])
  })
  it('empty registry → empty list, no invented rows', () => {
    expect(groupByFamily([])).toEqual([])
  })
})

describe('stateChip (lld §7)', () => {
  it('Active renders no chip; Provisional renders the locked copy', () => {
    expect(stateChip(2820)).toBeNull()
    expect(stateChip(2810)).toBe('drafted, not reconciled')
  })
})
