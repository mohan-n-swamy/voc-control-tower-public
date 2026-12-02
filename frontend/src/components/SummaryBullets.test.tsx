import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { SummaryBullets } from './SummaryBullets'
import { summaryPoints } from '../lib/summary'

describe('screen summaries', () => {
  it('keeps decimal figures intact when turning prose into accessible bullets', () => {
    const points = summaryPoints('VPP fell from 4.8 to 0.6 per 1000. 2 of 34 recurred. Missing rates remain —.')
    expect(points).toEqual([
      'VPP fell from 4.8 to 0.6 per 1000.',
      '2 of 34 recurred.',
      'Missing rates remain —.',
    ])
    const html = renderToStaticMarkup(<SummaryBullets items={points} />)
    expect(html.match(/<li>/g)).toHaveLength(3)
    expect(html).toContain('aria-label="Summary"')
    expect(html).not.toContain('<strong>')
  })
})
