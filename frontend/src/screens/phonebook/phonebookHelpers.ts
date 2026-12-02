// phonebookHelpers.ts — pure helpers for the Phone Book screens (spec 210 C9).
// No React, no fetch: everything here is unit-testable in isolation.

export const SEARCH_MIN_CHARS = 3

export type PhoneBookRoute =
  | { kind: 'me' }
  | { kind: 'person'; personId: number }
  | { kind: 'handle'; handle: string }
  | { kind: 'badges' }
  | { kind: 'badges-request' }
  | { kind: 'invalid' }

/** An email local-part, which is what the canonical profile URL carries.
 *  Deliberately narrow: letters, digits, dot, underscore, hyphen, plus. Anything
 *  else is junk rather than a lookup, so a stray hash cannot become a request. */
const HANDLE_RE = /^[A-Za-z0-9._+-]{1,128}$/

/** `sub` is everything after '#phonebook':
 *    ''            -> me
 *    '/alex.r'    -> handle   (canonical)
 *    '/391'        -> person   (legacy, still honoured)
 *
 *  Numeric ids stay valid on purpose. They were the only form until 2026-08-13,
 *  so every existing bookmark, Slack link and browser-history entry keeps
 *  working. An all-digits handle is impossible at NorthstarOps (local-parts are
 *  name-derived), so the digit branch is unambiguous. */
export function parsePhoneBookRoute(sub: string): PhoneBookRoute {
  const clean = decodeURIComponent(sub.replace(/^\//, '')).trim()
  if (!clean) return { kind: 'me' }
  const path = clean.replace(/\/+$/, '')
  // Reserved before HANDLE_RE: 'badges' is a legal email local-part shape.
  if (path === 'badges') return { kind: 'badges' }
  if (path === 'badges/request') return { kind: 'badges-request' }
  if (/^\d+$/.test(clean)) return { kind: 'person', personId: Number(clean) }
  const handle = clean.replace(/^@/, '').replace(/@$/, '')
  if (HANDLE_RE.test(handle)) return { kind: 'handle', handle }
  return { kind: 'invalid' }
}

/** The canonical profile href.
 *
 *  ONE definition, because the hash is built in four places (search rows,
 *  reporting-line pills, cap-tile links, the self-redirect) and they drifted
 *  apart once already over what `handle` means.
 *
 *  The wire `handle` arrives ALREADY ending in '@' (routes_org.py and
 *  routes_read.py both build it as split_part(company_email,'@',1) || '@'), so
 *  strip that before it reaches a URL. Falls back to the numeric id when a
 *  person has no company_email, which the resolve endpoint cannot serve. */
export function profileHref(person: { person_id: number; handle?: string | null }): string {
  const h = (person.handle ?? '').replace(/@+$/, '').trim()
  return h ? `#phonebook/${encodeURIComponent(h)}` : `#phonebook/${person.person_id}`
}

/** Mock's `ini()`: first letter of the first two words, uppercased. */
export function initialsOf(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean)
  if (parts.length === 0) return '?'
  return parts.map((word) => word[0]).join('').slice(0, 2).toUpperCase()
}

const MONTHS_LONG = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
]
const MONTHS_SHORT = [
  'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
  'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec',
]

/** '2024-04-01' (or a timestamp) → 'Apr 2024'. Unparseable input echoes back. */
export function fmtMonthYear(iso: string): string {
  const [y, m] = iso.slice(0, 10).split('-')
  const monthIndex = Number(m)
  if (!y || !Number.isInteger(monthIndex) || monthIndex < 1 || monthIndex > 12) return iso
  return `${MONTHS_SHORT[monthIndex - 1]} ${y}`
}

/** '2021-08-02' (or a timestamp) → '2 August 2021'. Null → 'Not available'. */
export function fmtDateLong(iso: string | null): string {
  if (!iso) return 'Not available'
  const [y, m, d] = iso.slice(0, 10).split('-')
  const monthIndex = Number(m)
  const day = Number(d)
  if (!y || !Number.isInteger(monthIndex) || monthIndex < 1 || monthIndex > 12
    || !Number.isInteger(day) || day < 1) return iso
  return `${day} ${MONTHS_LONG[monthIndex - 1]} ${y}`
}

export function normalizedQuery(q: string): string {
  return q.trim().replace(/\s+/g, ' ')
}

