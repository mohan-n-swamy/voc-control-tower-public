import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const read = (path: string) => readFileSync(resolve(__dirname, path), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')

// A child declaration beats inherited shell tokens even when the shell is dark.
// Checking only the theme attribute misses a white screen inside a dark shell.
describe('FieldSpecialist screen theme inheritance', () => {
  it.each(['waves/waves.css', 'effectiveness/effectiveness.css', 'defs/defs.css',
    'raw/raw.css', 'report/report.css', 'fleet/fleet.css'])('%s inherits semantic colours', file => {
    expect(read(file)).not.toMatch(/--(?:surface-[\w-]+|text-(?:heading|body|muted|faint))\s*:/)
  })

  it('record theme rules cannot reset the shell or default every record to light', () => {
    const css = read('specialistRecord/app-ds.css')
    expect(css).not.toMatch(/(?:^|[},])\s*\[data-theme=/m)
    expect(css).not.toMatch(/\.er-app\s*,\s*\[data-theme=/)
  })

  it.each(['visit/visit.css', 'log/log.css', 'scorecard/scorecard.css'])('%s aliases local surfaces and text', file => {
    expect(read(file)).not.toMatch(/--(?:vt|log|sc)-(?:surface-[\w-]+|card|sunken|text(?:-heading|-body)?):\s*#/)
  })

  it('controls and search do not reintroduce white surfaces', () => {
    for (const file of ['heatmap/heatmap.css', 'scorecard/scorecard.css', 'E1Search.tsx']) {
      expect(read(file)).not.toMatch(/background:\s*['"]?#[fF]{3,6}\b/)
    }
  })
})


it('pairs dark semantic surfaces with readable foregrounds while retaining light colours', () => {
  for (const file of ['waves/waves.css', 'specialistRecord/HeatmapRowBlock.tsx',
    'specialistRecord/TrainingRecordBlock.tsx', 'specialistRecord/specialistRecordApp.tsx']) {
    const source = read(file)
    expect(source).not.toMatch(/color:\s*['"]?var\(--(?:red-700|blue-700|neutral-150|neutral-100|neutral-600)\)/)
    expect(source).toContain('light-dark(var(--red-700), var(--text-danger))')
    expect(source).toContain('light-dark(var(--blue-700), var(--chart-3))')
  }
  expect(read('waves/waves.css')).toContain('light-dark(var(--neutral-600), var(--text-on-inverse))')
})
