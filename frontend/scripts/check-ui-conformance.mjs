// Runnable browser check against the local dev app:
// await (await import('/dashboard/v2/scripts/check-ui-conformance.mjs')).check()
const wait = ms => new Promise(resolve => setTimeout(resolve, ms))
const assert = (ok, message) => { if (!ok) throw new Error(message) }
export async function check() {
  const shell = document.querySelector('.v2-shell')
  assert(shell, 'FieldSpecialist shell missing')
  const toggle = shell.querySelector('.v2-theme-toggle')
  assert(toggle, 'Theme control missing')
  const initial = shell.dataset.theme
  const before = getComputedStyle(shell).backgroundColor
  toggle.click()
  await wait(100)
  assert(shell.dataset.theme !== initial, 'Theme did not switch')
  assert(getComputedStyle(shell).backgroundColor !== before, 'Rendered palette did not switch')
  assert(!document.documentElement.hasAttribute('data-theme'), 'FieldSpecialist theme leaked onto html')
  toggle.click()
  await wait(100)
  assert(shell.dataset.theme === initial, 'Theme did not restore')
  const strip = shell.querySelector('.er-training-strip')
  if (strip) {
    assert(!shell.querySelector('.v2-scope'), 'Single-person record incorrectly offers a scope switch')
    assert(shell.querySelector('.er-header').compareDocumentPosition(strip) & Node.DOCUMENT_POSITION_FOLLOWING, 'Training insert is not below identity')
    assert(strip.compareDocumentPosition(shell.querySelector('.er-verdict')) & Node.DOCUMENT_POSITION_FOLLOWING, 'Training insert is below operational panels')
    assert(strip.textContent.includes('TrainingAcademy training'), 'Training heading missing')
    assert(strip.getBoundingClientRect().right <= innerWidth + 1, 'Training insert overflows viewport')
  }
  if (innerWidth > 720) {
    shell.querySelector('[aria-label="Collapse menu"]')?.click()
    await wait(100)
    for (const link of shell.querySelectorAll('.v2-rail-group a')) {
      assert(link.querySelector('svg'), `Collapsed icon missing: ${link.textContent}`)
      assert(link.getAttribute('aria-label'), `Collapsed accessible name missing: ${link.textContent}`)
    }
  }
  assert(document.documentElement.scrollWidth <= innerWidth + 1, 'Page overflows viewport')
  return { route: location.hash, width: innerWidth, theme: initial, trainingState: strip?.dataset.state ?? null, result: 'PASS' }
}
