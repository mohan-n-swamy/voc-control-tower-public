/* eslint-disable react-refresh/only-export-components --
 * This repo's vitest runs in the NODE environment: no jsdom, no
 * @testing-library. A component's behaviour can only be tested through pure
 * seams it exports (runPrefill, runSave, performSave, profileBody,
 * validateEditDraft) plus react-dom/server for the markup. Splitting those
 * seams into a second file would put the emergency-wipe guard in a different
 * file from the effect that depends on it, which is precisely the coupling
 * that must stay visible in one place.
 */
// EditMode.tsx: ONE page-level edit mode for everything the owner owns
// (specs/213-phonebook-fidelity C19, design/pack/README.md §Edit mode).
//
// Replaces the four modal editors that shipped with spec 210. One entry point,
// one draft, one Save, one toast. No write route and no server gate moves with
// this file: only the interaction layer above them changed.
//
// ---------------------------------------------------------------------------
// THE EMERGENCY-WIPE GUARD: the highest-consequence code in this file
// ---------------------------------------------------------------------------
// PUT /{person_id}/profile is a FULL UPSERT. The emergency triple NEVER rides
// the composite (only `emergency_set: bool` does); the values travel solely
// through the audited POST /{person_id}/emergency/reveal.
//
// So an editor that opens with blank emergency fields and saves for ANY reason
// writes NULL over a colleague's real next-of-kin name and phone. Silently.
// Page-level edit mode makes that WORSE than the v1 modal, because the mode is
// now entered to change an interest, a vehicle or a work-history row, and the
// same Save writes the profile section.
//
// collectDirtySections does NOT protect against this: draft and original both
// read blank, so `profile` looks clean right up until an unrelated field in
// that section changes, at which point the whole section is PUT with blank
// emergency values.
//
// Hence, all four parts, ported verbatim in intent from the spec 210
// ProfileEditModal it replaces (its lines 96-105 and 127-143):
//   1. reveal-prefill on EVERY open, never conditioned on the composite's
//      `emergency_set` snapshot (it is refetched only after a fully successful
//      save, so a partially applied save plus Cancel leaves it stale-false on
//      a person who now has a stored contact),
//   2. seed BOTH draft and original, so an untouched prefilled value reads as
//      clean rather than as a change,
//   3. Save disabled PAGE-WIDE until the prefill resolves,
//   4. on failure Save stays disabled, the reason is stated, and a retry is
//      offered. Other sections do not save around it: they share one Save.
// The reveal here is by the owner or a break-glass account, which is exactly
// the branch the server does NOT access-log, so the prefill adds no audit
// noise. That is a property of the existing gate, not something re-implemented.
//
// Testing seam: this repo's vitest runs in the NODE environment (no jsdom, no
// @testing-library), so behaviour lives in exported pure functions
// (runPrefill / runSave / performSave / profileBody / validateEditDraft) and
// the markup in `EditModeView`, mirroring ReportingLine.tsx.
import { useCallback, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'

import {
  addEducation,
  addWorkHistory,
  deleteEducation,
  deleteWorkHistory,
  getAlumni,
  putProfile,
  putVehicles,
  revealEmergency,
  searchPeople,
  updateEducation,
  updateWorkHistory,
} from '../../api/phonebook'
import type {
  AlumniRow,
  EducationItem,
  EducationWrite,
  EmergencyReveal,
  PersonComposite,
  ProfileUpdate,
  SearchRow,
  VehiclesResponse,
  WorkHistoryItem,
  WorkHistoryWrite,
} from '../../api/phonebook'
import { BadgeCard } from './BadgeCard'
import { ReportingLine } from './ReportingLine'
import { useToast } from './Toast'
import {
  INTEREST_ITEM_CAP,
  INTERESTS_MAX_ITEMS,
  ROW_CAP,
  TEXT_CAP,
  YEAR_MAX,
  YEAR_MIN,
  addInterest,
  collectDirtySections,
  draftFromComposite,
  isoToMonthInput,
  monthInputToIso,
  newRowKey,
  pruneBlankRows,
  trimOrNull,
  validateEducationForm,
  validateWorkHistoryForm,
} from './editHelpers'
import type {
  DirtySection,
  EditDraft,
  EducationDraft,
  EducationFormFields,
  ProfileDraft,
  VehicleDraft,
  WorkDraft,
  WorkHistoryFormFields,
} from './editHelpers'
import { SEARCH_MIN_CHARS, VEHICLE_KINDS, fmtDateLong } from './phonebookHelpers'

function errMessage(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

/** Shared dialog chrome: overlay + card + Escape-to-close.
 *
 *  Moved here verbatim from the spec 210 modal file when that file was
 *  deleted. The page-level edit mode has no dialogs of its own, but the
 *  photo upload still does:
 *  the photo is a file picker, not a field, and the pack keeps it as its own
 *  drop-target interaction. This is the one piece of that file which outlives
 *  it, so it lives beside the component that replaced the rest. */
export function PbModal({
  title,
  onClose,
  children,
}: {
  title: string
  onClose: () => void
  children: ReactNode
}): JSX.Element {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  return (
    <div className="modal-ovl" role="presentation">
      <div className="modal" role="dialog" aria-modal="true" aria-label={title}>
        <div className="m-head">
          <h2>{title}</h2>
          <button type="button" className="ghost" onClick={onClose}>Close</button>
        </div>
        {children}
      </div>
    </div>
  )
}

// --------------------------------------------------------------------------- //
// Pure seams                                                                    //
// --------------------------------------------------------------------------- //

export type PrefillState = 'loading' | 'ready' | 'error'

// specs/213 write caps, mirroring src/services/people_api/routes_write.py:49-51.
// editHelpers.ts states the contract these follow: the client warns loudly
// before a 422 round-trip, the server stays the enforcer. Without a mirror the
// vehicles PUT 422s mid-sequence and the work + education edits made in the
// same Save are never sent.
/** routes_write.py SLACK_CAP. */
export const SLACK_CAP = 40
/** routes_write.py PLATE_CAP. */
export const PLATE_CAP = 16
/** routes_write.py VEHICLES_MAX_ROWS. */
export const VEHICLES_MAX_ROWS = 6

/** The manager select's free-text sentinel (pack §Edit mode). */
export const MGR_OUTSIDE = '__outside'
/** The manager select's "Not applicable" sentinel. */
export const MGR_NA = '__na'

/** Year text buffers, keyed by education row key. The draft holds parsed
 *  numbers; the buffer holds exactly what the user typed, so '20' is caught by
 *  validateEducationForm instead of silently becoming null. */
export type YearBuffer = Record<string, { start: string; end: string }>

/** Every write this mode can issue, injectable so tests never touch fetch. */
export interface EditApi {
  putProfile(personId: number, body: ProfileUpdate): Promise<void>
  putVehicles(personId: number, body: { vehicles: { plate: string; kind: string }[] }): Promise<VehiclesResponse>
  addWorkHistory(personId: number, body: WorkHistoryWrite): Promise<WorkHistoryItem>
  updateWorkHistory(personId: number, itemId: number, body: WorkHistoryWrite): Promise<WorkHistoryItem>
  deleteWorkHistory(personId: number, itemId: number): Promise<void>
  addEducation(personId: number, body: EducationWrite): Promise<EducationItem>
  updateEducation(personId: number, itemId: number, body: EducationWrite): Promise<EducationItem>
  deleteEducation(personId: number, itemId: number): Promise<void>
}

export const LIVE_EDIT_API: EditApi = {
  putProfile: (personId, body) => putProfile(personId, body),
  putVehicles: (personId, body) => putVehicles(personId, body),
  addWorkHistory: (personId, body) => addWorkHistory(personId, body),
  updateWorkHistory: (personId, itemId, body) => updateWorkHistory(personId, itemId, body),
  deleteWorkHistory: (personId, itemId) => deleteWorkHistory(personId, itemId),
  addEducation: (personId, body) => addEducation(personId, body),
  updateEducation: (personId, itemId, body) => updateEducation(personId, itemId, body),
  deleteEducation: (personId, itemId) => deleteEducation(personId, itemId),
}

/** Save is a PAGE-WIDE gate: no section saves while the emergency prefill is
 *  unresolved, because every section shares one Save button. */
export function canSave(prefill: PrefillState, saving: boolean): boolean {
  return prefill === 'ready' && !saving
}

/** Interests are edited as one comma separated list (pack §Edit mode). Folding
 *  through addInterest keeps every server cap the modal enforced: 12 items,
 *  40 characters each, case-insensitive dedupe. */
export function parseInterests(text: string): { list: string[] } | { error: string } {
  let list: string[] = []
  for (const raw of text.split(',')) {
    if (!raw.trim()) continue
    const next = addInterest(list, raw)
    if ('error' in next) return next
    list = next.list
  }
  return { list }
}

export function interestsToText(list: string[]): string {
  return list.join(', ')
}

/** This mode round-trips interests through ONE comma separated field, but the
 *  spec 210 chip modal allowed a stored interest to contain a comma
 *  ("Cooking, baking" is a single row for anyone who typed it that way, and
 *  spec 213 migrated no data). Touching the field would re-split it into two.
 *  Fold commas to a space at seed time so the text box and the draft can never
 *  disagree. */
export function normalizeInterest(item: string): string {
  return item.replace(/,/g, ' ').replace(/\s+/g, ' ').trim()
}

/** The draft as this mode seeds it: draftFromComposite plus the comma fold
 *  above. Used for `draft`, `original` AND the interests text box, because if
 *  those three disagree the profile opens phantom-dirty and saves unrequested. */
export function seedDraft(person: PersonComposite): EditDraft {
  const base = draftFromComposite(person)
  return {
    ...base,
    profile: { ...base.profile, interests: base.profile.interests.map(normalizeInterest) },
  }
}

/** The draft's profile section as the PUT body. Every column the full upsert
 *  writes is present, including the ones this mode does not render as inputs:
 *  office_building stays locked in the UI (it reads from HR on the card), and
 *  mobile_display is the resolved mobile the user saw. Both round-trip so the
 *  upsert cannot blank them. */
export function profileBody(profile: ProfileDraft): ProfileUpdate {
  const text = (value: string | null): string | null => trimOrNull(value ?? '')
  return {
    interests: profile.interests,
    personal_email: text(profile.personal_email),
    mobile_display: text(profile.mobile_display),
    office_building: text(profile.office_building),
    // Stored WITHOUT a leading '@'; the read card renders the '@'.
    slack_handle: text((profile.slack_handle ?? '').replace(/^@+/, '')),
    emergency_name: text(profile.emergency_name),
    emergency_relation: text(profile.emergency_relation),
    emergency_phone: text(profile.emergency_phone),
  }
}

export function workFormOf(row: WorkDraft): WorkHistoryFormFields {
  return {
    is_NorthstarOps: row.is_NorthstarOps,
    title: row.title,
    org_name: row.org_name,
    area_of_work: row.area_of_work ?? '',
    reported_to: row.reported_to ?? '',
    start_month: isoToMonthInput(row.start_month || null),
    end_month: isoToMonthInput(row.end_month),
  }
}

export function eduFormOf(row: EducationDraft, years?: { start: string; end: string }): EducationFormFields {
  return {
    degree: row.degree,
    institution: row.institution,
    start_year: years ? years.start : row.start_year != null ? String(row.start_year) : '',
    end_year: years ? years.end : row.end_year != null ? String(row.end_year) : '',
  }
}

export function yearBufferOf(rows: EducationDraft[]): YearBuffer {
  const buffer: YearBuffer = {}
  for (const row of rows) {
    buffer[row.key] = {
      start: row.start_year != null ? String(row.start_year) : '',
      end: row.end_year != null ? String(row.end_year) : '',
    }
  }
  return buffer
}

/** Every validation rule the deleted modals enforced, in one pass, before any
 *  request leaves the browser. Returns the first message, or null when the
 *  whole draft is sendable. */
export function validateEditDraft(
  draft: EditDraft,
  years: YearBuffer,
  interestsError: string | null,
): string | null {
  if (interestsError) return interestsError
  // The three specs/213 server caps, checked on the values that actually go on
  // the wire (profileBody strips a leading '@'; runSave trims the plate).
  // maxLength on the inputs is not enough: a paste-then-mutate path can exceed
  // it, and vehicles sit SECOND in the save order, so a 422 there silently
  // discards the work-history and education edits made in the same Save.
  const slack = (draft.profile.slack_handle ?? '').replace(/^@+/, '').trim()
  if (slack.length > SLACK_CAP) return `Slack handle is capped at ${SLACK_CAP} characters.`
  const vehicles = pruneBlankRows(draft.vehicles, 'plate')
  if (vehicles.length > VEHICLES_MAX_ROWS) {
    return `Vehicles are capped at ${VEHICLES_MAX_ROWS}. Clear a number to add another.`
  }
  for (const row of vehicles) {
    if (row.plate.trim().length > PLATE_CAP) {
      return `A vehicle number is capped at ${PLATE_CAP} characters.`
    }
  }
  const work = pruneBlankRows(draft.work, 'title')
  if (work.length > ROW_CAP) return `Work history is capped at ${ROW_CAP} rows. Delete one to add another.`
  for (const row of work) {
    const result = validateWorkHistoryForm(workFormOf(row))
    if ('error' in result) return result.error
  }
  const education = pruneBlankRows(draft.education, 'degree')
  if (education.length > ROW_CAP) return `Education is capped at ${ROW_CAP} rows. Delete one to add another.`
  for (const row of education) {
    const result = validateEducationForm(eduFormOf(row, years[row.key]))
    if ('error' in result) return result.error
  }
  return null
}

/** Part 1 + 2 of the emergency guard, lifted out of the effect so it can be
 *  tested without a DOM. Resolves to what happened, and calls back with the
 *  values the caller must seed into BOTH draft and original. */
export async function runPrefill(
  personId: number,
  reveal: (personId: number) => Promise<EmergencyReveal>,
  handlers: {
    onSeed(seeded: Pick<ProfileDraft, 'emergency_name' | 'emergency_relation' | 'emergency_phone'>): void
    onError(message: string): void
  },
): Promise<'ready' | 'error'> {
  // The reveal ALWAYS runs. It used to be skipped when the composite said
  // `emergency_set: false`, but that composite is a snapshot refetched only
  // after a fully successful save: a partially applied save followed by Cancel
  // leaves it stale-false on a person who now HAS a stored contact, and the
  // blank fields then NULL it on the next profile-dirty save. Asking the
  // server every time fails closed. A person with nothing stored gets nulls
  // back, which seed as a no-op, and the owner / break-glass branch this call
  // takes is the one the server does not access-log.
  try {
    const info = await reveal(personId)
    handlers.onSeed({
      emergency_name: info.emergency_name ?? null,
      emergency_relation: info.emergency_relation ?? null,
      emergency_phone: info.emergency_phone ?? null,
    })
    return 'ready'
  } catch (e) {
    handlers.onError(errMessage(e))
    return 'error'
  }
}

function workChanged(a: WorkDraft, b: WorkDraft): boolean {
  return (
    a.is_NorthstarOps !== b.is_NorthstarOps ||
    a.title !== b.title ||
    a.org_name !== b.org_name ||
    (a.area_of_work ?? '') !== (b.area_of_work ?? '') ||
    (a.reported_to ?? '') !== (b.reported_to ?? '') ||
    a.start_month !== b.start_month ||
    (a.end_month ?? '') !== (b.end_month ?? '')
  )
}

function eduChanged(a: EducationDraft, b: EducationDraft): boolean {
  return (
    a.degree !== b.degree ||
    a.institution !== b.institution ||
    a.start_year !== b.start_year ||
    a.end_year !== b.end_year
  )
}

/** A 404 on DELETE means a previous, partially applied save already removed
 *  that row. Retrying Save must converge, not brick: without this the second
 *  Save after any mid-sequence failure aborts on the re-issued DELETE and the
 *  user can never save again (risks.md R23). */
async function deleteIdempotent(run: () => Promise<void>): Promise<void> {
  try {
    await run()
  } catch (e) {
    if ((e as { status?: number })?.status !== 404) throw e
  }
}

/** The save sequence. Deterministic, driven entirely by collectDirtySections:
 *  a section the user never changed is never written, so page-level edit mode
 *  cannot clear a list that was only ever read (risks.md R21). */
export async function runSave(
  personId: number,
  draft: EditDraft,
  original: EditDraft,
  api: EditApi,
): Promise<DirtySection[]> {
  const dirty = collectDirtySections(draft, original)
  for (const section of dirty) {
    if (section === 'profile') {
      await api.putProfile(personId, profileBody(draft.profile))
    }
    if (section === 'vehicles') {
      const rows = pruneBlankRows(draft.vehicles, 'plate')
      await api.putVehicles(personId, {
        vehicles: rows.map((row) => ({ plate: row.plate.trim().toUpperCase(), kind: row.kind })),
      })
    }
    if (section === 'work') {
      const before = pruneBlankRows(original.work, 'title')
      const after = pruneBlankRows(draft.work, 'title')
      const kept = new Set(after.map((row) => row.id).filter((id): id is number => id !== null))
      for (const row of before) {
        if (row.id !== null && !kept.has(row.id)) {
          const itemId = row.id
          await deleteIdempotent(() => api.deleteWorkHistory(personId, itemId))
        }
      }
      for (const row of after) {
        const validated = validateWorkHistoryForm(workFormOf(row))
        if ('error' in validated) throw new Error(validated.error)
        if (row.id === null) {
          const created = await api.addWorkHistory(personId, validated.payload)
          // Keep the server id on the live draft row, so a retry after a later
          // failure updates this row instead of adding a duplicate.
          if (created?.id != null) row.id = created.id
          continue
        }
        const previous = before.find((other) => other.id === row.id)
        if (!previous || workChanged(row, previous)) {
          await api.updateWorkHistory(personId, row.id, validated.payload)
        }
      }
    }
    if (section === 'education') {
      const before = pruneBlankRows(original.education, 'degree')
      const after = pruneBlankRows(draft.education, 'degree')
      const kept = new Set(after.map((row) => row.id).filter((id): id is number => id !== null))
      for (const row of before) {
        if (row.id !== null && !kept.has(row.id)) {
          const itemId = row.id
          await deleteIdempotent(() => api.deleteEducation(personId, itemId))
        }
      }
      for (const row of after) {
        const validated = validateEducationForm(eduFormOf(row))
        if ('error' in validated) throw new Error(validated.error)
        if (row.id === null) {
          const created = await api.addEducation(personId, validated.payload)
          // Same as work history: a retry must update, not re-add.
          if (created?.id != null) row.id = created.id
          continue
        }
        const previous = before.find((other) => other.id === row.id)
        if (!previous || eduChanged(row, previous)) {
          await api.updateEducation(personId, row.id, validated.payload)
        }
      }
    }
  }
  return dirty
}

/** Save with its failure contract: a transient 500 must leave the user in edit
 *  mode with every keystroke intact (risks.md R23). Nothing here touches the
 *  draft, which is why that property holds. */
export async function performSave(args: {
  personId: number
  draft: EditDraft
  original: EditDraft
  api: EditApi
  setSaving(next: boolean): void
  setError(message: string | null): void
  onSaved(dirty: DirtySection[]): void
}): Promise<void> {
  args.setSaving(true)
  args.setError(null)
  try {
    const dirty = await runSave(args.personId, args.draft, args.original, args.api)
    args.onSaved(dirty)
  } catch (e) {
    args.setError(errMessage(e))
  } finally {
    args.setSaving(false)
  }
}

export interface ManagerOptions {
  current: SearchRow[]
  alumni: AlumniRow[]
}

export const NO_MANAGER_OPTIONS: ManagerOptions = { current: [], alumni: [] }

/** Alumni label per the pack: "Name, role, left YYYY". */
export function alumniLabel(row: AlumniRow): string {
  const parts = [row.full_name]
  if (row.designation) parts.push(row.designation)
  if (row.left_year != null) parts.push(`left ${row.left_year}`)
  return parts.join(', ')
}

export function currentLabel(row: SearchRow): string {
  return row.designation ? `${row.full_name}, ${row.designation}` : row.full_name
}

/** True when the saved manager name is not one this select can offer, so the
 *  free-text input is the honest control for it. */
export function managerIsOutside(name: string | null, options: ManagerOptions): boolean {
  const value = (name ?? '').trim()
  if (!value) return false
  if (options.current.some((row) => row.full_name === value)) return false
  if (options.alumni.some((row) => row.full_name === value)) return false
  return true
}

export function managerSelectValue(name: string | null, options: ManagerOptions): string {
  const value = (name ?? '').trim()
  if (!value) return MGR_NA
  return managerIsOutside(value, options) ? MGR_OUTSIDE : value
}

export async function loadManagerOptions(
  q: string,
  api: { search(q: string): Promise<{ results: SearchRow[] }>; alumni(q: string): Promise<{ results: AlumniRow[] }> },
): Promise<ManagerOptions> {
  const query = q.trim()
  if (query.length < SEARCH_MIN_CHARS) return NO_MANAGER_OPTIONS
  const [current, alumni] = await Promise.all([api.search(query), api.alumni(query)])
  return {
    current: [...current.results].sort((a, b) => a.full_name.localeCompare(b.full_name)),
    alumni: alumni.results,
  }
}

// --------------------------------------------------------------------------- //
// View                                                                          //
// --------------------------------------------------------------------------- //

export interface EditModeHandlers {
  onProfile(patch: Partial<ProfileDraft>): void
  onInterests(text: string): void
  onVehicle(key: string, patch: Partial<VehicleDraft>): void
  onAddVehicle(): void
  onWork(key: string, patch: Partial<WorkDraft>): void
  onAddWork(): void
  onEducation(key: string, patch: Partial<EducationDraft>): void
  onEduYear(key: string, which: 'start' | 'end', text: string): void
  onAddEducation(): void
  onManagerQuery(key: string, q: string): void
  onSave(): void
  onCancel(): void
  onRetryPrefill(): void
  onFocused(): void
}

export interface EditModeViewProps {
  person: PersonComposite
  draft: EditDraft
  interestsText: string
  interestsError: string | null
  years: YearBuffer
  prefill: PrefillState
  prefillError: string | null
  saving: boolean
  error: string | null
  managerRow: string | null
  managerQuery: string
  managerOptions: ManagerOptions
  managerLoading: boolean
  focusKey: string | null
  handlers: EditModeHandlers
}

function LockIcon(): JSX.Element {
  return (
    <svg className="lock" viewBox="0 0 24 24" fill="none" strokeWidth="2" aria-hidden="true">
      <rect x="4" y="10" width="16" height="11" rx="2"></rect>
      <path d="M8 10V7a4 4 0 018 0v3"></path>
    </svg>
  )
}

export function EditModeView(props: EditModeViewProps): JSX.Element {
  const { person, draft, handlers, prefill } = props
  const ready = prefill === 'ready'
  const savable = canSave(prefill, props.saving)
  const office = [person.office_city, person.office_building].filter(Boolean).join(', ') || 'Not available'

  const focusRef = (key: string) => (element: HTMLInputElement | null) => {
    if (element && props.focusKey === key) {
      element.focus()
      handlers.onFocused()
    }
  }

  const managerFor = (key: string): ManagerOptions =>
    props.managerRow === key ? props.managerOptions : NO_MANAGER_OPTIONS

  return (
    <div className="wrap grid editing">
      <aside className="rail">
        {/* Photo stays read-only here: it is a file picker with its own modal,
            not a field of this form. */}
        <BadgeCard person={person} />
        <section className="card">
          <div className="sec-head"><h2 className="h-sm">Personal</h2></div>
          <div className="pad tight">
            <label className="erow">
              <span className="k">Interests, separated by commas</span>
              <input
                type="text"
                value={props.interestsText}
                onChange={(event) => handlers.onInterests(event.target.value)}
                aria-label="Interests, separated by commas"
                disabled={!ready}
              />
            </label>
            <p className="hint">
              Up to {INTERESTS_MAX_ITEMS} interests, {INTEREST_ITEM_CAP} characters each.
            </p>
            {props.interestsError && <p className="pb-err" role="alert">{props.interestsError}</p>}
            {person.birthday_day_month && (
              <div className="field">
                <div className="k">Birthday <LockIcon /></div>
                <div className="v">{person.birthday_day_month}</div>
              </div>
            )}
          </div>
        </section>
      </aside>

      <main className="main">
        <div className="viewnote">
          <span>You are editing your own profile.</span>
          <span className="vnact">
            <button type="button" className="ghost" onClick={handlers.onCancel} disabled={props.saving}>
              Close without saving
            </button>
          </span>
        </div>

        <div className="editbar">
          <span className="ebtitle">Editing your profile</span>
          <span className="ebnote">Locked fields stay locked.</span>
          <span className="ebact">
            <button
              type="button"
              className="ghost primary"
              onClick={handlers.onSave}
              disabled={!savable}
            >
              {props.saving ? 'Saving' : 'Save changes'}
            </button>
            <button type="button" className="ghost" onClick={handlers.onCancel} disabled={props.saving}>
              Cancel
            </button>
          </span>
        </div>

        {prefill === 'loading' && (
          <p className="pb-empty" role="status">Loading your saved emergency contact.</p>
        )}
        {prefill === 'error' && (
          <div className="card pad">
            <p className="pb-err" role="alert">
              Could not load the saved emergency contact - {props.prefillError}. Editing is
              blocked so a save cannot wipe it.
            </p>
            <button type="button" className="ghost" onClick={handlers.onRetryPrefill}>Retry</button>
          </div>
        )}
        {props.error && <p className="pb-err" role="alert">{props.error}</p>}

        <section className="card">
          <div className="sec-head"><h2>Information</h2></div>
          <div className="fields">
            <div className="field">
              <div className="k">Designation <LockIcon /></div>
              <div className="v">{person.designation ?? 'Not available'}</div>
            </div>
            <div className="field">
              <div className="k">Official email <LockIcon /></div>
              <div className="v">{person.company_email ?? 'Not available'}</div>
            </div>
            <div className="field">
              <div className="k">Office and desk <LockIcon /></div>
              <div className="v">{office}</div>
            </div>
            <div className="field">
              <div className="k">Date of joining <LockIcon /></div>
              <div className="v">{fmtDateLong(person.date_of_joining)}</div>
            </div>
          </div>
          <div className="split">
            <div className="eform">
              <label className="erow">
                <span className="k">Personal email</span>
                <input
                  type="email"
                  value={draft.profile.personal_email ?? ''}
                  maxLength={TEXT_CAP}
                  disabled={!ready}
                  onChange={(event) => handlers.onProfile({ personal_email: event.target.value })}
                />
              </label>
              <label className="erow">
                <span className="k">Mobile</span>
                <input
                  type="tel"
                  value={draft.profile.mobile_display ?? ''}
                  maxLength={TEXT_CAP}
                  disabled={!ready}
                  onChange={(event) => handlers.onProfile({ mobile_display: event.target.value })}
                />
              </label>
              <label className="erow">
                <span className="k">Slack handle</span>
                <input
                  type="text"
                  value={draft.profile.slack_handle ?? ''}
                  maxLength={SLACK_CAP}
                  disabled={!ready}
                  onChange={(event) => handlers.onProfile({ slack_handle: event.target.value })}
                />
                <span className="hint">Without the at sign. The profile page adds it.</span>
              </label>

              <p className="sec-sub">Emergency contact</p>
              <label className="erow">
                <span className="k">Name</span>
                <input
                  type="text"
                  value={draft.profile.emergency_name ?? ''}
                  maxLength={TEXT_CAP}
                  disabled={!ready}
                  onChange={(event) => handlers.onProfile({ emergency_name: event.target.value })}
                />
              </label>
              <label className="erow">
                <span className="k">Relation</span>
                <input
                  type="text"
                  value={draft.profile.emergency_relation ?? ''}
                  maxLength={TEXT_CAP}
                  disabled={!ready}
                  onChange={(event) => handlers.onProfile({ emergency_relation: event.target.value })}
                />
              </label>
              <label className="erow">
                <span className="k">Phone</span>
                <input
                  type="tel"
                  value={draft.profile.emergency_phone ?? ''}
                  maxLength={TEXT_CAP}
                  disabled={!ready}
                  onChange={(event) => handlers.onProfile({ emergency_phone: event.target.value })}
                />
              </label>

              <div className="erow">
                <span className="k">Vehicles, number and type. Clear a number to remove it</span>
                <div className="vrows rowset">
                  {draft.vehicles.map((row, index) => (
                    <div className="vrow" key={row.key}>
                      <input
                        type="text"
                        value={row.plate}
                        maxLength={PLATE_CAP}
                        disabled={!ready}
                        ref={focusRef(row.key)}
                        aria-label={`Vehicle number ${index + 1}`}
                        onChange={(event) => handlers.onVehicle(row.key, { plate: event.target.value })}
                      />
                      <select
                        value={row.kind}
                        disabled={!ready}
                        aria-label={`Vehicle type ${index + 1}`}
                        onChange={(event) => handlers.onVehicle(row.key, { kind: event.target.value })}
                      >
                        {VEHICLE_KINDS.map((kind) => (
                          <option key={kind} value={kind}>{kind}</option>
                        ))}
                      </select>
                    </div>
                  ))}
                </div>
                {pruneBlankRows(draft.vehicles, 'plate').length >= VEHICLES_MAX_ROWS ? (
                  <p className="pb-err" role="alert">
                    Vehicles are capped at {VEHICLES_MAX_ROWS}. Clear a number to add another.
                  </p>
                ) : (
                  <button
                    type="button"
                    className="ghost addmore"
                    disabled={!ready}
                    onClick={handlers.onAddVehicle}
                  >
                    Add another vehicle
                  </button>
                )}
              </div>
            </div>
          </div>
          <div className="legend">
            <span><i className="lk"></i>Locked, comes from the HR system</span>
            <span><i className="sf"></i>Self filled, the owner can edit</span>
          </div>
        </section>

        {/* Read-only while editing: the reporting line comes from HR. */}
        <ReportingLine personId={person.person_id} />

        <section className="card">
          <div className="sec-head"><h2>Work history</h2></div>
          <div className="eform">
            <p className="hint">
              The current NorthstarOps role comes from HR and is not edited here.
            </p>
            <div className="rowset">
              {draft.work.map((row, index) => {
                const options = managerFor(row.key)
                const outside = managerIsOutside(row.reported_to, options)
                return (
                  <div className="erow rblock" key={row.key}>
                    <div className="vrow">
                      <input
                        type="text"
                        value={row.title}
                        maxLength={TEXT_CAP}
                        disabled={!ready}
                        ref={focusRef(row.key)}
                        aria-label={`Designation ${index + 1}`}
                        onChange={(event) => handlers.onWork(row.key, { title: event.target.value })}
                      />
                      <select
                        value={row.is_NorthstarOps ? '1' : '0'}
                        disabled={!ready}
                        aria-label={`Where this role was ${index + 1}`}
                        onChange={(event) =>
                          handlers.onWork(row.key, { is_NorthstarOps: event.target.value === '1' })
                        }
                      >
                        <option value="1">At NorthstarOps</option>
                        <option value="0">Before NorthstarOps</option>
                      </select>
                    </div>
                    <div className="vrow">
                      <input
                        type="text"
                        value={row.org_name}
                        maxLength={TEXT_CAP}
                        disabled={!ready}
                        aria-label={`Team or company ${index + 1}`}
                        onChange={(event) => handlers.onWork(row.key, { org_name: event.target.value })}
                      />
                      <input
                        type="month"
                        value={isoToMonthInput(row.start_month || null)}
                        disabled={!ready}
                        aria-label={`Start month ${index + 1}`}
                        onChange={(event) =>
                          handlers.onWork(row.key, { start_month: monthInputToIso(event.target.value) ?? '' })
                        }
                      />
                    </div>
                    <div className="vrow">
                      <input
                        type="text"
                        value={row.area_of_work ?? ''}
                        maxLength={TEXT_CAP}
                        disabled={!ready}
                        aria-label={`Area of work ${index + 1}`}
                        onChange={(event) => handlers.onWork(row.key, { area_of_work: event.target.value })}
                      />
                      <input
                        type="month"
                        value={isoToMonthInput(row.end_month)}
                        disabled={!ready}
                        aria-label={`End month ${index + 1}`}
                        onChange={(event) =>
                          handlers.onWork(row.key, { end_month: monthInputToIso(event.target.value) })
                        }
                      />
                    </div>
                    <div className="vrow">
                      <input
                        type="text"
                        className="mgrother"
                        value={props.managerRow === row.key ? props.managerQuery : ''}
                        disabled={!ready}
                        placeholder="Type at least three letters"
                        aria-label={`Find the reporting manager for role ${index + 1}`}
                        onChange={(event) => handlers.onManagerQuery(row.key, event.target.value)}
                      />
                      <select
                        value={managerSelectValue(row.reported_to, options)}
                        disabled={!ready}
                        aria-label={`Reporting manager ${index + 1}`}
                        onChange={(event) => {
                          const value = event.target.value
                          if (value === MGR_NA) {
                            handlers.onWork(row.key, { reported_to: null })
                            return
                          }
                          if (value === MGR_OUTSIDE) {
                            handlers.onWork(row.key, { reported_to: row.reported_to ?? ' ' })
                            return
                          }
                          handlers.onWork(row.key, { reported_to: value })
                        }}
                      >
                        <optgroup label="At NorthstarOps now">
                          {options.current.map((option) => (
                            <option key={option.person_id} value={option.full_name}>
                              {currentLabel(option)}
                            </option>
                          ))}
                        </optgroup>
                        <optgroup label="Former employees">
                          {options.alumni.map((option) => (
                            <option key={`${option.full_name}-${option.left_year ?? ''}`} value={option.full_name}>
                              {alumniLabel(option)}
                            </option>
                          ))}
                        </optgroup>
                        <optgroup label="Outside NorthstarOps">
                          <option value={MGR_OUTSIDE}>Someone outside NorthstarOps</option>
                          <option value={MGR_NA}>Not applicable</option>
                        </optgroup>
                      </select>
                    </div>
                    {outside && (
                      <input
                        type="text"
                        className="mgrother"
                        value={row.reported_to ?? ''}
                        maxLength={TEXT_CAP}
                        disabled={!ready}
                        placeholder="Manager name outside NorthstarOps"
                        aria-label={`Manager name outside NorthstarOps ${index + 1}`}
                        onChange={(event) => handlers.onWork(row.key, { reported_to: event.target.value })}
                      />
                    )}
                    <span className="rhint">
                      {props.managerLoading && props.managerRow === row.key
                        ? 'Looking up colleagues.'
                        : 'Clear the designation to remove this role.'}
                    </span>
                  </div>
                )
              })}
            </div>
            {draft.work.length >= ROW_CAP ? (
              <p className="pb-err" role="alert">
                Work history is capped at {ROW_CAP} rows. Delete one to add another.
              </p>
            ) : (
              <button type="button" className="ghost addmore" disabled={!ready} onClick={handlers.onAddWork}>
                Add another role
              </button>
            )}
          </div>
        </section>

        <section className="card">
          <div className="sec-head"><h2>Education</h2></div>
          <div className="eform">
            <div className="rowset">
              {draft.education.map((row, index) => (
                <div className="erow rblock" key={row.key}>
                  <div className="vrow">
                    <input
                      type="text"
                      value={row.degree}
                      maxLength={TEXT_CAP}
                      disabled={!ready}
                      ref={focusRef(row.key)}
                      aria-label={`Degree ${index + 1}`}
                      onChange={(event) => handlers.onEducation(row.key, { degree: event.target.value })}
                    />
                    <input
                      type="text"
                      value={row.institution}
                      maxLength={TEXT_CAP}
                      disabled={!ready}
                      aria-label={`Institution ${index + 1}`}
                      onChange={(event) => handlers.onEducation(row.key, { institution: event.target.value })}
                    />
                  </div>
                  <div className="vrow">
                    <input
                      type="text"
                      inputMode="numeric"
                      maxLength={4}
                      disabled={!ready}
                      value={props.years[row.key]?.start ?? ''}
                      aria-label={`Start year ${index + 1}`}
                      onChange={(event) => handlers.onEduYear(row.key, 'start', event.target.value)}
                    />
                    <input
                      type="text"
                      inputMode="numeric"
                      maxLength={4}
                      disabled={!ready}
                      value={props.years[row.key]?.end ?? ''}
                      aria-label={`End year ${index + 1}`}
                      onChange={(event) => handlers.onEduYear(row.key, 'end', event.target.value)}
                    />
                  </div>
                  <span className="rhint">
                    Four digit years between {YEAR_MIN} and {YEAR_MAX}. Clear the degree to remove this entry.
                  </span>
                </div>
              ))}
            </div>
            {draft.education.length >= ROW_CAP ? (
              <p className="pb-err" role="alert">
                Education is capped at {ROW_CAP} rows. Delete one to add another.
              </p>
            ) : (
              <button type="button" className="ghost addmore" disabled={!ready} onClick={handlers.onAddEducation}>
                Add another education entry
              </button>
            )}
          </div>
        </section>
      </main>
    </div>
  )
}

// --------------------------------------------------------------------------- //
// Container                                                                     //
// --------------------------------------------------------------------------- //

export interface EditModeProps {
  person: PersonComposite
  /** Parent refetches the composite and leaves edit mode. */
  onSaved(): void
  onCancel(): void
  /** Injected in tests only. */
  api?: EditApi
  reveal?: (personId: number) => Promise<EmergencyReveal>
  lookup?: {
    search(q: string): Promise<{ results: SearchRow[] }>
    alumni(q: string): Promise<{ results: AlumniRow[] }>
  }
}

const LIVE_LOOKUP = {
  search: (q: string) => searchPeople(q),
  alumni: (q: string) => getAlumni(q),
}

export function EditMode({
  person,
  onSaved,
  onCancel,
  api = LIVE_EDIT_API,
  reveal = revealEmergency,
  lookup = LIVE_LOOKUP,
}: EditModeProps): JSX.Element {
  // ONE draft for the whole page, and ONE `original` so collectDirtySections
  // can tell a deliberate clear from a section the user never opened.
  const seed = useMemo(() => seedDraft(person), [person])
  const [draft, setDraft] = useState<EditDraft>(() => seedDraft(person))
  const [original, setOriginal] = useState<EditDraft>(() => seedDraft(person))
  const [years, setYears] = useState<YearBuffer>(() => yearBufferOf(seed.education))
  // Seeded from the NORMALIZED draft, never from the raw composite, so the box
  // and the draft hold the same list on the first frame.
  const [interestsText, setInterestsText] = useState(() => interestsToText(seed.profile.interests))
  const [interestsError, setInterestsError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [focusKey, setFocusKey] = useState<string | null>(null)

  // Always 'loading': Save is page-wide disabled until the SERVER has stated
  // what is stored. No composite snapshot gets to decide that (finding 4).
  const [prefill, setPrefill] = useState<PrefillState>('loading')
  const [prefillError, setPrefillError] = useState<string | null>(null)
  const [prefillToken, setPrefillToken] = useState(0)

  const [managerRow, setManagerRow] = useState<string | null>(null)
  const [managerQuery, setManagerQuery] = useState('')
  const [managerOptions, setManagerOptions] = useState<ManagerOptions>(NO_MANAGER_OPTIONS)
  const [managerLoading, setManagerLoading] = useState(false)

  const toast = useToast()
  const personId = person.person_id

  useEffect(() => {
    let stale = false
    setPrefill('loading')
    setPrefillError(null)
    void runPrefill(personId, reveal, {
      onSeed: (seeded) => {
        if (stale) return
        // BOTH draft and original: a prefilled value the user does not touch
        // must read as clean, not as a change.
        setDraft((d) => ({ ...d, profile: { ...d.profile, ...seeded } }))
        setOriginal((o) => ({ ...o, profile: { ...o.profile, ...seeded } }))
        setPrefill('ready')
      },
      onError: (message) => {
        if (stale) return
        setPrefillError(message)
        setPrefill('error')
      },
    })
    return () => {
      stale = true
    }
  }, [personId, reveal, prefillToken])

  useEffect(() => {
    if (managerRow === null || managerQuery.trim().length < SEARCH_MIN_CHARS) {
      setManagerOptions(NO_MANAGER_OPTIONS)
      setManagerLoading(false)
      return
    }
    let stale = false
    setManagerLoading(true)
    const timer = setTimeout(() => {
      loadManagerOptions(managerQuery, lookup)
        .then((options) => {
          if (stale) return
          setManagerOptions(options)
          setManagerLoading(false)
        })
        .catch(() => {
          if (stale) return
          setManagerOptions(NO_MANAGER_OPTIONS)
          setManagerLoading(false)
        })
    }, 250)
    return () => {
      stale = true
      clearTimeout(timer)
    }
  }, [managerRow, managerQuery, lookup])

  const onInterests = useCallback((text: string) => {
    setInterestsText(text)
    const parsed = parseInterests(text)
    if ('error' in parsed) {
      setInterestsError(parsed.error)
      return
    }
    setInterestsError(null)
    setDraft((d) => ({ ...d, profile: { ...d.profile, interests: parsed.list } }))
  }, [])

  const handlers: EditModeHandlers = {
    onProfile: (patch) => setDraft((d) => ({ ...d, profile: { ...d.profile, ...patch } })),
    onInterests,
    onVehicle: (key, patch) =>
      setDraft((d) => ({
        ...d,
        vehicles: d.vehicles.map((row) => (row.key === key ? { ...row, ...patch } : row)),
      })),
    onAddVehicle: () => {
      const key = newRowKey('vehicle-new')
      setDraft((d) => ({ ...d, vehicles: [...d.vehicles, { key, plate: '', kind: VEHICLE_KINDS[0] }] }))
      setFocusKey(key)
    },
    onWork: (key, patch) =>
      setDraft((d) => ({
        ...d,
        work: d.work.map((row) => (row.key === key ? { ...row, ...patch } : row)),
      })),
    onAddWork: () => {
      const key = newRowKey('work-new')
      setDraft((d) => ({
        ...d,
        work: [
          ...d.work,
          {
            key,
            id: null,
            is_NorthstarOps: false,
            title: '',
            org_name: '',
            area_of_work: null,
            reported_to: null,
            start_month: '',
            end_month: null,
          },
        ],
      }))
      setFocusKey(key)
    },
    onEducation: (key, patch) =>
      setDraft((d) => ({
        ...d,
        education: d.education.map((row) => (row.key === key ? { ...row, ...patch } : row)),
      })),
    onEduYear: (key, which, text) => {
      setYears((y) => ({
        ...y,
        [key]: {
          start: which === 'start' ? text : (y[key]?.start ?? ''),
          end: which === 'end' ? text : (y[key]?.end ?? ''),
        },
      }))
      const parsed = /^\d{4}$/.test(text.trim()) ? Number(text.trim()) : null
      const valid = parsed !== null && parsed >= YEAR_MIN && parsed <= YEAR_MAX ? parsed : null
      setDraft((d) => ({
        ...d,
        education: d.education.map((row) =>
          row.key === key
            ? { ...row, ...(which === 'start' ? { start_year: valid } : { end_year: valid }) }
            : row,
        ),
      }))
    },
    onAddEducation: () => {
      const key = newRowKey('education-new')
      setDraft((d) => ({
        ...d,
        education: [
          ...d.education,
          { key, id: null, degree: '', institution: '', start_year: null, end_year: null },
        ],
      }))
      setYears((y) => ({ ...y, [key]: { start: '', end: '' } }))
      setFocusKey(key)
    },
    onManagerQuery: (key, q) => {
      setManagerRow(key)
      setManagerQuery(q)
    },
    onSave: () => {
      if (!canSave(prefill, saving)) return
      const message = validateEditDraft(draft, years, interestsError)
      if (message) {
        setError(message)
        return
      }
      void performSave({
        personId,
        draft,
        original,
        api,
        setSaving,
        setError,
        onSaved: () => {
          toast.push('Profile saved')
          onSaved()
        },
      })
    },
    onCancel: () => {
      // The draft lives here and dies with this component. Cancel writes
      // nothing.
      onCancel()
    },
    onRetryPrefill: () => setPrefillToken((token) => token + 1),
    onFocused: () => setFocusKey(null),
  }

  return (
    <EditModeView
      person={person}
      draft={draft}
      interestsText={interestsText}
      interestsError={interestsError}
      years={years}
      prefill={prefill}
      prefillError={prefillError}
      saving={saving}
      error={error}
      managerRow={managerRow}
      managerQuery={managerQuery}
      managerOptions={managerOptions}
      managerLoading={managerLoading}
      focusKey={focusKey}
      handlers={handlers}
    />
  )
}
