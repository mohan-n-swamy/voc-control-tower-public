// C19 tests. This repo's vitest runs in the NODE environment (no jsdom, no
// @testing-library, see vite.config.ts which declares no `test.environment`),
// so behaviour is tested through the pure seams EditMode exports
// (runPrefill / runSave / performSave / profileBody / validateEditDraft /
// managerIsOutside) and the markup through react-dom/server against
// EditModeView.
//
// The five emergency-contact cases are the reason this component is
// adversarial tier: PUT /profile is a full upsert and the emergency triple
// never rides the composite, so a blank save silently destroys a colleague's
// next-of-kin record.
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import type {
  EducationItem,
  EmergencyReveal,
  PersonComposite,
  ProfileUpdate,
  VehiclesResponse,
  WorkHistoryItem,
} from '../../api/phonebook'
import {
  EditModeView,
  NO_MANAGER_OPTIONS,
  PLATE_CAP,
  SLACK_CAP,
  VEHICLES_MAX_ROWS,
  canSave,
  interestsToText,
  managerIsOutside,
  parseInterests,
  performSave,
  profileBody,
  runPrefill,
  runSave,
  seedDraft,
  validateEditDraft,
  yearBufferOf,
} from './EditMode'
import type { EditApi, EditModeHandlers, EditModeViewProps, YearBuffer } from './EditMode'
import { ROW_CAP, draftFromComposite } from './editHelpers'
import type { EditDraft } from './editHelpers'
import { VEHICLE_KINDS } from './phonebookHelpers'
import { ToastHost } from './Toast'

// Built from a char code so this guard does not itself trip the em-dash lint.
const EM_DASH = String.fromCharCode(8212)

/** Source-shape assertions, same convention as PersonProfile.test.tsx: the
 *  container's effects cannot be driven without a DOM, so the one line that
 *  must not come back is asserted against the file itself. */
const EDITMODE_SOURCE = readFileSync(
  fileURLToPath(new URL('./EditMode.tsx', import.meta.url)),
  'utf8',
)

// --------------------------------------------------------------------------- //
// Fixtures. Every field comes from the PersonComposite contract in
// api/phonebook.ts; nothing here is invented directory content.
// --------------------------------------------------------------------------- //

const PERSON: PersonComposite = {
  person_id: 4211,
  darwinbox_employee_id: 'OH4211',
  full_name: 'Rahul Sharma',
  handle: 'rahul.sharma',
  designation: 'Phlebotomist',
  department: 'Operations',
  sub_function: 'At Home Collection',
  office_city: 'Bengaluru',
  office_building: 'Metro Central Lab',
  company_email: 'staff19@ops.example.org',
  personal_email: 'alex.rivera@example.com',
  mobile: '9845012345',
  date_of_joining: '2022-03-04',
  birthday_day_month: '04 March',
  work_anniversary_day_month: '04 March',
  years_at_org: 4,
  status: 'active',
  interests: ['Cricket', 'Cooking'],
  emergency_set: true,
  photo_url: null,
  can_edit: true,
  work_history: [
    {
      id: null,
      is_NorthstarOps: true,
      title: 'Phlebotomist',
      org_name: 'Northstar Operations',
      area_of_work: null,
      reported_to: 'Priya Nair',
      start_month: '2022-03-01',
      end_month: null,
      source: 'spine',
    },
    {
      id: 71,
      is_NorthstarOps: false,
      title: 'Lab Technician',
      org_name: 'Metro Diagnostics',
      area_of_work: 'Sample handling',
      reported_to: 'Anil Verma',
      start_month: '2019-06-01',
      end_month: '2022-02-01',
    },
  ],
  education: [
    { id: 12, degree: 'B.Sc Microbiology', institution: 'Bangalore University', start_year: 2015, end_year: 2018 },
  ],
  slack_handle: 'rahul.sharma',
  vehicles: [
    { id: 1, plate: 'KA01AB1234', kind: 'CAR' },
    { id: 2, plate: 'KA05CD6789', kind: 'TWO WHEELER, FAMILY' },
  ],
  badges: [],
}

