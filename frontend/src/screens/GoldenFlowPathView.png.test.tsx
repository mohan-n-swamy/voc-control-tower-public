import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { PathToTarget, type PathPeriod } from './GoldenFlowPathView'
import { SEP_2026_COMBINED } from './goldenFlowTarget.fixture'

// Render each PanelPng as its props, so the test reads the caption and filename every panel passes.
vi.mock('../components/PanelPng', async () => {
  const actual = await vi.importActual<typeof import('../components/PanelPng')>('../components/PanelPng')
  return {
    ...actual,
    PanelPng: ({ name, caption, filename }: { name: string; caption: string; filename: string }) => (
      <i data-name={name} data-caption={caption} data-file={filename} />
    ),
  }
})

const counts = (m: Record<string, number>) => {
  const out: Record<string, number> = { ...m }
  for (const g of ['g1', 'g2', 'g3', 'g4', 'g5', 'g6', 'g7', 'g8']) {
    out[`${g}_count`] = Object.entries(m).filter(([k]) => k.startsWith('combo_') && k.slice(6).split('+').includes(g)).reduce((s, [, v]) => s + v, 0)
    out[`pct_orders_${g}`] = Math.round((out[`${g}_count`] / m.denominator) * 10000) / 100
    out[`dpmo_${g}`] = Math.round((out[`${g}_count`] * 1e6) / (m.denominator * 86))
  }
  return out
}
const PERIODS: PathPeriod[] = [
  { period_start: '2026-08-01', provisional: false, rules: 'current', metrics: counts(SEP_2026_COMBINED) },
  { period_start: '2026-09-01', provisional: true, rules: 'current', metrics: counts(SEP_2026_COMBINED) },
]
const html = renderToStaticMarkup(<PathToTarget periods={PERIODS} scope={['At-Home', 'In-Clinic', 'ServiceHub']} initialMonth="2026-09-01" />)
const props = [...html.matchAll(/<i data-name="([^"]+)" data-caption="([^"]+)" data-file="([^"]+)"/g)].map(m => ({ name: m[1], caption: m[2], file: m[3] }))

describe('PNG per panel (T-26)', () => {
  it('each caption names the view, the picked month and the scope', () => {
    expect(props.length).toBe(8)
    for (const p of props) {
      expect(p.caption, p.name).toContain('Golden Flow · Path to 91%')
      expect(p.caption, p.name).toContain('Sep 2026')
      expect(p.caption, p.name).toContain('At-Home, In-Clinic and ServiceHub, Camps excluded')
    }
    // Month panels flag the provisional month; trend panels name the window and the month picked.
    expect(props.find(p => p.name === 'the target plan flow')?.caption).toContain('Sep 2026 (provisional)')
    expect(props.find(p => p.name === 'leaks by month in DPMO')?.caption).toContain('Aug 2026 to Sep 2026 · 2 months · month picked Sep 2026')
  })

  it('each filename is unique and names the panel, month and scope', () => {
    expect(new Set(props.map(p => p.file)).size).toBe(8)
    expect(props.find(p => p.name === 'leaks by month in DPMO')?.file).toBe('golden-flow-path-leaks-dpmo-2026-09-At-Home-In-Clinic-ServiceHub')
  })
})
