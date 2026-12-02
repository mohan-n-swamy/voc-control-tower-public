// WorkHistory tests. vitest runs in the NODE environment here (vite.config.ts
// declares no `test.environment`), so rendering is renderToStaticMarkup.
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { WorkHistoryItem } from '../../api/phonebook'
import { WorkHistory } from './WorkHistory'

function spineRow(overrides: Partial<WorkHistoryItem> = {}): WorkHistoryItem {
  return {
    id: null,
    is_NorthstarOps: true,
    title: 'Phlebotomist',
    org_name: 'Northstar Operations',
    area_of_work: null,
    reported_to: 'Rahul Menon',
    start_month: '2024-04-01',
    end_month: null,
    source: 'spine',
    ...overrides,
  }
}

describe('WorkHistory', () => {
  it('renders a normal spine row as a month range', () => {
    const html = renderToStaticMarkup(<WorkHistory items={[spineRow()]} />)
    expect(html).toContain('Apr 2024 to now')
  })

  it('does not throw when the spine row has a null start_month', () => {
    // Regression guard for the profile-wide crash: schemas.py:140 declares
    // start_month Optional because the spine row copies employee
    // .date_of_joining, which is nullable. The client used to call
    // fmtMonthYear on it unguarded, which threw inside render and replaced the
    // entire Phone Book route with the error-boundary card. The wire type still
    // says `string`, hence the cast: the server is the authority here.
    const nullStart = spineRow({ start_month: null as unknown as string })
    const render = () => renderToStaticMarkup(<WorkHistory items={[nullStart]} />)
    expect(render).not.toThrow()
    const html = render()
    expect(html).toContain('Date not recorded to now')
    expect(html).toContain('Phlebotomist')
  })

  it('still formats end_month when start_month is null', () => {
    const row = spineRow({ start_month: null as unknown as string, end_month: '2025-01-01' })
    expect(renderToStaticMarkup(<WorkHistory items={[row]} />)).toContain(
      'Date not recorded to Jan 2025',
    )
  })

  it('renders the empty state with no rows', () => {
    expect(renderToStaticMarkup(<WorkHistory items={[]} />)).toContain(
      'No work history recorded yet.',
    )
  })
})
