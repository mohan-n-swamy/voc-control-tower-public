import { readFileSync } from 'node:fs'
import { expect, it } from 'vitest'

it('person options come from the unfiltered snapshot, independent of current table filters', () => {
  const source = readFileSync(new URL('./GovApp.tsx', import.meta.url), 'utf8')
  expect(source).toMatch(/const peopleLog = useLoad<LogResponse>\(\(\) => getLog\(\{ days: 30 \}\), \[reloadKey\]\)/)
  expect(source).toMatch(/const people = useMemo\([\s\S]*?peopleLog\.data[\s\S]*?\[peopleLog\.data\]\)/)
  expect(source).toContain('getLog(filters), [action, person, reloadKey]')
})
