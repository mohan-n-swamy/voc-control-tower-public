// editHelpers.test.ts — pure-logic tests for the Phone Book edit modals (C11).
import { describe, expect, it } from 'vitest'

import type { PersonComposite, WorkHistoryItem } from '../../api/phonebook'
import type { EditDraft, VehicleDraft } from './editHelpers'
import {
  INTERESTS_MAX_ITEMS,
  PHOTO_MAX_BYTES,
  addInterest,
  collectDirtySections,
  dataUrlToBase64,
  draftFromComposite,
  editableRows,
  formatMiB,
  isoToMonthInput,
  monthInputToIso,
  photoFileError,
  pruneBlankRows,
  trimOrNull,
  validateEducationForm,
  validateWorkHistoryForm,
} from './editHelpers'

function whRow(id: number | null, overrides: Partial<WorkHistoryItem> = {}): WorkHistoryItem {
  return {
    id,
    is_NorthstarOps: false,
    title: 'Role',
    org_name: 'Org',
    area_of_work: null,
    reported_to: null,
    start_month: '2020-01-01',
    end_month: null,
    ...overrides,
  }
}

describe('trimOrNull', () => {
  it('trims to the bare value', () => {
    expect(trimOrNull('  x  ')).toBe('x')
  })
  it('whitespace-only → null', () => {
    expect(trimOrNull('   ')).toBeNull()
  })
})

describe('monthInputToIso', () => {
  it('month-input value → first-of-month wire date', () => {
    expect(monthInputToIso('2024-04')).toBe('2024-04-01')
  })
  it('empty → null', () => {
    expect(monthInputToIso('')).toBeNull()
  })
  it('non-month text → null (Safari renders type=month as text)', () => {
    expect(monthInputToIso('2024-4')).toBeNull()
  })
})

describe('isoToMonthInput', () => {
  it('wire date → month-input value', () => {
    expect(isoToMonthInput('2024-04-01')).toBe('2024-04')
  })
  it('timestamp → month-input value', () => {
    expect(isoToMonthInput('2021-08-02T00:00:00')).toBe('2021-08')
  })
  it('null → empty input', () => {
    expect(isoToMonthInput(null)).toBe('')
  })
})

describe('dataUrlToBase64', () => {
  it('strips the data-URL envelope', () => {
    expect(dataUrlToBase64('data:image/png;base64,AAAA')).toBe('AAAA')
  })
  it('non-base64 data URL → null', () => {
    expect(dataUrlToBase64('data:text/plain,hello')).toBeNull()
  })
  it('no comma → null', () => {
    expect(dataUrlToBase64('garbage')).toBeNull()
  })
  it('empty payload → null', () => {
    expect(dataUrlToBase64('data:image/png;base64,')).toBeNull()
  })
})

describe('photoFileError', () => {
  it('rejects non-JPEG/PNG types', () => {
    expect(photoFileError({ type: 'image/gif', size: 1024 })).toBe('Photo must be a JPEG or PNG.')
  })
  it('rejects files over 2 MiB with the size in the message', () => {
    expect(photoFileError({ type: 'image/jpeg', size: 3 * 1024 * 1024 })).toBe(
      'Photo is 3.0 MiB. The limit is 2 MiB.',
    )
  })
  it('accepts exactly 2 MiB', () => {
    expect(photoFileError({ type: 'image/png', size: PHOTO_MAX_BYTES })).toBeNull()
  })
  it('accepts a small jpeg', () => {
    expect(photoFileError({ type: 'image/jpeg', size: 200_000 })).toBeNull()
  })
})

describe('formatMiB', () => {
  it('whole MiB', () => {
    expect(formatMiB(3 * 1024 * 1024)).toBe('3.0 MiB')
  })
  it('fractional MiB', () => {
    expect(formatMiB(512 * 1024)).toBe('0.5 MiB')
  })
})

describe('addInterest', () => {
  it('adds the trimmed, whitespace-collapsed item', () => {
    expect(addInterest([], '  Trail   running ')).toEqual({ list: ['Trail running'] })
  })
  it('empty input → error', () => {
    expect(addInterest([], '   ')).toEqual({ error: 'Type an interest first.' })
  })
  it('over 40 chars → error', () => {
    expect(addInterest([], 'x'.repeat(41))).toEqual({
      error: 'Each interest is capped at 40 characters.',
    })
  })
  it('case-insensitive duplicate → error', () => {
    expect(addInterest(['Baking'], 'baking')).toEqual({ error: 'That interest is already added.' })
  })
  it('12-item cap → error', () => {
    const full = Array.from({ length: INTERESTS_MAX_ITEMS }, (_, index) => `interest ${index}`)
    expect(addInterest(full, 'one more')).toEqual({ error: 'Interests are capped at 12.' })
  })
})

