// C21 tests. Same constraint as PhoneBookApp.test.tsx: vitest runs in the NODE
// environment here (vite.config.ts declares no `test.environment`), so there is
// no jsdom and no @testing-library. useEffect never runs under
// renderToStaticMarkup, which means the composite fetch, the reset effect and
// every click path have no honest runtime seam in this file. They are tested as
// source-level contracts instead, which is what this component actually is: a
// wiring file whose defects are wiring defects.
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { PersonProfile, leavesProfile } from './PersonProfile'

const SOURCE = readFileSync(
  fileURLToPath(new URL('./PersonProfile.tsx', import.meta.url)),
  'utf8',
)

describe('reset on personId change (I12, R22)', () => {
  it('clears revealed emergency data on personId change', () => {
    // The single most sensitive line in this file: a revealed next of kin must
    // never survive a navigation to another colleague.
    expect(SOURCE).toContain('setEmergency(null)')
    expect(SOURCE).toContain('setRevealPending(false)')
    expect(SOURCE).toContain('setRevealError(null)')
  })

  it('leaves edit mode and closes the photo modal on personId change', () => {
    expect(SOURCE).toContain('setEditing(false)')
    expect(SOURCE).toContain('setPhotoOpen(false)')
  })

  it('keys the reset effect on personId, and keeps the stale guard', () => {
    expect(SOURCE).toContain('}, [personId, retryToken])')
    expect(SOURCE).toContain('let stale = false')
    expect(SOURCE).toContain('if (!stale) setState')
  })

  it('resets before the fetch resolves, not after', () => {
    const reset = SOURCE.indexOf('setEmergency(null)')
    const fetchCall = SOURCE.indexOf('getPerson(personId)')
    expect(reset).toBeGreaterThan(-1)
    expect(reset).toBeLessThan(fetchCall)
  })
})

describe('one edit mode, one entry flag', () => {
  it('holds a single boolean edit discriminant, not four modal states', () => {
    expect(SOURCE).toContain('const [editing, setEditing] = useState(false)')
    expect(SOURCE).not.toContain('editOpen')
  })

  it('renders Edit my profile only when can_edit', () => {
    expect(SOURCE).toContain('{person.can_edit && (')
    expect(SOURCE).toContain('Edit my profile')
    expect(SOURCE).toContain('className="viewnote"')
  })

  it('opens the same edit mode from every entry point', () => {
    // One shared opener handed to PersonalCard, InfoCard edit, Add vehicle,
    // Add role and Add education: the pack's one-entry-point rule.
    expect(SOURCE).toContain(
      'const openEdit = person.can_edit ? () => setEditing(true) : undefined',
    )
    expect(SOURCE).toContain('<PersonalCard person={person} onEdit={openEdit} />')
    expect(SOURCE).toContain('onEdit={openEdit}')
    expect(SOURCE).toContain('onAddVehicle={openEdit}')
    expect(SOURCE).toContain('<WorkHistory items={person.work_history} onAdd={openEdit} />')
    expect(SOURCE).toContain('<Education items={person.education} onAdd={openEdit} />')
  })

  it('renders edit mode instead of the read view, never beside it', () => {
    const guard = SOURCE.indexOf('if (editing) {')
    const readView = SOURCE.indexOf('<div className="wrap grid">')
    expect(guard).toBeGreaterThan(-1)
    expect(guard).toBeLessThan(readView)
    expect(SOURCE).toContain('<EditMode')
  })

  it('refetches the composite after a successful save', () => {
    expect(SOURCE).toContain('setRetryToken((t) => t + 1)')
    const saved = SOURCE.indexOf('onSaved={() => {')
    const bump = SOURCE.indexOf('setRetryToken((t) => t + 1)', saved)
    expect(saved).toBeGreaterThan(-1)
    expect(bump).toBeGreaterThan(saved)
  })

  it('keeps the photo as a modal, not part of edit mode', () => {
    expect(SOURCE).toContain('const [photoOpen, setPhotoOpen] = useState(false)')
    expect(SOURCE).toContain('{photoOpen && (')
    expect(SOURCE).toContain('<PhotoUploadModal')
    expect(SOURCE).toContain('onEditPhoto={person.can_edit ? () => setPhotoOpen(true) : undefined}')
  })
})

