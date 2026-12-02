import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { PeopleStep } from './PeopleStep'
import { TodaySessions } from './TodaySessions'

const api = vi.hoisted(() => ({ error: null as string | null, loading: false }))
vi.mock('../../api/log', () => ({
  usePlacePeople: () => ({ data: { people: [] }, ...api }),
  useTodaySessions: () => ({ loading: false, error: null, reload: vi.fn(), data: {
    sessions: [{ session_id: 1, occurred_at: '2026-09-08T20:00:00Z', course_name: 'Safety',
      state_alias: 'Logged', counts: { attended: 0, passed: 0, failed: 0 }, attendees: [] }],
  } }),
  downloadSessionsCsv: vi.fn(),
}))

describe('training log recovery', () => {
  const props = { placeId: 1, courseName: 'Safety', courseKind: 'certifying' as const,
    maxScore: 20, entryMode: 'field' as const, value: [], onChange: vi.fn(),
    onPickAnotherPlace: vi.fn(), onSearchFleet: vi.fn() }

  it('offers recovery for an empty hub without offering it for wave membership', () => {
    api.error = null
    const hub = renderToStaticMarkup(<PeopleStep {...props} rosterSource="hub_specialists" />)
    expect(hub).toContain('>Pick another place</button>')
    expect(hub).toContain('>Search a name across the fleet</button>')
    const wave = renderToStaticMarkup(<PeopleStep {...props} rosterSource="manual" />)
    expect(wave).not.toContain('<button')
    api.error = 'Roster unavailable'
    expect(renderToStaticMarkup(<PeopleStep {...props} rosterSource="hub_specialists" />)).toContain('Roster unavailable')
    expect(renderToStaticMarkup(<PeopleStep {...props} rosterSource="hub_specialists" />)).not.toContain('No FieldSpecialist')
    api.error = null
  })

  it('does not send training attendance to an unrelated raw-draw drill', () => {
    const html = renderToStaticMarkup(<TodaySessions placeId={1} placeLabel="Hub" day="2026-09-08" courseKind="certifying" maxScore={20} online />)
    expect(html).toMatch(/09 Sept? 2026 Wed 01:30 \(IST\)/)
    expect(html).toContain('0 attendee rows below')
    expect(html).not.toContain('href="#rows')
  })
})