describe('editableRows', () => {
  it('drops the synthetic spine row', () => {
    const spine = whRow(null, { source: 'spine', is_NorthstarOps: true })
    const db = whRow(7)
    expect(editableRows([spine, db])).toEqual([db])
  })
  it('keeps DB rows in server order', () => {
    const first = whRow(1)
    const second = whRow(2)
    expect(editableRows([first, second])).toEqual([first, second])
  })
})

describe('validateWorkHistoryForm', () => {
  const base = {
    is_NorthstarOps: true,
    title: 'Manager, Lab Operations',
    org_name: 'Northstar Operations',
    area_of_work: '',
    reported_to: '',
    start_month: '2021-08',
    end_month: '',
  }
  it('happy path builds the wire payload', () => {
    expect(validateWorkHistoryForm({ ...base, area_of_work: ' TAT ', end_month: '2024-03' })).toEqual({
      payload: {
        is_NorthstarOps: true,
        title: 'Manager, Lab Operations',
        org_name: 'Northstar Operations',
        area_of_work: 'TAT',
        reported_to: null,
        start_month: '2021-08-01',
        end_month: '2024-03-01',
      },
    })
  })
  it('missing title → error', () => {
    expect(validateWorkHistoryForm({ ...base, title: ' ' })).toEqual({ error: 'Title is required.' })
  })
  it('missing organisation → error', () => {
    expect(validateWorkHistoryForm({ ...base, org_name: '' })).toEqual({
      error: 'Organisation is required.',
    })
  })
  it('missing start month → error', () => {
    expect(validateWorkHistoryForm({ ...base, start_month: '' })).toEqual({
      error: 'Start month is required.',
    })
  })
  it('end before start → error', () => {
    expect(validateWorkHistoryForm({ ...base, end_month: '2020-01' })).toEqual({
      error: 'End month must be on or after the start month.',
    })
  })
  it('empty optionals → nulls, empty end month → current role', () => {
    expect(validateWorkHistoryForm(base)).toEqual({
      payload: {
        is_NorthstarOps: true,
        title: 'Manager, Lab Operations',
        org_name: 'Northstar Operations',
        area_of_work: null,
        reported_to: null,
        start_month: '2021-08-01',
        end_month: null,
      },
    })
  })
})

describe('validateEducationForm', () => {
  const base = { degree: 'MSc', institution: 'A University', start_year: '2013', end_year: '2015' }
  it('happy path builds the wire payload', () => {
    expect(validateEducationForm(base)).toEqual({
      payload: { degree: 'MSc', institution: 'A University', start_year: 2013, end_year: 2015 },
    })
  })
  it('missing degree → error', () => {
    expect(validateEducationForm({ ...base, degree: ' ' })).toEqual({ error: 'Degree is required.' })
  })
  it('missing institution → error', () => {
    expect(validateEducationForm({ ...base, institution: '' })).toEqual({
      error: 'Institution is required.',
    })
  })
  it('year out of range → error', () => {
    expect(validateEducationForm({ ...base, start_year: '1899' })).toEqual({
      error: 'Start year must be between 1900 and 2100.',
    })
  })
  it('end before start → error', () => {
    expect(validateEducationForm({ ...base, end_year: '2010' })).toEqual({
      error: 'End year must be on or after the start year.',
    })
  })
  it('empty years → nulls', () => {
    expect(validateEducationForm({ ...base, start_year: '', end_year: '' })).toEqual({
      payload: { degree: 'MSc', institution: 'A University', start_year: null, end_year: null },
    })
  })
})

// --------------------------------------------------------------------------- //
// Page-level edit mode (C18)                                                    //
// --------------------------------------------------------------------------- //

function vehicle(key: string, plate: string, kind = 'CAR'): VehicleDraft {
  return { key, plate, kind }
}

