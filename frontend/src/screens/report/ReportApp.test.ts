import { readFileSync } from 'node:fs'
import { expect, it } from 'vitest'

it('CSV export failures stay in the report, including rejected network requests', () => {
  const source = readFileSync(new URL('./ReportApp.tsx', import.meta.url), 'utf8')
  const handler = source.slice(source.indexOf('const onCsv ='), source.indexOf('const onPng ='))
  expect(handler).not.toMatch(/\balert\(/)
  expect(handler).toContain('setExportNote(null)')
  expect(handler).toContain('if (!res.ok)')
  expect(handler).toContain('catch (error)')
  expect(handler.match(/setExportNote\(`CSV export failed/g)).toHaveLength(2)
  expect(source).toContain('role="alert">{exportNote}')
})


it('only labels the latest period provisional when the loaded wire says so', () => {
  const source = readFileSync(new URL('./ReportApp.tsx', import.meta.url), 'utf8')
  expect(source).toMatch(/!main.loading && data\?\.periods\[0\]\?\.provisional \? \([\s\S]*?className="rpt-chip-prov"/)
})