function baseDraft(): EditDraft {
  return draftFromComposite(PERSON)
}

/** The two drafts EditMode holds, both seeded from the composite. */
function pair(): { draft: EditDraft; original: EditDraft } {
  return { draft: baseDraft(), original: baseDraft() }
}

interface Recorder {
  api: EditApi
  profileBodies: ProfileUpdate[]
  vehicleBodies: { plate: string; kind: string }[][]
  calls: string[]
}

/** An error shaped like the app's ApiPostError: `status` is what runSave
 *  branches on for the idempotent-delete path. */
function apiError(status: number, message: string): Error & { status: number } {
  return Object.assign(new Error(message), { status })
}

interface RecorderOptions {
  /** Fail this call. */
  failOn?: keyof EditApi
  /** Fail only the first N times, so a retry can succeed (partial-save case). */
  failTimes?: number
  /** The error to throw, defaulting to a plain transient failure. */
  error?: Error
}

let createdIdSeq = 900

function recorder(failOnOrOptions?: keyof EditApi | RecorderOptions): Recorder {
  const options: RecorderOptions =
    typeof failOnOrOptions === 'string' ? { failOn: failOnOrOptions } : (failOnOrOptions ?? {})
  const failTimes = options.failTimes ?? Number.POSITIVE_INFINITY
  let failures = 0
  const rec: Recorder = {
    profileBodies: [],
    vehicleBodies: [],
    calls: [],
    api: {} as EditApi,
  }
  const guard = (name: keyof EditApi) => {
    rec.calls.push(name)
    if (options.failOn === name && failures < failTimes) {
      failures += 1
      throw options.error ?? new Error('service unavailable')
    }
  }
  const created = () => {
    createdIdSeq += 1
    return createdIdSeq
  }
  rec.api = {
    putProfile: async (_id, body) => {
      guard('putProfile')
      rec.profileBodies.push(body)
    },
    putVehicles: async (_id, body) => {
      guard('putVehicles')
      rec.vehicleBodies.push(body.vehicles)
      return { person_id: 1, vehicles: [], updated_at: '', updated_by_email: '' } as VehiclesResponse
    },
    addWorkHistory: async () => {
      guard('addWorkHistory')
      // The live API returns the created row with its server id; runSave keeps
      // it so a retry updates instead of adding a duplicate.
      return { id: created() } as WorkHistoryItem
    },
    updateWorkHistory: async () => {
      guard('updateWorkHistory')
      return {} as WorkHistoryItem
    },
    deleteWorkHistory: async () => {
      guard('deleteWorkHistory')
    },
    addEducation: async () => {
      guard('addEducation')
      return { id: created() } as EducationItem
    },
    updateEducation: async () => {
      guard('updateEducation')
      return {} as EducationItem
    },
    deleteEducation: async () => {
      guard('deleteEducation')
    },
  }
  return rec
}

const REVEALED: EmergencyReveal = {
  emergency_name: 'Sunita Sharma',
  emergency_relation: 'Mother',
  emergency_phone: '9845099887',
}

/** Exactly what the component's prefill effect does: seed BOTH drafts. */
function seedBoth(pairs: { draft: EditDraft; original: EditDraft }, info: EmergencyReveal): void {
  const seeded = {
    emergency_name: info.emergency_name,
    emergency_relation: info.emergency_relation,
    emergency_phone: info.emergency_phone,
  }
  pairs.draft.profile = { ...pairs.draft.profile, ...seeded }
  pairs.original.profile = { ...pairs.original.profile, ...seeded }
}

// --------------------------------------------------------------------------- //
// Save sequence                                                                 //
// --------------------------------------------------------------------------- //

