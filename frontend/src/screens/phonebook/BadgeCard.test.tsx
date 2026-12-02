// C16 tests. This repo's vitest runs in the node environment (no jsdom, no
// @testing-library), so markup is asserted through react-dom/server exactly
// as C13 does. BadgeCard renders CopyValue, which reads the toast context;
// the default context value is a no-op push, so a host is not required for a
// static render. Wrapping in ToastHost anyway keeps the test on the same
// tree shape PhoneBookApp mounts (C20).
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { BadgeCard } from './BadgeCard'
import { PersonalCard } from './PersonalCard'
import { ToastHost } from './Toast'
import type { PersonComposite } from '../../api/phonebook'

function person(over: Partial<PersonComposite> = {}): PersonComposite {
  return {
    person_id: 1,
    darwinbox_employee_id: 'OH1042',
    full_name: 'Rahul Nair',
    handle: 'rahul',
    designation: 'Regional Operations Lead',
    department: 'Operations',
    sub_function: null,
    office_city: 'Bangalore',
    office_building: null,
    company_email: 'staff21@ops.example.org',
    personal_email: null,
    mobile: '9876543210',
    date_of_joining: '2021-08-02',
    birthday_day_month: '04 March',
    work_anniversary_day_month: '02 August',
    years_at_org: 2,
    status: 'active',
    interests: [],
    emergency_set: false,
    photo_url: null,
    can_edit: false,
    work_history: [],
    education: [],
    slack_handle: null,
    vehicles: [],
    badges: [],
    ...over,
  }
}

function badge(over: Partial<PersonComposite> = {}, onEditPhoto?: () => void): string {
  return renderToStaticMarkup(
    <ToastHost>
      <BadgeCard person={person(over)} onEditPhoto={onEditPhoto} />
    </ToastHost>,
  )
}

describe('BadgeCard tenure tier', () => {
  it.each([
    [2, 'green', '2 YEARS IN'],
    [7, 'gold', '5 YEAR CLUB'],
    [12, 'red', '10 YEAR CLUB'],
  ])('renders the %s-year badge as %s with chip %s', (years, tier, chip) => {
    const html = badge({ years_at_org: years })
    expect(html).toContain(`class="badge ${tier}"`)
    expect(html).toContain(`class="club"`)
    expect(html).toContain(chip)
  })

  it('renders 10 years as gold', () => {
    // R16, the boundary. The pack's rule is `years <= 10 -> gold`.
    const html = badge({ years_at_org: 10 })
    expect(html).toContain('class="badge gold"')
    expect(html).toContain('5 YEAR CLUB')
    expect(html).not.toContain('10 YEAR CLUB')
  })

  it('renders exactly one tier class on the root', () => {
    for (const years of [0, 4, 5, 10, 11, null]) {
      const html = badge({ years_at_org: years })
      const tiers = ['green', 'gold', 'red'].filter((t) => html.includes(`class="badge ${t}"`))
      expect(tiers).toHaveLength(1)
    }
  })

  it('renders a green badge with NO chip when years_at_org is null', () => {
    const html = badge({ years_at_org: null })
    expect(html).toContain('class="badge green"')
    expect(html).not.toContain('class="club"')
    expect(html).not.toContain('CLUB')
    expect(html).not.toContain('YEARS IN')
  })
})

describe('BadgeCard body', () => {
  it('shows the office city as the site chip, not the department', () => {
    const html = badge()
    expect(html).toContain('<span class="site">Bangalore</span>')
    expect(html).not.toContain('class="team"')
  })

  it('renders the decorative perforation hidden from the a11y tree', () => {
    expect(badge()).toContain('<div class="perf" aria-hidden="true">')
  })

  it('falls back to initials when photo_url is null', () => {
    const html = badge({ photo_url: null })
    expect(html).toContain('class="pin"')
    expect(html).toContain('RN')
  })

  it('renders the photo when photo_url is set', () => {
    const html = badge({ photo_url: '/dashboard/v2/photo/1.jpg' })
    expect(html).toContain('/dashboard/v2/photo/1.jpg')
    expect(html).not.toContain('class="pin"')
  })

  it('renders Change photo only when onEditPhoto is given', () => {
    expect(badge()).not.toContain('Change photo')
    expect(badge({}, () => {})).toContain('Change photo')
  })

  it('renders both brand logos so CSS can pick the theme-correct one', () => {
    const html = badge()
    expect(html).toContain('class="logo-c"')
    expect(html).toContain('class="logo-w"')
  })

  it('makes mobile and email copy buttons', () => {
    const html = badge()
    expect(html).toContain('aria-label="Copy mobile 9876543210"')
    expect(html).toContain('aria-label="Copy email staff21@ops.example.org"')
  })

  it('puts Slack on the ID card when a handle is set', () => {
    const html = badge({ slack_handle: 'rahul' })
    expect(html).toContain('aria-label="Copy Slack @rahul"')
  })

  it('renders Not available as plain text, never as a copy button', () => {
    const html = badge({ mobile: null, company_email: null })
    expect(html).toContain('<b>Not available</b>')
    expect(html).not.toContain('class="copy"')
    expect(html).not.toContain('aria-label="Copy "')
  })

  it('renders the certification footer', () => {
    expect(badge()).toContain('ISO 15189 CERTIFIED | QUALITY DIAGNOSTICS')
  })
})

describe('PersonalCard tenure key', () => {
  it('renders three tenure-key swatches with text labels', () => {
    const html = renderToStaticMarkup(<PersonalCard person={person()} />)
    expect(html).toContain('class="tenurekey"')
    expect(html).toContain('Under 5 years')
    expect(html).toContain('5 to 10 years')
    expect(html).toContain('Over 10 years')
    for (const swatch of ['t-green', 't-gold', 't-red']) {
      expect(html).toContain(`<i class="${swatch}" aria-hidden="true">`)
    }
  })

  it('takes the swatch colours from CSS classes, never inline hex', () => {
    const html = renderToStaticMarkup(<PersonalCard person={person()} />)
    expect(html).not.toMatch(/style="[^"]*#[0-9A-Fa-f]{3,6}/)
  })

  it('keeps the self-filled note above the tenure key', () => {
    const html = renderToStaticMarkup(<PersonalCard person={person()} />)
    expect(html.indexOf('selfnote')).toBeLessThan(html.indexOf('tenurekey'))
    expect(html).toContain('Only they can change this section.')
  })
})
