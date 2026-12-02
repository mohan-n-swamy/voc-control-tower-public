// editHelpers.ts — pure helpers for the Phone Book edit modals (spec 210 C11).
// No React, no fetch: everything here is unit-testable in isolation.
//
// The caps mirror the server's routes_write.py constants (lld.md §2 hard
// rules) so users get a loud local message before a 422 round-trip; the
// server remains the enforcer and re-checks every write.
import type {
  EducationWrite,
  PersonComposite,
  WorkHistoryItem,
  WorkHistoryWrite,
} from '../../api/phonebook'

export const TEXT_CAP = 200
export const INTERESTS_MAX_ITEMS = 12
export const INTEREST_ITEM_CAP = 40
export const ROW_CAP = 30
export const YEAR_MIN = 1900
export const YEAR_MAX = 2100
export const PHOTO_MAX_BYTES = 2 * 1024 * 1024
export const PHOTO_TYPES = ['image/jpeg', 'image/png'] as const

export function trimOrNull(value: string): string | null {
  const trimmed = value.trim()
  return trimmed ? trimmed : null
}

/** <input type="month"> value ('2024-04') → lld wire date ('2024-04-01').
 *  Null when the value is not a valid YYYY-MM (covers Safari, which renders
 *  type=month as a free-text input). */
export function monthInputToIso(value: string): string | null {
  return /^\d{4}-\d{2}$/.test(value) ? `${value}-01` : null
}

/** Wire date/timestamp → <input type="month"> value ('' when absent). */
export function isoToMonthInput(iso: string | null): string {
  if (!iso) return ''
  const match = /^(\d{4}-\d{2})/.exec(iso)
  return match ? match[1] : ''
}

/** FileReader data URL → raw base64 payload (null when not a base64 data URL). */
export function dataUrlToBase64(dataUrl: string): string | null {
  const comma = dataUrl.indexOf(',')
  if (comma < 0 || !dataUrl.slice(0, comma).endsWith(';base64')) return null
  const raw = dataUrl.slice(comma + 1)
  return raw.length > 0 ? raw : null
}