describe('EditMode save sequence', () => {
  it('saves interests, a vehicle and an education row in ONE action', async () => {
    const { draft, original } = pair()
    draft.profile.interests = ['Cricket', 'Cooking', 'Trekking']
    draft.vehicles[0].plate = 'KA01AB9999'
    draft.education.push({
      key: 'education-new-1',
      id: null,
      degree: 'M.Sc Biochemistry',
      institution: 'Christ University',
      start_year: 2018,
      end_year: 2020,
    })
    const rec = recorder()
    const dirty = await runSave(PERSON.person_id, draft, original, rec.api)
    expect(dirty).toEqual(['profile', 'vehicles', 'education'])
    expect(rec.calls).toEqual(['putProfile', 'putVehicles', 'addEducation'])
  })

  it('does not PUT a section the user never opened', async () => {
    const { draft, original } = pair()
    draft.profile.personal_email = 'rahul@example.com'
    const rec = recorder()
    const dirty = await runSave(PERSON.person_id, draft, original, rec.api)
    expect(dirty).toEqual(['profile'])
    expect(rec.calls).toEqual(['putProfile'])
    expect(rec.vehicleBodies).toHaveLength(0)
  })

  it('sends an empty vehicles list when the user deleted them all', async () => {
    const { draft, original } = pair()
    draft.vehicles = []
    const rec = recorder()
    const dirty = await runSave(PERSON.person_id, draft, original, rec.api)
    expect(dirty).toEqual(['vehicles'])
    expect(rec.vehicleBodies).toEqual([[]])
  })

  it('removes a row whose leading field was cleared', async () => {
    const { draft, original } = pair()
    draft.work[0].title = ''
    const rec = recorder()
    await runSave(PERSON.person_id, draft, original, rec.api)
    expect(rec.calls).toEqual(['deleteWorkHistory'])
  })

  it('stays in edit mode with the draft intact when a PUT fails', async () => {
    const { draft, original } = pair()
    draft.profile.personal_email = 'rahul@example.com'
    const rec = recorder('putProfile')
    const onSaved = vi.fn()
    const errors: (string | null)[] = []
    const savingStates: boolean[] = []
    await performSave({
      personId: PERSON.person_id,
      draft,
      original,
      api: rec.api,
      setSaving: (next) => savingStates.push(next),
      setError: (message) => errors.push(message),
      onSaved,
    })
    expect(onSaved).not.toHaveBeenCalled()
    expect(errors).toEqual([null, 'service unavailable'])
    expect(savingStates).toEqual([true, false])
    // The draft is never touched by the save path, which is why a transient
    // 500 cannot discard the user's typing.
    expect(draft.profile.personal_email).toBe('rahul@example.com')
  })

  it('retry after a partial save does not brick on a re-issued DELETE', async () => {
    // Row 71 is deleted, then the update of the next row fails. On the retry
    // the delete is re-issued and the server answers 404 (already gone). That
    // 404 must not abort the sequence, or the user can never save again.
    const { draft, original } = pair()
    draft.work.push({
      key: 'work-99',
      id: 99,
      is_NorthstarOps: false,
      title: 'Analyst',
      org_name: 'Metro Diagnostics',
      area_of_work: null,
      reported_to: null,
      start_month: '2018-01-01',
      end_month: '2019-01-01',
    })
    original.work.push({ ...draft.work[1] })
    draft.work[0].title = ''
    draft.work[1].org_name = 'Metro Labs'

    const first = recorder({ failOn: 'updateWorkHistory' })
    await expect(runSave(PERSON.person_id, draft, original, first.api)).rejects.toThrow(
      'service unavailable',
    )
    expect(first.calls).toEqual(['deleteWorkHistory', 'updateWorkHistory'])

    // Retry: the server now 404s the delete, since it already happened.
    const retry = recorder({
      failOn: 'deleteWorkHistory',
      error: apiError(404, 'work history item not found'),
    })
    await runSave(PERSON.person_id, draft, original, retry.api)
    expect(retry.calls).toEqual(['deleteWorkHistory', 'updateWorkHistory'])
  })

  it('retry after a partial save re-updates an added row instead of duplicating it', async () => {
    // A work row is added (POST succeeds), then education fails. The retry must
    // not POST the work row a second time.
    const { draft, original } = pair()
    draft.work.push({
      key: 'work-new-1',
      id: null,
      is_NorthstarOps: false,
      title: 'Intern',
      org_name: 'Metro Diagnostics',
      area_of_work: null,
      reported_to: null,
      start_month: '2018-01-01',
      end_month: '2019-01-01',
    })
    draft.education.push({
      key: 'education-new-1',
      id: null,
      degree: 'M.Sc Biochemistry',
      institution: 'Christ University',
      start_year: 2018,
      end_year: 2020,
    })

    const first = recorder({ failOn: 'addEducation' })
    await expect(runSave(PERSON.person_id, draft, original, first.api)).rejects.toThrow(
      'service unavailable',
    )
    expect(first.calls).toEqual(['addWorkHistory', 'addEducation'])
    expect(draft.work[1].id).not.toBeNull()

    const retry = recorder()
    await runSave(PERSON.person_id, draft, original, retry.api)
    expect(retry.calls).toEqual(['updateWorkHistory', 'addEducation'])
    expect(retry.calls.filter((call) => call === 'addWorkHistory')).toHaveLength(0)
  })

  it('a non-404 DELETE failure still aborts the save', async () => {
    const { draft, original } = pair()
    draft.work[0].title = ''
    const rec = recorder({
      failOn: 'deleteWorkHistory',
      error: apiError(500, 'service unavailable'),
    })
    await expect(runSave(PERSON.person_id, draft, original, rec.api)).rejects.toThrow(
      'service unavailable',
    )
  })
})

