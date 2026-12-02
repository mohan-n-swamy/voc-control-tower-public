// InfoCard render contract (C17). This repo's vitest runs in the node
// environment with no DOM, so the assertions are made against the static
// markup produced by react-dom/server. That is enough for the questions this
// component has to answer: field order, the '@' on the Slack handle, the plate
// buttons and their type labels, the empty state, the gating of `Add vehicle`,
// and the survival of the audited emergency-contact flow (D2).
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { PersonComposite } from '../../api/phonebook'
import { InfoCard } from './InfoCard'
import { ToastHost } from './Toast'

const BASE: PersonComposite = {
  person_id: 4211,
  darwinbox_employee_id: 'OH4211',
  full_name: 'Rahul Sharma',
  handle: 'rahul.sharma',
  designation: 'Phlebotomist',
  department: 'Operations',
  sub_function: 'At Home Collection',
  office_city: 'Bengaluru',
  office_building: 'Metro Central Lab',
  company_email: 'staff19@ops.example.org',
  personal_email: 'alex.rivera@example.com',
  mobile: '9845012345',
  date_of_joining: '2022-03-04',
  birthday_day_month: '04 March',
  work_anniversary_day_month: '04 March',
  years_at_org: 4,
  status: 'active',
  interests: ['Cricket'],
  emergency_set: true,
  photo_url: null,
  can_edit: false,
  work_history: [],
  education: [],
  slack_handle: 'rahul.sharma',
  vehicles: [
    { id: 1, plate: 'KA01AB1234', kind: 'CAR' },
    { id: 2, plate: 'KA05CD6789', kind: 'TWO WHEELER, FAMILY' },
  ],
  badges: [],
}

function render(
  person: Partial<PersonComposite>,
  extra: { onAddVehicle?: () => void } = {},
): string {
  return renderToStaticMarkup(
    <ToastHost>
      <InfoCard
        person={{ ...BASE, ...person }}
        emergency={null}
        revealPending={false}
        revealError={null}
        onReveal={() => {}}
        {...extra}
      />
    </ToastHost>,
  )
}

describe('InfoCard', () => {
  it('renders the Slack handle with a leading @', () => {
    const html = render({ slack_handle: 'rahul.sharma' })
    expect(html).toContain('Slack handle')
    expect(html).toContain('aria-label="Copy @rahul.sharma"')
    expect(html).toContain('@rahul.sharma')
  })

  it('renders Not added when slack_handle is null', () => {
    const html = render({ slack_handle: null })
    const slackAt = html.indexOf('Slack handle')
    expect(slackAt).toBeGreaterThan(-1)
    // The Slack field falls back to plain text, never a CopyValue over ''.
    expect(html.slice(slackAt, slackAt + 200)).toContain('Not added')
    expect(html).not.toContain('aria-label="Copy @"')
  })

  it('renders each vehicle as a copy button with its type label', () => {
    const html = render({})
    expect(html).toContain('aria-label="Copy vehicle number KA01AB1234"')
    expect(html).toContain('aria-label="Copy vehicle number KA05CD6789"')
    expect(html).toContain('<span class="ic">CAR</span>')
    expect(html).toContain('<span class="ic">TWO WHEELER, FAMILY</span>')
    expect(html).toContain('Used to trace the owner of a vehicle parked on site')
    // plate_normalised is a server-side search key and never reaches the UI.
    expect(html).not.toContain('plate_normalised')
  })

  it('renders None added yet with no vehicles', () => {
    const html = render({ vehicles: [] })
    expect(html).toContain('None added yet')
    expect(html).not.toContain('aria-label="Copy vehicle number')
  })

  it('renders Add vehicle only when onAddVehicle is given', () => {
    expect(render({})).not.toContain('Add vehicle')
    expect(render({ vehicles: [] })).not.toContain('Add vehicle')
    expect(render({}, { onAddVehicle: () => {} })).toContain('Add vehicle')
    expect(render({ vehicles: [] }, { onAddVehicle: () => {} })).toContain('Add vehicle')
  })

  it('keeps the emergency contact masked with a Reveal button', () => {
    const html = render({ emergency_set: true })
    expect(html).toContain('Emergency contact')
    expect(html).toContain('class="v masked"')
    expect(html).toContain('Reveal')
    expect(html).toContain('Viewing an emergency contact is recorded')
  })

  it('orders the self-filled fields per the pack', () => {
    const html = render({})
    const at = (label: string): number => html.indexOf(`>${label}<`)
    const personal = at('Personal email')
    const mobile = at('Mobile')
    const slack = at('Slack handle')
    const emergency = at('Emergency contact')
    const vehicles = at('Vehicles')
    expect(personal).toBeGreaterThan(-1)
    expect(mobile).toBeGreaterThan(personal)
    expect(slack).toBeGreaterThan(mobile)
    expect(emergency).toBeGreaterThan(slack)
    expect(vehicles).toBeGreaterThan(emergency)
  })

  it('copies the locked official email and the self-filled contact values', () => {
    const html = render({})
    expect(html).toContain('aria-label="Copy staff19@ops.example.org"')
    expect(html).toContain('aria-label="Copy alex.rivera@example.com"')
    expect(html).toContain('aria-label="Copy 9845012345"')
  })

  it('never wraps a null value in a copy button', () => {
    const html = render({ company_email: null, personal_email: null, mobile: null })
    expect(html).not.toContain('aria-label="Copy "')
    expect(html).toContain('Not available')
    expect(html).toContain('Not added')
  })
})
