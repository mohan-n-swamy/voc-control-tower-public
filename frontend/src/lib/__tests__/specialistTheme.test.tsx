import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, it, vi } from 'vitest'
import { useSpecialistTheme } from '../specialistTheme'
import ExitEvidenceApp from '../../screens/exitEvidence/ExitEvidenceApp'
let toggle: () => void
function Harness() {
  const [theme, switchTheme] = useSpecialistTheme()
  toggle = switchTheme
  return <span>{theme}</span>
}
afterEach(() => vi.unstubAllGlobals())
it('persists the same preference across the shell hook and restricted exit gate', () => {
  let value = 'light'
  vi.stubGlobal('localStorage', { getItem: () => value, setItem: (key: string, next: string) => { expect(key).toBe('voc-ct.specialist.theme'); value = next } })
  expect(renderToStaticMarkup(<Harness />)).toContain('light')
  toggle()
  expect(value).toBe('dark')
  const html = renderToStaticMarkup(<ExitEvidenceApp specialistId={42} />)
  expect(html).toContain('class="v2-shell exit-theme" data-theme="dark"')
  expect(html).toContain('aria-pressed="true"')
  expect(html).toContain('Light theme')
  expect(html).toContain('Restricted view')
  expect(html).not.toContain('v2-rail')
})
it('defaults to light and keeps switching available when storage is unavailable', () => {
  vi.stubGlobal('localStorage', { getItem: () => { throw new Error('blocked') }, setItem: () => { throw new Error('blocked') } })
  expect(renderToStaticMarkup(<Harness />)).toContain('light')
  expect(() => toggle()).not.toThrow()
  expect(renderToStaticMarkup(<ExitEvidenceApp specialistId={42} />)).toContain('Dark theme')
})