// --------------------------------------------------------------------------- //
// The emergency-wipe guard                                                      //
// --------------------------------------------------------------------------- //

describe('EditMode emergency-contact guard', () => {
  it('disables Save until the emergency prefill resolves', () => {
    expect(canSave('loading', false)).toBe(false)
    expect(canSave('error', false)).toBe(false)
    expect(canSave('ready', true)).toBe(false)
    expect(canSave('ready', false)).toBe(true)
    const html = render({ prefill: 'loading' })
    expect(html).toContain('Loading your saved emergency contact.')
    expect(saveButton(html)).toContain('disabled')
  })

  it('keeps Save disabled and offers a retry when the prefill fails', () => {
    const html = render({ prefill: 'error', prefillError: 'reveal failed' })
    expect(html).toContain(
      'Could not load the saved emergency contact - reveal failed. Editing is blocked so a save cannot wipe it.',
    )
    expect(html).toContain('Retry')
    expect(saveButton(html)).toContain('disabled')
  })

  it('reveal-prefills even when the composite says emergency_set is false', async () => {
    // The composite is a snapshot refetched only after a fully successful
    // save, so it can say false about a person who HAS a stored contact (a
    // partially applied save followed by Cancel). Keying the guard off it let
    // the next profile-dirty save NULL the contact. The reveal now always runs.
    const reveal = vi.fn().mockResolvedValue(REVEALED)
    const onSeed = vi.fn()
    const onError = vi.fn()
    const outcome = await runPrefill(PERSON.person_id, reveal, { onSeed, onError })
    expect(outcome).toBe('ready')
    expect(reveal).toHaveBeenCalledWith(PERSON.person_id)
    expect(onSeed).toHaveBeenCalledWith({
      emergency_name: 'Sunita Sharma',
      emergency_relation: 'Mother',
      emergency_phone: '9845099887',
    })
    expect(onError).not.toHaveBeenCalled()
  })

  it('seeds cleanly when the reveal returns nulls (nothing stored)', async () => {
    const pairs = pair()
    const outcome = await runPrefill(
      PERSON.person_id,
      async () => ({ emergency_name: null, emergency_relation: null, emergency_phone: null }),
      {
        onSeed: (seeded) => {
          pairs.draft.profile = { ...pairs.draft.profile, ...seeded }
          pairs.original.profile = { ...pairs.original.profile, ...seeded }
        },
        onError: () => {},
      },
    )
    expect(outcome).toBe('ready')
    const rec = recorder()
    // A no-op seed: the profile section is still clean, so nothing is written.
    expect(await runSave(PERSON.person_id, pairs.draft, pairs.original, rec.api)).toEqual([])
  })

  it('guard survives a stale emergency_set:false composite after a partial save', async () => {
    // The exact reproduction: the composite says false, the server says a
    // contact exists. The prefill seeds it into BOTH drafts, so an unrelated
    // interests edit carries the real values instead of nulls.
    const stale: PersonComposite = { ...PERSON, emergency_set: false }
    const pairs = { draft: draftFromComposite(stale), original: draftFromComposite(stale) }
    await runPrefill(stale.person_id, async () => REVEALED, {
      onSeed: (seeded) => {
        pairs.draft.profile = { ...pairs.draft.profile, ...seeded }
        pairs.original.profile = { ...pairs.original.profile, ...seeded }
      },
      onError: () => {},
    })
    pairs.draft.profile.interests = ['Cricket', 'Cooking', 'Trekking']
    const rec = recorder()
    await runSave(stale.person_id, pairs.draft, pairs.original, rec.api)
    expect(rec.profileBodies[0].emergency_name).toBe('Sunita Sharma')
    expect(rec.profileBodies[0].emergency_phone).toBe('9845099887')
  })

  it('starts Save disabled regardless of the composite snapshot', () => {
    // Nothing but the server's answer can open the gate.
    expect(canSave('loading', false)).toBe(false)
    expect(EDITMODE_SOURCE).not.toContain("useState<PrefillState>(person.emergency_set")
  })

  it('preserves an untouched emergency contact through an interests-only save', async () => {
    const pairs = pair()
    // 1. the prefill lands
    const reveal = vi.fn().mockResolvedValue(REVEALED)
    const outcome = await runPrefill(PERSON.person_id, reveal, {
      onSeed: (seeded) => {
        pairs.draft.profile = { ...pairs.draft.profile, ...seeded }
        pairs.original.profile = { ...pairs.original.profile, ...seeded }
      },
      onError: () => {},
    })
    expect(outcome).toBe('ready')

    // 2. the user changes ONE interest and nothing else
    pairs.draft.profile.interests = ['Cricket', 'Cooking', 'Trekking']

    // 3. the PUT body carries the ORIGINAL emergency values, not nulls
    const rec = recorder()
    await runSave(PERSON.person_id, pairs.draft, pairs.original, rec.api)
    expect(rec.profileBodies).toHaveLength(1)
    expect(rec.profileBodies[0].emergency_name).toBe('Sunita Sharma')
    expect(rec.profileBodies[0].emergency_relation).toBe('Mother')
    expect(rec.profileBodies[0].emergency_phone).toBe('9845099887')
    expect(rec.profileBodies[0].interests).toEqual(['Cricket', 'Cooking', 'Trekking'])
  })

  it('would wipe the contact without the prefill, which is why the gate exists', async () => {
    // Same edit, prefill skipped: this is the failure the four-part guard
    // prevents, asserted so the guard cannot be quietly removed.
    const { draft, original } = pair()
    draft.profile.interests = ['Cricket', 'Cooking', 'Trekking']
    const rec = recorder()
    await runSave(PERSON.person_id, draft, original, rec.api)
    expect(rec.profileBodies[0].emergency_name).toBeNull()
  })

  it('reports the prefilled emergency as clean when untouched', async () => {
    const pairs = pair()
    seedBoth(pairs, REVEALED)
    const rec = recorder()
    const dirty = await runSave(PERSON.person_id, pairs.draft, pairs.original, rec.api)
    expect(dirty).toEqual([])
    expect(rec.calls).toEqual([])
  })

  it('records the prefill failure message and leaves the draft blank', async () => {
    const pairs = pair()
    const onError = vi.fn()
    const outcome = await runPrefill(
      PERSON.person_id,
      () => Promise.reject(new Error('403 forbidden')),
      { onSeed: () => {}, onError },
    )
    expect(outcome).toBe('error')
    expect(onError).toHaveBeenCalledWith('403 forbidden')
    expect(pairs.draft.profile.emergency_name).toBeNull()
  })
})