/** Server enforces min_length 3 (lld.md §2); don't fire shorter queries. */
export function shouldSearch(q: string): boolean {
  return normalizedQuery(q).length >= SEARCH_MIN_CHARS
}

/** apiFetch surfaces a non-ok GET as Error('API <status>: <url>'). */
export function isApiNotFound(message: string | null | undefined): boolean {
  return !!message && message.includes('API 404')
}

/** Brand PNGs copied from specs/210-phone-book/design/brand/ at build time. */
export function brandAsset(file: string): string {
  return `${import.meta.env.BASE_URL}assets/phonebook-brand/${file}`
}

// --------------------------------------------------------------------------- //
// Tenure tiers — design/pack/README.md §1 + design/pack/app.js:18-19            //
// --------------------------------------------------------------------------- //

export type TenureTier = 'green' | 'gold' | 'red'

/** Tenure tier from whole years since joining.
 *
 * The pack's own boundaries, which are NOT symmetric — read them from
 * app.js:19, not from intuition:
 *     years <  5   → green
 *     years <= 10  → gold      (so 10 is GOLD, not red)
 *     otherwise    → red
 *
 * null years (a spine row with no date_of_joining) → green. The pack's sample
 * directory always has a joining date and real rows sometimes do not; a valid
 * green badge with no chip beats an untiered one or a throw.
 */
export function tierOf(years: number | null | undefined): TenureTier {
  if (years == null) return 'green'
  if (years < 5) return 'green'
  if (years <= 10) return 'gold'
  return 'red'
}

/** Club chip text, or null when there is no joining date.
 *  Returning null (rather than '') lets the badge omit the element entirely
 *  instead of rendering an empty chip. */
export function clubChip(years: number | null | undefined): string | null {
  if (years == null) return null
  if (years < 5) return `${years} ${years === 1 ? 'YEAR' : 'YEARS'} IN`
  if (years <= 10) return '5 YEAR CLUB'
  return '10 YEAR CLUB'
}

// --------------------------------------------------------------------------- //
// Vehicles                                                                      //
// --------------------------------------------------------------------------- //

/** The five labels in design/pack/README.md §3, verbatim. Mirrors the CHECK
 *  constraint on people_profile.vehicle.kind. Order is the pack's. */
export const VEHICLE_KINDS = [
  'CAR',
  'TWO WHEELER',
  'CAR, FAMILY',
  'TWO WHEELER, FAMILY',
  'CAR, SPOUSE',
] as const

/** MUST match the SQL generated column EXACTLY:
 *    upper(regexp_replace(plate, '[^A-Za-z0-9]', '', 'g'))
 *  If these two drift, a plate the user can see becomes unsearchable
 *  (invariant I8). The fixture list in phonebookHelpers.test.ts is shared
 *  with tests/people_api/test_write.py::test_plate_normalisation. */
export function normalisePlate(plate: string): string {
  return plate.replace(/[^A-Za-z0-9]/g, '').toUpperCase()
}

// --------------------------------------------------------------------------- //
// Clipboard                                                                     //
// --------------------------------------------------------------------------- //

/** Copy to the clipboard, resolving true on success.
 *
 * navigator.clipboard is undefined in a non-secure context, so the textarea
 * fallback is not defensive padding: without it the page's headline
 * interaction silently does nothing on any http origin (design/pack/README.md
 * §Interactions names the fallback explicitly).
 */
export async function copyText(value: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value)
      return true
    }
  } catch {
    // fall through to the textarea path
  }
  try {
    const el = document.createElement('textarea')
    el.value = value
    el.setAttribute('readonly', '')
    el.style.position = 'fixed'
    el.style.opacity = '0'
    document.body.appendChild(el)
    el.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(el)
    return ok
  } catch {
    return false
  }
}

// --------------------------------------------------------------------------- //
// Reporting-line climb cap — moved here from orgTreeHelpers.ts, which C15       //
// deletes. Same value, same meaning.                                            //
// --------------------------------------------------------------------------- //

export const ORG_UP_MAX = 10

/** Shape of POST /{person_id}/emergency/reveal — consumed structurally so the
 *  api module's own response-type name does not couple to this screen code. */
export interface EmergencyInfo {
  emergency_name: string | null
  emergency_relation: string | null
  emergency_phone: string | null
}
