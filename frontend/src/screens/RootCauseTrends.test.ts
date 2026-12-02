import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { parseSlug, slugFor } from '../lib/hash'

const REPO = resolve(__dirname, '../../..')
const HTML = resolve(REPO, 'frontend/public/root-cause-trends.html')
const SCREEN = resolve(REPO, 'frontend/src/screens/RootCauseTrends.tsx')
const RAIL = resolve(REPO, 'frontend/src/components/AppShell.tsx')

describe('Root cause trends in DPMO', () => {
  it('hash #root-cause-trends resolves and emits the canonical slug', () => {
    expect(parseSlug('root-cause-trends').screen).toBe('root-cause-trends')
    expect(slugFor('root-cause-trends')).toBe('root-cause-trends')
  })

  it('Quality nav lists the page by that name', () => {
    const rail = readFileSync(RAIL, 'utf8')
    expect(rail).toContain("id: 'root-cause-trends'")
    expect(rail).toContain("label: 'Root cause trends in DPMO'")
    expect(rail).toMatch(/items:\s*\[[^\]]*root-cause-trends/)
  })

  it('screen iframes the hosted heatmap pack', () => {
    const src = readFileSync(SCREEN, 'utf8')
    expect(src).toContain('root-cause-trends.html')
    expect(src).toContain('title="Root cause trends in DPMO"')
  })

  it('pack is Issue Identified grain, tickets and DPMO on the same grid', () => {
    const html = readFileSync(HTML, 'utf8')
    expect(html).toContain('data-view="tickets"')
    expect(html).toContain('data-view="dpmo"')
    expect(html).toContain('"dpmoFactor": 86')
    expect(html).toContain('Seasonal demand spike')
    expect(html).toContain('"aug": 20')
    expect(html).toContain('Customer not picking up after 3 calls')
    expect(html).toContain('"aug": 30')
    expect(html).toContain('function toVal(tickets, i)')
    expect(html).toContain('viewMode !== \'dpmo\'')
  })

  it('shows company overall tickets (760) on the same grid as DPMO', () => {
    const html = readFileSync(HTML, 'utf8')
    expect(html).toContain('D.overall = { months: [120, 110, 105, 115, 130, 140, 40], total: 760 }')
    expect(html).toContain('Company overall tickets')
    expect(html).toContain('tr class="overall-row"')
    expect(html).toContain('function renderOverall')
  })

  it('loads live WBR JSON so new months appear without a rebuild', () => {
    const html = readFileSync(HTML, 'utf8')
    expect(html).toContain('/voc-complaints/v1/metrics/root-cause-trends')
    expect(html).toContain('applyPayload')
  })
})