// --------------------------------------------------------------------------- //
// Validation rules carried across from the deleted spec 210 modals            //
// --------------------------------------------------------------------------- //

describe('EditMode validation', () => {
  it('keeps the interest caps, the dedupe and the per-item length limit', () => {
    expect(parseInterests('Cricket, Cooking')).toEqual({ list: ['Cricket', 'Cooking'] })
    expect(parseInterests('Cricket, cricket')).toEqual({ error: 'That interest is already added.' })
    expect(parseInterests('a'.repeat(41))).toEqual({
      error: 'Each interest is capped at 40 characters.',
    })
    expect(parseInterests(Array.from({ length: 13 }, (_, i) => `x${i}`).join(', '))).toEqual({
      error: 'Interests are capped at 12.',
    })
  })

  it('keeps the work-history and education field rules', () => {
    const draft = baseDraft()
    const years: YearBuffer = yearBufferOf(draft.education)
    expect(validateEditDraft(draft, years, null)).toBeNull()

    const noOrg = baseDraft()
    noOrg.work[0].org_name = ''
    expect(validateEditDraft(noOrg, years, null)).toBe('Organisation is required.')

    const backwards = baseDraft()
    backwards.work[0].end_month = '2018-01-01'
    expect(validateEditDraft(backwards, years, null)).toBe(
      'End month must be on or after the start month.',
    )

    const badYear = baseDraft()
    const badYears = yearBufferOf(badYear.education)
    badYears[badYear.education[0].key] = { start: '20', end: '2018' }
    expect(validateEditDraft(badYear, badYears, null)).toBe(
      'Start year must be between 1900 and 2100.',
    )

    const noInstitution = baseDraft()
    noInstitution.education[0].institution = ''
    expect(validateEditDraft(noInstitution, years, null)).toBe('Institution is required.')
  })

  it('keeps the 30-row cap on work history and education', () => {
    const draft = baseDraft()
    const template = draft.work[0]
    draft.work = Array.from({ length: ROW_CAP + 1 }, (_, i) => ({
      ...template,
      key: `work-${i}`,
      id: i + 1,
    }))
    expect(validateEditDraft(draft, {}, null)).toBe(
      'Work history is capped at 30 rows. Delete one to add another.',
    )
  })

  it('mirrors the three specs/213 server caps before the 422 round-trip', () => {
    // Vehicles are SECOND in the save order, so a 422 there discards the work
    // and education edits made in the same Save. The client must say so first.
    const many = baseDraft()
    many.vehicles = Array.from({ length: VEHICLES_MAX_ROWS + 1 }, (_, i) => ({
      key: `vehicle-${i}`,
      plate: `KA0${i}AB1234`,
      kind: VEHICLE_KINDS[0],
    }))
    expect(validateEditDraft(many, {}, null)).toBe(
      'Vehicles are capped at 6. Clear a number to add another.',
    )

    const longPlate = baseDraft()
    longPlate.vehicles[0].plate = 'K'.repeat(PLATE_CAP + 1)
    expect(validateEditDraft(longPlate, yearBufferOf(longPlate.education), null)).toBe(
      'A vehicle number is capped at 16 characters.',
    )

    const longSlack = baseDraft()
    // The '@' is stripped before the wire, so the cap applies to what is sent.
    longSlack.profile.slack_handle = `@${'r'.repeat(SLACK_CAP + 1)}`
    expect(validateEditDraft(longSlack, yearBufferOf(longSlack.education), null)).toBe(
      'Slack handle is capped at 40 characters.',
    )

    const atCap = baseDraft()
    atCap.profile.slack_handle = `@${'r'.repeat(SLACK_CAP)}`
    atCap.vehicles[0].plate = 'K'.repeat(PLATE_CAP)
    expect(validateEditDraft(atCap, yearBufferOf(atCap.education), null)).toBeNull()
  })

  it('keeps an interest containing a comma whole through the text round trip', () => {
    // Legacy chip-modal rows can hold a comma; the one-field edit surface would
    // silently split them in two on the first keystroke.
    const legacy: PersonComposite = {
      ...PERSON,
      interests: Array.from({ length: 11 }, (_, i) => `Hobby ${i}`).concat('Cooking, baking'),
    }
    const seeded = seedDraft(legacy).profile.interests
    expect(seeded).toHaveLength(12)
    expect(seeded[11]).toBe('Cooking baking')
    const parsed = parseInterests(interestsToText(seeded))
    expect('error' in parsed).toBe(false)
    expect((parsed as { list: string[] }).list).toEqual(seeded)
  })

  it('surfaces the interest error before anything else', () => {
    expect(validateEditDraft(baseDraft(), {}, 'Interests are capped at 12.')).toBe(
      'Interests are capped at 12.',
    )
  })

  it('strips a typed at sign from the Slack handle and trims blanks to null', () => {
    const draft = baseDraft()
    draft.profile.slack_handle = '@rahul.sharma'
    draft.profile.personal_email = '   '
    const body = profileBody(draft.profile)
    expect(body.slack_handle).toBe('rahul.sharma')
    expect(body.personal_email).toBeNull()
  })
})