function baseDraft(overrides: Partial<EditDraft> = {}): EditDraft {
  return {
    profile: {
      interests: ['Baking'],
      personal_email: 'anita@example.com',
      mobile_display: '+91 98765 43210',
      slack_handle: 'anita',
      office_building: 'Prestige Tech Park',
      emergency_name: null,
      emergency_relation: null,
      emergency_phone: null,
    },
    vehicles: [vehicle('vehicle-1', 'KA 01 AB 1234')],
    work: [
      {
        key: 'work-9',
        id: 9,
        is_NorthstarOps: false,
        title: 'Analyst',
        org_name: 'Prior Labs',
        area_of_work: null,
        reported_to: null,
        start_month: '2018-06-01',
        end_month: '2020-05-01',
      },
    ],
    education: [
      {
        key: 'education-4',
        id: 4,
        degree: 'MSc',
        institution: 'A University',
        start_year: 2013,
        end_year: 2015,
      },
    ],
    ...overrides,
  }
}

function composite(overrides: Partial<PersonComposite> = {}): PersonComposite {
  return {
    person_id: 42,
    darwinbox_employee_id: 'OH0042',
    full_name: 'Anita Rao',
    handle: 'anita.rao',
    designation: 'Manager, Lab Operations',
    department: 'Lab',
    sub_function: 'Operations',
    office_city: 'Bengaluru',
    office_building: 'Prestige Tech Park',
    company_email: 'staff18@ops.example.org',
    personal_email: 'anita@example.com',
    mobile: '+91 98765 43210',
    date_of_joining: '2021-08-02',
    birthday_day_month: '04 March',
    work_anniversary_day_month: '02 August',
    years_at_org: 4,
    status: 'active',
    interests: ['Baking', 'Trail running'],
    emergency_set: true,
    photo_url: null,
    can_edit: true,
    work_history: [
      {
        id: null,
        source: 'spine',
        is_NorthstarOps: true,
        title: 'Manager, Lab Operations',
        org_name: 'Northstar Operations',
        area_of_work: null,
        reported_to: 'Ravi Kumar',
        start_month: '2021-08-01',
        end_month: null,
      },
      {
        id: 9,
        is_NorthstarOps: false,
        title: 'Analyst',
        org_name: 'Prior Labs',
        area_of_work: 'Quality',
        reported_to: null,
        start_month: '2018-06-01',
        end_month: '2020-05-01',
      },
    ],
    education: [
      { id: 4, degree: 'MSc', institution: 'A University', start_year: 2013, end_year: 2015 },
    ],
    slack_handle: 'anita',
    vehicles: [
      { id: 1, plate: 'KA 01 AB 1234', kind: 'CAR' },
      { id: 2, plate: 'KA 05 XY 7788', kind: 'TWO WHEELER' },
    ],
    badges: [],
    ...overrides,
  }
}

describe('pruneBlankRows', () => {
  it('prunes a blank trailing row', () => {
    const rows = [vehicle('vehicle-1', 'KA 01 AB 1234'), vehicle('vehicle-2', '')]
    expect(pruneBlankRows(rows, 'plate')).toEqual([rows[0]])
  })
  it('prunes a row whose leading field was cleared', () => {
    const rows = [vehicle('vehicle-1', '   '), vehicle('vehicle-2', 'KA 05 XY 7788')]
    expect(pruneBlankRows(rows, 'plate')).toEqual([rows[1]])
  })
  it('keeps a row whose non-leading field is blank', () => {
    const rows = [vehicle('vehicle-1', 'KA 01 AB 1234', '')]
    expect(pruneBlankRows(rows, 'plate')).toEqual(rows)
  })
  it('prunes education rows on the degree field', () => {
    const rows = [
      { key: 'education-1', id: 1, degree: 'MSc', institution: 'A University', start_year: null, end_year: null },
      { key: 'education-2', id: null, degree: '', institution: '', start_year: null, end_year: null },
    ]
    expect(pruneBlankRows(rows, 'degree')).toEqual([rows[0]])
  })
})

