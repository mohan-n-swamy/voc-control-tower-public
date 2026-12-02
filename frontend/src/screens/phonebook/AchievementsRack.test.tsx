import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { BadgeGrant } from '../../api/phonebook'
import { AchievementsRack } from './AchievementsRack'

function grant(over: Partial<BadgeGrant> = {}): BadgeGrant {
  return {
    grant_id: 1,
    type_id: 1,
    slug: 'tiger-transparent',
    name: 'Speak Your Mind',
    family: 'award',
    graphic_url: 'assets/phonebook-badges/speak-your-mind.png',
    hover_text: 'Awarded Speak Your Mind Award for Q1-2026',
    period: 'Q1-2026',
    position: 'Top Winner',
    source: 'tiger_sheet',
    is_tiger: true,
    ...over,
  }
}

describe('AchievementsRack', () => {
  it('renders a real empty state, not twenty hollow slots', () => {
    const html = renderToStaticMarkup(<AchievementsRack badges={[]} />)
    expect(html).toContain('No marks on this profile yet')
    expect(html).not.toContain('class="pin"')
    expect(html).toContain('#phonebook/badges/request')
  })

  it('shows hover text from the grant, not a generic tooltip', () => {
    const html = renderToStaticMarkup(
      <AchievementsRack badges={[grant()]} />,
    )
    expect(html).toContain('Awarded Speak Your Mind Award for Q1-2026')
    expect(html).toContain('Q1-2026')
  })

  it('hides the printed name on a MERIT stamp (the graphic already says it)', () => {
    const html = renderToStaticMarkup(<AchievementsRack badges={[grant()]} />)
    expect(html).not.toContain('<b>Speak Your Mind</b>')
    expect(html).toContain('class="medal"')
    expect(html).not.toContain('class="medal cut"')
  })

  it('prints the name on a non-MERIT stamp', () => {
    const html = renderToStaticMarkup(
      <AchievementsRack
        badges={[grant({ is_tiger: false, name: 'Central Lab Launch', slug: 'central-lab' })]}
      />,
    )
    expect(html).toContain('<b>Central Lab Launch</b>')
  })

  it('caps the first paint at 10 and offers Show all for a 20-grant rack', () => {
    const twenty = Array.from({ length: 20 }, (_, i) => grant({ grant_id: i + 1, period: `Q${(i % 4) + 1}-202${Math.floor(i / 4)}` }))
    const html = renderToStaticMarkup(<AchievementsRack badges={twenty} />)
    expect(html.match(/class="pin"/g)?.length).toBe(10)
    expect(html).toContain('Show all 20 marks')
    expect(html).toContain('20 marks earned')
  })
})