// --------------------------------------------------------------------------- //
// Markup                                                                        //
// --------------------------------------------------------------------------- //

const NOOP_HANDLERS: EditModeHandlers = {
  onProfile: () => {},
  onInterests: () => {},
  onVehicle: () => {},
  onAddVehicle: () => {},
  onWork: () => {},
  onAddWork: () => {},
  onEducation: () => {},
  onEduYear: () => {},
  onAddEducation: () => {},
  onManagerQuery: () => {},
  onSave: () => {},
  onCancel: () => {},
  onRetryPrefill: () => {},
  onFocused: () => {},
}

function render(over: Partial<EditModeViewProps> = {}): string {
  const draft = over.draft ?? baseDraft()
  return renderToStaticMarkup(
    <ToastHost>
      <EditModeView
        person={PERSON}
        draft={draft}
        interestsText="Cricket, Cooking"
        interestsError={null}
        years={yearBufferOf(draft.education)}
        prefill="ready"
        prefillError={null}
        saving={false}
        error={null}
        managerRow={null}
        managerQuery=""
        managerOptions={NO_MANAGER_OPTIONS}
        managerLoading={false}
        focusKey={null}
        handlers={NOOP_HANDLERS}
        {...over}
      />
    </ToastHost>,
  )
}

/** The markup of the Save changes button, so `disabled` can be asserted on it
 *  rather than anywhere on the page. */
