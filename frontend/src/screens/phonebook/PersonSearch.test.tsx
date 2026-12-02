// PersonSearch row-contract tests (finding 12).
//
// This repo's vitest runs in the NODE environment (no jsdom, see
// vite.config.ts), so a full <PersonSearch /> render never gets past the
// debounce effect to the results list. The row is therefore tested through its
// own exported piece, SearchRowBody, which is exactly what the results map
// renders.
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { SearchRow } from '../../api/phonebook'
import { SearchRowBody } from './PersonSearch'

const SOURCE = readFileSync(fileURLToPath(new URL('./PersonSearch.tsx', import.meta.url)), 'utf8')

function row(over: Partial<SearchRow> = {}): SearchRow {
  return {
    person_id: 7,
    full_name: 'Priya Nair',
    handle: 'priya.nair@',
    designation: 'Phlebotomist',
    department: 'Operations',
    office_city: 'Bengaluru',
    photo_url: null,
    mobile: '9876543210',
    slack_handle: 'priya',
    matched_plate: null,
    ...over,
  }
}

function html(over: Partial<SearchRow> = {}): string {
  return renderToStaticMarkup(<SearchRowBody row={row(over)} />)
}

describe('search row shows the identifiers specs/213 ships', () => {
  it('renders mobile on the row, so a search answers "what is her number"', () => {
    expect(html()).toContain('9876543210')
  })

  it('renders the Slack handle with exactly one @', () => {
    const out = html()
    expect(out).toContain('@priya')
    expect(out).not.toContain('@@priya')
  })

  it('renders the email handle bare, because the server already appends @', () => {
    // Server builds handle as split_part(company_email,'@',1)||'@'. Adding a
    // second @ here is the finding-9 bug on the other surface.
    expect(html()).toContain('<em>priya.nair@</em>')
    expect(html()).not.toContain('priya.nair@@')
  })

  it('puts mobile, Slack and plate on a second .srsub line, not the first', () => {
    const out = html({ matched_plate: 'KA01AB1234' })
    expect(out.match(/class="srsub"/g) ?? []).toHaveLength(2)
    const first = out.slice(out.indexOf('class="srsub"'))
    expect(first.slice(0, first.indexOf('</span>'))).toContain('Phlebotomist')
    expect(first.slice(0, first.indexOf('</span>'))).not.toContain('9876543210')
  })
})

describe('matched_plate is disclosed only on a plate match', () => {
  it('renders the matching vehicle number when the row was reached by plate', () => {
    expect(html({ matched_plate: 'KA01AB1234' })).toContain('KA01AB1234')
  })

  it('renders no vehicle number when matched_plate is null (name match)', () => {
    expect(html({ matched_plate: null })).not.toContain('KA01AB')
  })
})

describe('the second line degrades instead of showing separator litter', () => {
  it('omits the whole line when mobile, Slack and plate are all null', () => {
    const out = html({ mobile: null, slack_handle: null, matched_plate: null })
    expect(out.match(/class="srsub"/g) ?? []).toHaveLength(1)
  })

  it('shows no dangling separator when only mobile is present', () => {
    const out = html({ slack_handle: null, matched_plate: null })
    expect(out).toContain('>9876543210</span>')
  })
})

describe('result click reaches the profile', () => {
  it('holds input focus on mousedown so blur cannot unmount the list first', () => {
    expect(SOURCE).toContain('onMouseDown')
    expect(SOURCE).toContain('event.preventDefault()')
    expect(SOURCE).toContain('href={profileHref(row)}')
  })
})