describe('unsaved-changes guard while edit mode is open', () => {
  it('treats a link to another profile as leaving, and the same profile as staying', () => {
    expect(leavesProfile('#phonebook/9', 1)).toBe(true)
    expect(leavesProfile('#phonebook/1', 1)).toBe(false)
    expect(leavesProfile('#pipeline', 1)).toBe(true)
    expect(leavesProfile('#phonebook', 1)).toBe(true)
  })

  it('ignores links that are not in-page hashes', () => {
    expect(leavesProfile(null, 1)).toBe(false)
    expect(leavesProfile('https://example.com', 1)).toBe(false)
    expect(leavesProfile('', 1)).toBe(false)
  })

  it('confirms before a hash navigation destroys an open draft', () => {
    // The topbar search stays interactive during edit mode, so clicking a
    // result used to change personId and drop the whole draft with no prompt.
    expect(SOURCE).toContain('if (!editing) return')
    expect(SOURCE).toContain('window.confirm(message)')
    expect(SOURCE).toContain("document.addEventListener('click', onClick, true)")
    expect(SOURCE).toContain("window.addEventListener('beforeunload', onBeforeUnload)")
    expect(SOURCE).toContain('}, [editing, personId, selfHandle])')
  })

  it('removes both listeners when edit mode closes', () => {
    expect(SOURCE).toContain("document.removeEventListener('click', onClick, true)")
    expect(SOURCE).toContain("window.removeEventListener('beforeunload', onBeforeUnload)")
  })

  it('uses the capture phase so the search dropdown cannot swallow the click', () => {
    const add = SOURCE.indexOf("document.addEventListener('click', onClick, true)")
    expect(add).toBeGreaterThan(-1)
    expect(SOURCE.slice(add)).not.toContain("document.addEventListener('click', onClick)")
  })
})

describe('composition', () => {
  // The retired symbol names are built rather than written out, so this file
  // does not itself become a hit for the repo-wide "no dead references" grep.
  const RETIRED = ['Org' + 'Tree', 'Edit' + 'Modals', 'orgTree' + 'Helpers']

  it('uses ReportingLine, and no retired org-tree or modal imports remain', () => {
    expect(SOURCE).toContain("import { ReportingLine } from './ReportingLine'")
    expect(SOURCE).toContain('<ReportingLine personId={person.person_id} />')
    for (const name of RETIRED) expect(SOURCE).not.toContain(name)
  })

  it('renders no trivia section (D4)', () => {
    const dropped = ['fun' + ' fact', 'joining' + '_rank', 'birthday' + '_twin']
    for (const token of dropped) {
      expect(new RegExp(token.replace(/[ _]/, '.?'), 'i').test(SOURCE)).toBe(false)
    }
  })

  it('renders sections in pack order', () => {
    const order = [
      '<BadgeCard',
      '<PersonalCard',
      'className="viewnote"',
      '<AchievementsRack',
      '<InfoCard',
      '<ReportingLine',
      '<WorkHistory',
      '<Education',
      'className="defs"',
    ].map((needle) => SOURCE.indexOf(needle))
    expect(order.every((i) => i > -1)).toBe(true)
    expect([...order].sort((a, b) => a - b)).toEqual(order)
  })

  it('keeps the rail and main split', () => {
    expect(SOURCE).toContain('<aside className="rail">')
    expect(SOURCE).toContain('<main className="main">')
  })
})

describe('load states', () => {
  it('renders the skeleton while the composite is in flight', () => {
    // No effects run in this environment, so the first paint is the honest
    // subject here: the loading state.
    const html = renderToStaticMarkup(<PersonProfile personId={1} />)
    expect(html).toContain('Loading profile')
  })

  it('keeps the not-found and error state cards', () => {
    expect(SOURCE).toContain('Profile not found')
    expect(SOURCE).toContain('Could not load this profile')
    expect(SOURCE).toContain('retry={() => setRetryToken((t) => t + 1)}')
  })
})

describe('definitions block', () => {
  it('covers vehicles, Slack handle and copying', () => {
    expect(SOURCE).toContain('<b>Vehicles.</b>')
    expect(SOURCE).toContain('<b>Slack handle.</b>')
    expect(SOURCE).toContain('<b>Copying.</b>')
  })

  it('names the two new fields in the self filled entry', () => {
    const self = SOURCE.slice(SOURCE.indexOf('<b>Self filled fields.</b>'))
    const entry = self.slice(0, self.indexOf('</p>'))
    expect(entry).toContain('Slack handle')
    expect(entry).toContain('vehicles')
  })
})

describe('copy', () => {
  it('has no em dash or en dash anywhere in the file', () => {
    // Built from codepoints so this guard is not itself a lint hit.
    const EM = String.fromCharCode(0x2014)
    const EN = String.fromCharCode(0x2013)
    expect(SOURCE.includes(EM)).toBe(false)
    expect(SOURCE.includes(EN)).toBe(false)
  })
})

describe('leavesProfile with handle URLs (specs/213b)', () => {
  it('treats the numeric self-link as staying', () => {
    expect(leavesProfile('#phonebook/391', 391, 'alex.r@')).toBe(false)
  })

  it('treats the HANDLE self-link as staying, so a self-click never prompts', () => {
    // Before specs/213b this compared only against #phonebook/391, so the
    // canonical href counted as a departure and prompted "discard changes?"
    // on a click that goes nowhere.
    expect(leavesProfile('#phonebook/alex.r', 391, 'alex.r@')).toBe(false)
  })

  it('still treats a different person as leaving', () => {
    expect(leavesProfile('#phonebook/priya.s', 391, 'alex.r@')).toBe(true)
    expect(leavesProfile('#phonebook/392', 391, 'alex.r@')).toBe(true)
  })

  it('is safe when the person has no handle', () => {
    expect(leavesProfile('#phonebook/391', 391, null)).toBe(false)
    expect(leavesProfile('#phonebook/392', 391, null)).toBe(true)
  })
})