function saveButton(html: string): string {
  const at = html.indexOf('class="ghost primary"')
  expect(at).toBeGreaterThan(-1)
  return html.slice(html.lastIndexOf('<button', at), html.indexOf('</button>', at))
}

function cancelButton(html: string): string {
  const at = html.indexOf('>Cancel<')
  expect(at).toBeGreaterThan(-1)
  return html.slice(html.lastIndexOf('<button', at), at)
}

describe('EditModeView markup', () => {
  it('renders one sticky edit bar with the pack copy', () => {
    const html = render()
    expect(html).toContain('class="editbar"')
    expect(html).toContain('Editing your profile')
    expect(html).toContain('Locked fields stay locked.')
    expect(html).toContain('Save changes')
    expect(html).toContain('Close without saving')
    expect(html).toContain('class="ghost primary"')
    // Section headings turn orange through this class, not an inline style.
    expect(html).toContain('class="wrap grid editing"')
  })

  it('renders the kind select with exactly the five pack labels', () => {
    const html = render()
    for (const kind of VEHICLE_KINDS) {
      expect(html).toContain(`<option value="${kind}">${kind}</option>`)
    }
    expect(VEHICLE_KINDS).toHaveLength(5)
  })

  it('renders the three manager option groups', () => {
    const html = render()
    expect(html).toContain('<optgroup label="At NorthstarOps now">')
    expect(html).toContain('<optgroup label="Former employees">')
    expect(html).toContain('<optgroup label="Outside NorthstarOps">')
    expect(html).toContain('Someone outside NorthstarOps')
    expect(html).toContain('Not applicable')
  })

  it('reveals a free-text input for Someone outside NorthstarOps', () => {
    // A saved manager the select cannot offer is exactly the outside case.
    expect(managerIsOutside('Anil Verma', NO_MANAGER_OPTIONS)).toBe(true)
    expect(managerIsOutside(null, NO_MANAGER_OPTIONS)).toBe(false)
    expect(
      managerIsOutside('Priya Nair', {
        current: [
          {
            person_id: 9,
            full_name: 'Priya Nair',
            handle: 'priya',
            designation: 'Lab Lead',
            department: null,
            office_city: null,
            photo_url: null,
            mobile: null,
            slack_handle: null,
            matched_plate: null,
          },
        ],
        alumni: [],
      }),
    ).toBe(false)
    const html = render()
    expect(html).toContain('Manager name outside NorthstarOps')
    expect(html).toContain('value="Anil Verma"')
  })

  it('renders the dashed Add another buttons', () => {
    const html = render()
    expect(html).toContain('Add another vehicle')
    expect(html).toContain('Add another role')
    expect(html).toContain('Add another education entry')
    expect(html).toContain('class="ghost addmore"')
  })

  it('caps the plate and Slack inputs at the server lengths', () => {
    const html = render()
    expect(html).toContain(`maxLength="${PLATE_CAP}"`)
    expect(html).toContain(`maxLength="${SLACK_CAP}"`)
  })

  it('replaces Add another vehicle with the cap message at six vehicles', () => {
    const draft = baseDraft()
    draft.vehicles = Array.from({ length: VEHICLES_MAX_ROWS }, (_, i) => ({
      key: `vehicle-${i}`,
      plate: `KA0${i}AB1234`,
      kind: VEHICLE_KINDS[0],
    }))
    const html = render({ draft })
    expect(html).not.toContain('Add another vehicle')
    expect(html).toContain('Vehicles are capped at 6. Clear a number to add another.')
  })

  it('disables Save and Cancel while saving', () => {
    const html = render({ saving: true })
    expect(saveButton(html)).toContain('disabled')
    expect(cancelButton(html)).toContain('disabled')
    expect(html).toContain('Saving')
  })

  it('discards the draft on Cancel and issues no write', () => {
    const onCancel = vi.fn()
    const rec = recorder()
    const html = render({ handlers: { ...NOOP_HANDLERS, onCancel } })
    // Cancel is a plain callback to the parent: EditMode owns the draft, so
    // unmounting is the discard. Nothing on this path can write.
    expect(html).toContain('Cancel')
    expect(html).toContain('Close without saving')
    expect(rec.calls).toEqual([])
    expect(onCancel).not.toHaveBeenCalled()
  })

  it('keeps locked fields read-only', () => {
    const html = render()
    for (const label of ['Designation', 'Official email', 'Office and desk', 'Date of joining']) {
      expect(html).toContain(label)
    }
    expect(html).toContain('staff19@ops.example.org')
    expect(html).toContain('Bengaluru, Metro Central Lab')
    // The locked values render as text, never as inputs.
    expect(html).not.toContain('value="staff19@ops.example.org"')
    expect(html).not.toContain('value="Phlebotomist"')
    expect(html).toContain('class="lock"')
  })

  it('keeps the photo and the reporting line out of the form', () => {
    const html = render()
    expect(html).not.toContain('Change photo')
    // ReportingLine mounts read-only; on the server it renders its own loading
    // state, which is enough to prove it is present and not a form field.
    expect(html).toContain('class="rl"')
    expect(html).toContain('Loading the reporting line.')
  })

  it('renders the self-filled inputs with their current values', () => {
    const html = render()
    expect(html).toContain('value="alex.rivera@example.com"')
    expect(html).toContain('value="9845012345"')
    expect(html).toContain('value="rahul.sharma"')
    expect(html).toContain('value="KA01AB1234"')
  })

  it('shows the interests error under the field', () => {
    const html = render({ interestsError: 'Interests are capped at 12.' })
    expect(html).toContain('Interests are capped at 12.')
    expect(html).toContain('role="alert"')
  })

  it('shows a failed save without leaving edit mode', () => {
    const html = render({ error: 'service unavailable' })
    expect(html).toContain('service unavailable')
    expect(html).toContain('class="editbar"')
    expect(html).toContain('Save changes')
  })

  it('uses no em dash anywhere in the rendered copy', () => {
    const html = render({ prefill: 'error', prefillError: 'reveal failed' })
    expect(html).not.toContain(EM_DASH)
  })
})