export function formatMiB(bytes: number): string {
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`
}

/** 2 MiB / JPEG-PNG precheck (mirrors src/lib/photo_store's server limits) —
 *  returns a loud message, or null when the file is uploadable. */
export function photoFileError(file: { type: string; size: number }): string | null {
  if (!(PHOTO_TYPES as readonly string[]).includes(file.type)) {
    return 'Photo must be a JPEG or PNG.'
  }
  if (file.size > PHOTO_MAX_BYTES) {
    return `Photo is ${formatMiB(file.size)}. The limit is 2 MiB.`
  }
  return null
}

/** Add one interest chip. Enforces the 12-item / 40-char server caps and
 *  case-insensitive dedupe. */
export function addInterest(list: string[], raw: string): { list: string[] } | { error: string } {
  const item = raw.trim().replace(/\s+/g, ' ')
  if (!item) return { error: 'Type an interest first.' }
  if (item.length > INTEREST_ITEM_CAP) {
    return { error: `Each interest is capped at ${INTEREST_ITEM_CAP} characters.` }
  }
  if (list.some((existing) => existing.toLowerCase() === item.toLowerCase())) {
    return { error: 'That interest is already added.' }
  }
  if (list.length >= INTERESTS_MAX_ITEMS) {
    return { error: `Interests are capped at ${INTERESTS_MAX_ITEMS}.` }
  }
  return { list: [...list, item] }
}

/** Rows the owner can edit/delete — DB rows only. The synthetic current-role
 *  row is server-derived spine data with no id (lld.md §2) and never editable. */
export function editableRows(items: WorkHistoryItem[]): WorkHistoryItem[] {
  return items.filter((item) => item.id !== null && item.source !== 'spine')
}

export interface WorkHistoryFormFields {
  is_NorthstarOps: boolean
  title: string
  org_name: string
  area_of_work: string
  reported_to: string
  /** <input type="month"> value ('YYYY-MM' or ''). */
  start_month: string
  /** '' = current role (wire end_month null). */
  end_month: string
}

export function validateWorkHistoryForm(
  fields: WorkHistoryFormFields,
): { payload: WorkHistoryWrite } | { error: string } {
  const title = fields.title.trim()
  const orgName = fields.org_name.trim()
  if (!title) return { error: 'Title is required.' }
  if (!orgName) return { error: 'Organisation is required.' }
  const start = monthInputToIso(fields.start_month)
  if (!start) return { error: 'Start month is required.' }
  const end = fields.end_month ? monthInputToIso(fields.end_month) : null
  if (fields.end_month && !end) return { error: 'End month is not a valid month.' }
  if (end && end < start) return { error: 'End month must be on or after the start month.' }
  return {
    payload: {
      is_NorthstarOps: fields.is_NorthstarOps,
      title,
      org_name: orgName,
      area_of_work: trimOrNull(fields.area_of_work),
      reported_to: trimOrNull(fields.reported_to),
      start_month: start,
      end_month: end,
    },
  }
}

export interface EducationFormFields {
  degree: string
  institution: string
  /** 4-digit year as typed ('' = not provided). */
  start_year: string
  end_year: string
}

export function validateEducationForm(
  fields: EducationFormFields,
): { payload: EducationWrite } | { error: string } {
  const degree = fields.degree.trim()
  const institution = fields.institution.trim()
  if (!degree) return { error: 'Degree is required.' }
  if (!institution) return { error: 'Institution is required.' }
  const parseYear = (value: string): number | null | 'bad' => {
    const trimmed = value.trim()
    if (!trimmed) return null
    if (!/^\d{4}$/.test(trimmed)) return 'bad'
    const year = Number(trimmed)
    return year < YEAR_MIN || year > YEAR_MAX ? 'bad' : year
  }
  const start = parseYear(fields.start_year)
  if (start === 'bad') return { error: `Start year must be between ${YEAR_MIN} and ${YEAR_MAX}.` }
  const end = parseYear(fields.end_year)
  if (end === 'bad') return { error: `End year must be between ${YEAR_MIN} and ${YEAR_MAX}.` }
  if (start !== null && end !== null && end < start) {
    return { error: 'End year must be on or after the start year.' }
  }
  return { payload: { degree, institution, start_year: start, end_year: end } }
}

// --------------------------------------------------------------------------- //
// Page-level edit mode (spec 213 C18) — draft shapes and the save-scoping rule. //
// design/pack/README.md §Edit mode.                                             //
// --------------------------------------------------------------------------- //

/** The employee-owned fields of the Information + Personal cards, as edited.
 *  `mobile_display` is the profile override of the spine mobile (composite
 *  field `mobile`); the emergency trio is only non-null once the owner has
 *  revealed or retyped it. */
export interface ProfileDraft {
  interests: string[]
  personal_email: string | null
  mobile_display: string | null
  slack_handle: string | null
  office_building: string | null
  emergency_name: string | null
  emergency_relation: string | null
  emergency_phone: string | null
}

/** One vehicle row. `key` is a client-side row identity for React only and is
 *  never compared or sent; PUT /{person_id}/vehicles is a full-list replace. */
export interface VehicleDraft {
  key: string
  plate: string
  kind: string
}

/** Mirrors WorkHistoryWrite, plus the server id (null on a row the user just
 *  added) and a client-only row key. */
export interface WorkDraft extends WorkHistoryWrite {
  key: string
  id: number | null
}

/** Mirrors EducationWrite, plus the server id and a client-only row key. */
export interface EducationDraft extends EducationWrite {
  key: string
  id: number | null
}

export interface EditDraft {
  profile: ProfileDraft
  vehicles: VehicleDraft[]
  work: WorkDraft[]
  education: EducationDraft[]
}

export type DirtySection = 'profile' | 'vehicles' | 'work' | 'education'

/** Stable save order, so the sequence of writes is deterministic. */
const SECTION_ORDER: DirtySection[] = ['profile', 'vehicles', 'work', 'education']

let rowKeySeq = 0

/** Fresh client-side row identity. Not an id, never sent to the server. */
export function newRowKey(prefix: string): string {
  rowKeySeq += 1
  return `${prefix}-${rowKeySeq}`
}

/** Drop rows whose leading field is blank.
 *
 * The pack: "Clearing the first value in a row (designation, degree, vehicle
 * number) removes that row on save." Also removes the trailing blank row that
 * "Add another ..." appends but the user never filled.
 */
export function pruneBlankRows<T>(rows: T[], leadingKey: keyof T): T[] {
  return rows.filter((row) => {
    const value = row[leadingKey]
    return typeof value === 'string' ? value.trim() !== '' : value != null
  })
}

function sameText(a: string | null, b: string | null): boolean {
  return (a === null ? '' : a.trim()) === (b === null ? '' : b.trim())
}

function sameInterests(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((item, index) => item.trim() === b[index].trim())
}

function profileChanged(draft: ProfileDraft, original: ProfileDraft): boolean {
  if (!sameInterests(draft.interests, original.interests)) return true
  const keys: (keyof ProfileDraft)[] = [
    'personal_email',
    'mobile_display',
    'slack_handle',
    'office_building',
    'emergency_name',
    'emergency_relation',
    'emergency_phone',
  ]
  return keys.some((key) => !sameText(draft[key] as string | null, original[key] as string | null))
}

function sameVehicles(draft: VehicleDraft[], original: VehicleDraft[]): boolean {
  return (
    draft.length === original.length &&
    draft.every(
      (row, index) =>
        sameText(row.plate, original[index].plate) && sameText(row.kind, original[index].kind),
    )
  )
}

function sameWork(draft: WorkDraft[], original: WorkDraft[]): boolean {
  return (
    draft.length === original.length &&
    draft.every((row, index) => {
      const other = original[index]
      return (
        row.id === other.id &&
        row.is_NorthstarOps === other.is_NorthstarOps &&
        sameText(row.title, other.title) &&
        sameText(row.org_name, other.org_name) &&
        sameText(row.area_of_work, other.area_of_work) &&
        sameText(row.reported_to, other.reported_to) &&
        sameText(row.start_month, other.start_month) &&
        sameText(row.end_month, other.end_month)
      )
    })
  )
}

function sameEducation(draft: EducationDraft[], original: EducationDraft[]): boolean {
  return (
    draft.length === original.length &&
    draft.every((row, index) => {
      const other = original[index]
      return (
        row.id === other.id &&
        sameText(row.degree, other.degree) &&
        sameText(row.institution, other.institution) &&
        row.start_year === other.start_year &&
        row.end_year === other.end_year
      )
    })
  )
}

/** Blank rows never reach the comparison: an "Add another ..." row the user
 *  left empty is not an edit. */
function prunedDraft(draft: EditDraft): EditDraft {
  return {
    profile: draft.profile,
    vehicles: pruneBlankRows(draft.vehicles, 'plate'),
    work: pruneBlankRows(draft.work, 'title'),
    education: pruneBlankRows(draft.education, 'degree'),
  }
}

/** Which sections actually changed, and are therefore safe to send.
 *
 * The pack (§Edit mode): "Save collects only the sections whose inputs are on
 * screen, never writes an empty list over existing data."
 *
 * This is the guard behind risks.md R21 — silent data loss on a colleague's own
 * profile. A naive save that PUTs every section would clear vehicles, work
 * history or education for anyone whose draft was initialised empty because
 * that section had not rendered yet.
 *
 * Comparing against `original` is what separates the two empty-list cases: a
 * list the user emptied is dirty and must be sent, a list that was empty all
 * along is not. Deep-compares by value; row keys never take part.
 */
export function collectDirtySections(draft: EditDraft, original: EditDraft): DirtySection[] {
  const left = prunedDraft(draft)
  const right = prunedDraft(original)
  const dirty: Record<DirtySection, boolean> = {
    profile: profileChanged(left.profile, right.profile),
    vehicles: !sameVehicles(left.vehicles, right.vehicles),
    work: !sameWork(left.work, right.work),
    education: !sameEducation(left.education, right.education),
  }
  return SECTION_ORDER.filter((section) => dirty[section])
}

/** Build a draft from the composite. The inverse of the save mapping, kept
 *  beside it so the two cannot drift.
 *
 *  The emergency trio is absent from the composite by design (only
 *  `emergency_set` ships), so it starts null; C19 fills it after a reveal.
 *  The synthetic spine work-history row is excluded — it is not editable.
 */
export function draftFromComposite(person: PersonComposite): EditDraft {
  return {
    profile: {
      interests: [...person.interests],
      personal_email: person.personal_email,
      mobile_display: person.mobile,
      slack_handle: person.slack_handle,
      office_building: person.office_building,
      emergency_name: null,
      emergency_relation: null,
      emergency_phone: null,
    },
    vehicles: person.vehicles.map((vehicle) => ({
      key: `vehicle-${vehicle.id}`,
      plate: vehicle.plate,
      kind: vehicle.kind,
    })),
    work: editableRows(person.work_history).map((row) => ({
      key: `work-${row.id}`,
      id: row.id,
      is_NorthstarOps: row.is_NorthstarOps,
      title: row.title,
      org_name: row.org_name,
      area_of_work: row.area_of_work,
      reported_to: row.reported_to,
      start_month: row.start_month,
      end_month: row.end_month,
    })),
    education: person.education.map((row) => ({
      key: `education-${row.id}`,
      id: row.id,
      degree: row.degree,
      institution: row.institution,
      start_year: row.start_year,
      end_year: row.end_year,
    })),
  }
}