describe('collectDirtySections', () => {
  it('returns [] when nothing changed', () => {
    expect(collectDirtySections(baseDraft(), baseDraft())).toEqual([])
  })
  it('flags profile when an interest is added', () => {
    const original = baseDraft()
    const draft = baseDraft({
      profile: { ...original.profile, interests: ['Baking', 'Trail running'] },
    })
    expect(collectDirtySections(draft, original)).toEqual(['profile'])
  })
  it('flags profile when slack_handle goes null → value', () => {
    const original = baseDraft({ profile: { ...baseDraft().profile, slack_handle: null } })
    const draft = baseDraft()
    expect(collectDirtySections(draft, original)).toEqual(['profile'])
  })
  it('flags vehicles when a plate is edited', () => {
    const draft = baseDraft({ vehicles: [vehicle('vehicle-1', 'KA 01 AB 9999')] })
    expect(collectDirtySections(draft, baseDraft())).toEqual(['vehicles'])
  })
  it('flags vehicles when the kind is changed', () => {
    const draft = baseDraft({ vehicles: [vehicle('vehicle-1', 'KA 01 AB 1234', 'CAR, FAMILY')] })
    expect(collectDirtySections(draft, baseDraft())).toEqual(['vehicles'])
  })
  it('does NOT flag vehicles for an added-then-cleared row', () => {
    const draft = baseDraft({
      vehicles: [vehicle('vehicle-1', 'KA 01 AB 1234'), vehicle('vehicle-2', '', 'CAR')],
    })
    expect(collectDirtySections(draft, baseDraft())).toEqual([])
  })
  it('DOES flag vehicles when the user deleted all of them', () => {
    const draft = baseDraft({ vehicles: [] })
    expect(collectDirtySections(draft, baseDraft())).toEqual(['vehicles'])
  })
  it('does NOT flag vehicles when both sides are empty', () => {
    expect(collectDirtySections(baseDraft({ vehicles: [] }), baseDraft({ vehicles: [] }))).toEqual(
      [],
    )
  })
  it('does not flag an untouched section whose draft was never rendered', () => {
    const original = baseDraft()
    const draft = baseDraft({
      profile: { ...original.profile, office_building: 'Embassy Tech Village' },
    })
    expect(collectDirtySections(draft, original)).toEqual(['profile'])
  })
  it('flags work when a row is added', () => {
    const original = baseDraft()
    const draft = baseDraft({
      work: [
        ...original.work,
        {
          key: 'work-new',
          id: null,
          is_NorthstarOps: false,
          title: 'Trainee',
          org_name: 'Earlier Labs',
          area_of_work: null,
          reported_to: null,
          start_month: '2016-01-01',
          end_month: '2018-05-01',
        },
      ],
    })
    expect(collectDirtySections(draft, original)).toEqual(['work'])
  })
  it('flags education when a year changes', () => {
    const original = baseDraft()
    const draft = baseDraft({ education: [{ ...original.education[0], end_year: 2016 }] })
    expect(collectDirtySections(draft, original)).toEqual(['education'])
  })
  it('ignores client row keys', () => {
    const draft = baseDraft({ vehicles: [vehicle('vehicle-renamed', 'KA 01 AB 1234')] })
    expect(collectDirtySections(draft, baseDraft())).toEqual([])
  })
  it('returns sections in a stable order', () => {
    const original = baseDraft()
    const draft = baseDraft({
      profile: { ...original.profile, personal_email: 'anita.rao@example.com' },
      vehicles: [],
      education: [{ ...original.education[0], degree: 'MTech' }],
    })
    expect(collectDirtySections(draft, original)).toEqual(['profile', 'vehicles', 'education'])
  })
})

describe('draftFromComposite', () => {
  it('round-trips draftFromComposite → collectDirtySections as []', () => {
    const person = composite()
    expect(collectDirtySections(draftFromComposite(person), draftFromComposite(person))).toEqual([])
  })
  it('carries vehicles, slack handle and mobile into the draft', () => {
    const draft = draftFromComposite(composite())
    expect(draft.vehicles.map((row) => row.plate)).toEqual(['KA 01 AB 1234', 'KA 05 XY 7788'])
    expect(draft.profile.slack_handle).toBe('anita')
    expect(draft.profile.mobile_display).toBe('+91 98765 43210')
  })
  it('excludes the synthetic spine work-history row', () => {
    const draft = draftFromComposite(composite())
    expect(draft.work.map((row) => row.id)).toEqual([9])
  })
  it('starts the emergency trio null, since the composite never ships it', () => {
    const draft = draftFromComposite(composite())
    expect(draft.profile.emergency_name).toBeNull()
    expect(draft.profile.emergency_relation).toBeNull()
    expect(draft.profile.emergency_phone).toBeNull()
  })
  it('a person with no vehicles round-trips clean and is not a deliberate clear', () => {
    const person = composite({ vehicles: [] })
    expect(collectDirtySections(draftFromComposite(person), draftFromComposite(person))).toEqual([])
  })
  it('deleting every vehicle from a loaded composite is dirty', () => {
    const original = draftFromComposite(composite())
    expect(collectDirtySections({ ...original, vehicles: [] }, original)).toEqual(['vehicles'])
  })
})
