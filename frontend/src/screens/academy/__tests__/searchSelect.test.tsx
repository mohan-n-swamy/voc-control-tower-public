// SearchSelect — behaviour contract from
// specs/218-TrainingAcademy-filters-exports/design/TrainingAcademy Searchable Select.html §5.
// No DOM test runner in this package (no jsdom / testing-library), so the
// search contract is tested as a pure function and the closed chip through
// static markup. Keyboard + open-panel behaviour is covered by the browser
// verification recorded in the spec README.
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { SearchSelect, filterSearchOptions } from '../SearchSelect'

const COURSES = [
  { value: 't1', label: 'Phlebotomy safety norms' },
  { value: 't2', label: 'Difficult vein protocol' },
  { value: 't3', label: 'Urine can 24h collection' },
]

describe('filterSearchOptions', () => {
  it('empty query returns the All row then every option in source order', () => {
    const out = filterSearchOptions(COURSES, '', 'All courses')
    expect(out.map((o) => o.value)).toEqual(['', 't1', 't2', 't3'])
    expect(out[0].label).toBe('All courses')
  })

  it('allRowLabel null omits the All row (course and team pickers)', () => {
    expect(filterSearchOptions(COURSES, '', null).map((o) => o.value)).toEqual(['t1', 't2', 't3'])
  })

  it('a query is a case-insensitive substring match on the label, source order kept, All row dropped', () => {
    expect(filterSearchOptions(COURSES, 'VEIN', 'All courses').map((o) => o.value)).toEqual(['t2'])
    expect(filterSearchOptions(COURSES, 'o', 'All courses').map((o) => o.value)).toEqual(['t1', 't2', 't3'])
  })

  it('no match returns an empty list (the component renders the quoted-query empty state)', () => {
    expect(filterSearchOptions(COURSES, 'xyz', 'All courses')).toEqual([])
  })
})

describe('SearchSelect closed chip', () => {
  it('shows the All label when unfiltered and the selected label otherwise, never a query', () => {
    const closed = renderToStaticMarkup(
      <SearchSelect label="Course" allLabel="All courses" value="" onChange={() => {}} options={COURSES} />,
    )
    expect(closed).toContain('All courses')
    expect(closed).toContain('role="combobox"')
    expect(closed).toContain('aria-expanded="false"')
    expect(closed).not.toContain('Type to search')

    const picked = renderToStaticMarkup(
      <SearchSelect label="Course" allLabel="All courses" value="t2" onChange={() => {}} options={COURSES} />,
    )
    expect(picked).toContain('Difficult vein protocol')
    expect(picked).toContain('class="ss sel"')
    expect(picked).toContain('title="Difficult vein protocol"')
  })

  it('keeps the shipped chip footprint: the chip carries the .chip class', () => {
    const html = renderToStaticMarkup(
      <SearchSelect label="City" allLabel="All cities" value="" onChange={() => {}} options={['Bangalore']} />,
    )
    expect(html).toContain('class="chip car ssb"')
  })
})
