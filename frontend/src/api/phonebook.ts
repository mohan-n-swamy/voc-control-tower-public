/**
 * Phone Book API client — typed wrappers over /v1/people/* (specs/210-phone-book
 * lld.md §2 endpoint contract + design/phonebook-data-contract.md).
 *
 * Auth / redirect / DEV_KEY: delegated to frontend/src/api/client.ts
 *   (apiFetch · apiPost · apiPut · apiDelete · AuthExpiredError · ApiPostError).
 *
 * Wire shape = snake_case (FastAPI Pydantic default). Field names are VERBATIM
 * from lld.md §2 — do not rename here or in screens.
 *
 * PII rules baked into the wire (never re-derive client-side):
 *   - no date-of-birth field, no year — `birthday_day_month` only ("DD Month")
 *   - sentinel mobile '0000000000' is nulled SERVER-side; null → "not available"
 *   - emergency contact NEVER rides the composite (`emergency_set` flag only);
 *     values come from the audited POST …/emergency/reveal path
 *   - `can_edit` is a UI hint only; every write is re-checked server-side
 *     (owner-or-admin).
 */
import { apiFetch, apiPost, apiPut, apiDelete } from './client'

// --------------------------------------------------------------------------- #
// Base path (lld.md §2: all under /v1/people, nginx-gated)
// --------------------------------------------------------------------------- #

/** Same-origin base. Prod nginx routes /v1/people/* → people_api (:8025). */
export const PEOPLE_BASE = '/v1/people'

// --------------------------------------------------------------------------- #
// Wire types — lld.md §2, snake_case, verbatim field names
// --------------------------------------------------------------------------- #

/** GET /me — resolves X-Auth-Email ↔ company_email (case-insensitive).
 *  404 {detail:"profile not found"} when the signed-in email has no spine row. */
export interface MeResponse {
  person_id: number
}

/** GET /search — one result row. */
export interface SearchRow {
  person_id: number
  full_name: string
  handle: string | null
  designation: string | null
  department: string | null
  office_city: string | null
  photo_url: string | null
  mobile: string | null
  slack_handle: string | null
  /** ONLY the plate that matched this query — null when the row was reached by
   *  a name, handle, designation, site, slack or mobile match. Never the
   *  person's plate list: rendering it unconditionally would turn every name
   *  search into a plate disclosure. */
  matched_plate: string | null
}

export interface SearchResponse {
  results: SearchRow[]
}

/** One work-history row. The composite prepends a synthetic current-role row
 *  derived from the spine (designation + date_of_joining + resolved manager);
 *  that row carries `source:"spine"` and `id: null` (it has no DB row and is
 *  not editable/deletable). */
export interface WorkHistoryItem {
  id: number | null
  is_NorthstarOps: boolean
  title: string
  org_name: string
  area_of_work: string | null
  reported_to: string | null
  /** ISO date, first of month ('YYYY-MM-01'). */
  start_month: string
  end_month: string | null
  /** Present only on the synthetic current-role row. */
  source?: 'spine'
}

export interface EducationItem {
  id: number
  degree: string
  institution: string
  start_year: number | null
  end_year: number | null
}

/** One row of people_profile.vehicle. plate_normalised is a server-side search
 *  key and never ships. */
export interface VehicleItem {
  id: number
  plate: string
  kind: string
}

export type BadgeFamily = 'award' | 'launch' | 'certification' | 'accomplishment'

export interface BadgeGrant {
  grant_id: number
  type_id: number
  slug: string
  name: string
  family: BadgeFamily
  graphic_url: string
  hover_text: string
  period: string | null
  position: string | null
  source: 'tiger_sheet' | 'request' | 'admin_add'
  is_tiger: boolean
}

export interface BadgeType {
  type_id: number
  slug: string
  name: string
  family: BadgeFamily
  graphic_url: string
  hover_template: string
  is_tiger: boolean
  holder_people: number
  holder_grants: number
}

export interface BadgeAdminStatus {
  is_admin: boolean
  admin_email: string
}

export interface BadgeResolvedPerson {
  person_id: number
  email: string
  full_name: string
}

export interface BadgeRequestRow {
  request_id: number
  requester_email: string
  existing_type_id: number | null
  name: string
  family: BadgeFamily | string | null
  hover_template: string | null
  graphic_url: string | null
  recipients: string[]
  invalid_recipients: string[]
  resolvable: BadgeResolvedPerson[]
  unresolved: string[]
  period: string | null
  why: string | null
  status: string
  created_at: string
}

export interface BadgeHolder {
  grant_id: number
  employee_email: string
  person_id: number
  period: string | null
  position: string | null
  source: string
  granted_at: string
  full_name: string
}

export interface BadgeRequestWrite {
  existing_type_id?: number | null
  proposed_name?: string | null
  proposed_family?: BadgeFamily | null
  proposed_hover_template?: string | null
  graphic_data?: string | null
  graphic_content_type?: 'image/jpeg' | 'image/png' | null
  recipients_csv: string
  period?: string | null
  why?: string | null
}

/** GET /{person_id} — lld.md §2 PersonComposite. No date-of-birth field, no year,
 *  no emergency values, no sentinel mobile (null instead). */
export interface PersonComposite {
  person_id: number
  darwinbox_employee_id: string
  full_name: string
  handle: string | null
  designation: string | null
  department: string | null
  sub_function: string | null
  office_city: string | null
  office_building: string | null
  company_email: string | null
  personal_email: string | null
  mobile: string | null
  date_of_joining: string | null
  /** "DD Month" (e.g. "04 March") — year never in payload. */
  birthday_day_month: string | null
  work_anniversary_day_month: string | null
  years_at_org: number | null
  status: string
  interests: string[]
  emergency_set: boolean
  photo_url: string | null
  can_edit: boolean
  /** Synthetic current-role row first (`source:"spine"`), then profile rows. */
  work_history: WorkHistoryItem[]
  education: EducationItem[]
  /** Stored WITHOUT a leading '@'; the UI renders the '@'. */
  slack_handle: string | null
  vehicles: VehicleItem[]
  /** specs/214. Empty array is the empty rack. No client-side drop. */
  badges: BadgeGrant[]
}

/** Org-tree node (data contract §Org tree: person_id, full_name, handle,
 *  designation, report_count). */
export interface OrgNode {
  person_id: number
  full_name: string
  handle: string | null
  designation: string | null
  report_count: number
}

/** GET /{person_id}/org */
export interface OrgResponse {
  manager: OrgNode | null
  peers: OrgNode[]
  self: OrgNode
  reports: OrgNode[]
}

/** GET /{person_id}/reports */
export interface ReportsResponse {
  reports: OrgNode[]
}

/** GET /{person_id}/manager */
export interface ManagerResponse {
  manager: OrgNode | null
}

/** PUT /{person_id}/profile body — upserts people_profile.profile.
 *  Caps enforced server-side: interests ≤ 12 items × 40 chars, text ≤ 200. */
export interface ProfileUpdate {
  interests: string[]
  personal_email: string | null
  mobile_display: string | null
  office_building: string | null
  emergency_name: string | null
  emergency_relation: string | null
  emergency_phone: string | null
  slack_handle: string | null
}

/** POST/PUT work-history body (id/source are server-owned). */
export interface WorkHistoryWrite {
  is_NorthstarOps: boolean
  title: string
  org_name: string
  area_of_work: string | null
  reported_to: string | null
  start_month: string
  end_month: string | null
}

/** POST/PUT education body. */
export interface EducationWrite {
  degree: string
  institution: string
  start_year: number | null
  end_year: number | null
}

/** PUT /{person_id}/vehicles body — FULL-LIST REPLACE.
 *  An empty array clears the list, which is deliberate: the caller only sends
 *  this section when the user opened it (see editHelpers.collectDirtySections),
 *  so an empty array here is an intentional clear, not an accident. */
export interface VehiclesUpdate {
  vehicles: { plate: string; kind: string }[]
}

export interface VehiclesResponse {
  person_id: number
  vehicles: VehicleItem[]
  updated_at: string
  updated_by_email: string
}

/** One option in the edit-mode manager select, 'Former employees' group.
 *  Exit YEAR only, and no person_id — this is a dropdown label source, not a
 *  way to reach an exited colleague's profile. */
export interface AlumniRow {
  full_name: string
  designation: string | null
  left_year: number | null
}

export interface AlumniResponse {
  results: AlumniRow[]
}

/** POST /{person_id}/emergency/reveal response. Server inserts an
 *  access_log row (skipped when viewer is owner/admin). */
export interface EmergencyReveal {
  emergency_name: string | null
  emergency_relation: string | null
  emergency_phone: string | null
}

/** POST /{person_id}/photo body — TrainingAcademy learner-photo shape (base64,
 *  2 MiB + magic-byte validated server-side via src/lib/photo_store). */
export interface PhotoUploadRequest {
  photo_data: string
  content_type: 'image/jpeg' | 'image/png'
}

export interface PhotoUploadResponse {
  photo_url: string
  uploaded_at: string
}

// --------------------------------------------------------------------------- #
// URL builders (exported for tests + screens that need raw hrefs)
// --------------------------------------------------------------------------- #

export function meUrl(): string {
  return `${PEOPLE_BASE}/me`
}

/** q min 3 chars enforced server-side (min_length 3); encode always. */
export function searchUrl(q: string): string {
  return `${PEOPLE_BASE}/search?q=${encodeURIComponent(q)}`
}

/** q min 2 chars enforced server-side (routes_read.search_alumni min_length=2);
 *  encode always. */
export function alumniUrl(q: string): string {
  return `${PEOPLE_BASE}/alumni?q=${encodeURIComponent(q)}`
}

export function personUrl(personId: number): string {
  return `${PEOPLE_BASE}/${personId}`
}

/** specs/213b — resolve an email local-part to a person_id.
 *  Scoped to active people server-side; handles are unique there. */
export function byHandleUrl(handle: string): string {
  return `${PEOPLE_BASE}/by-handle/${encodeURIComponent(handle)}`
}

export function orgUrl(personId: number): string {
  return `${PEOPLE_BASE}/${personId}/org`
}

export function reportsUrl(personId: number): string {
  return `${PEOPLE_BASE}/${personId}/reports`
}

export function managerUrl(personId: number): string {
  return `${PEOPLE_BASE}/${personId}/manager`
}

export function vehiclesUrl(personId: number): string {
  return `${PEOPLE_BASE}/${personId}/vehicles`
}

export function profileUrl(personId: number): string {
  return `${PEOPLE_BASE}/${personId}/profile`
}

export function workHistoryUrl(personId: number): string {
  return `${PEOPLE_BASE}/${personId}/work-history`
}

export function workHistoryItemUrl(personId: number, itemId: number): string {
  return `${PEOPLE_BASE}/${personId}/work-history/${itemId}`
}

export function educationUrl(personId: number): string {
  return `${PEOPLE_BASE}/${personId}/education`
}

export function educationItemUrl(personId: number, itemId: number): string {
  return `${PEOPLE_BASE}/${personId}/education/${itemId}`
}

export function photoUploadUrl(personId: number): string {
  return `${PEOPLE_BASE}/${personId}/photo`
}

/** GET file endpoint — usable directly as an <img src>. */
export function photoFileUrl(storageKey: string): string {
  return `${PEOPLE_BASE}/photo/file/${encodeURIComponent(storageKey)}`
}

export function revealEmergencyUrl(personId: number): string {
  return `${PEOPLE_BASE}/${personId}/emergency/reveal`
}

export function badgeAdminUrl(): string {
  return `${PEOPLE_BASE}/badges/admin`
}

export function badgeTypesUrl(): string {
  return `${PEOPLE_BASE}/badges/types`
}

export function badgeTypeUrl(typeId: number): string {
  return `${PEOPLE_BASE}/badges/types/${typeId}`
}

export function badgeRequestsUrl(): string {
  return `${PEOPLE_BASE}/badges/requests`
}

export function badgeRequestAcceptUrl(requestId: number): string {
  return `${PEOPLE_BASE}/badges/requests/${requestId}/accept`
}

export function badgeRequestRejectUrl(requestId: number): string {
  return `${PEOPLE_BASE}/badges/requests/${requestId}/reject`
}

export function badgeHoldersUrl(typeId: number): string {
  return `${PEOPLE_BASE}/badges/types/${typeId}/holders`
}

export function badgeGrantUrl(grantId: number): string {
  return `${PEOPLE_BASE}/badges/grants/${grantId}`
}

// --------------------------------------------------------------------------- #
// Read wrappers
// --------------------------------------------------------------------------- #

export function getMe(signal?: AbortSignal): Promise<MeResponse> {
  return apiFetch<MeResponse>(meUrl(), signal)
}

export function searchPeople(q: string, signal?: AbortSignal): Promise<SearchResponse> {
  return apiFetch<SearchResponse>(searchUrl(q), signal)
}

export function getPerson(personId: number, signal?: AbortSignal): Promise<PersonComposite> {
  return apiFetch<PersonComposite>(personUrl(personId), signal)
}

/** Resolve a handle URL segment to a person_id (404 when unknown). */
export function resolveHandle(handle: string, signal?: AbortSignal): Promise<MeResponse> {
  return apiFetch<MeResponse>(byHandleUrl(handle), signal)
}

/** Former-employee names for the edit-mode manager select. */
export function getAlumni(q: string, signal?: AbortSignal): Promise<AlumniResponse> {
  return apiFetch<AlumniResponse>(alumniUrl(q), signal)
}

export function getOrg(personId: number, signal?: AbortSignal): Promise<OrgResponse> {
  return apiFetch<OrgResponse>(orgUrl(personId), signal)
}

export function getReports(personId: number, signal?: AbortSignal): Promise<ReportsResponse> {
  return apiFetch<ReportsResponse>(reportsUrl(personId), signal)
}

export function getManager(personId: number, signal?: AbortSignal): Promise<ManagerResponse> {
  return apiFetch<ManagerResponse>(managerUrl(personId), signal)
}

// --------------------------------------------------------------------------- #
// Write wrappers (owner-or-admin; server re-checks — ApiPostError carries
// the 403/422 for the modal to surface). Screens refetch the composite after
// a successful save (ui-flow: "save → re-render").
// --------------------------------------------------------------------------- #

export function putProfile(
  personId: number,
  body: ProfileUpdate,
  opts: { signal?: AbortSignal } = {},
): Promise<void> {
  return apiPut<ProfileUpdate, void>(profileUrl(personId), body, opts)
}

/** Full-list replace. Sending an empty array deletes every vehicle row. */
export function putVehicles(
  personId: number,
  body: VehiclesUpdate,
  opts: { signal?: AbortSignal } = {},
): Promise<VehiclesResponse> {
  return apiPut<VehiclesUpdate, VehiclesResponse>(vehiclesUrl(personId), body, opts)
}

export function addWorkHistory(
  personId: number,
  body: WorkHistoryWrite,
  opts: { signal?: AbortSignal } = {},
): Promise<WorkHistoryItem> {
  return apiPost<WorkHistoryWrite, WorkHistoryItem>(workHistoryUrl(personId), body, opts)
}

export function updateWorkHistory(
  personId: number,
  itemId: number,
  body: WorkHistoryWrite,
  opts: { signal?: AbortSignal } = {},
): Promise<WorkHistoryItem> {
  return apiPut<WorkHistoryWrite, WorkHistoryItem>(workHistoryItemUrl(personId, itemId), body, opts)
}

export function deleteWorkHistory(
  personId: number,
  itemId: number,
  opts: { signal?: AbortSignal } = {},
): Promise<void> {
  return apiDelete<void>(workHistoryItemUrl(personId, itemId), opts)
}

export function addEducation(
  personId: number,
  body: EducationWrite,
  opts: { signal?: AbortSignal } = {},
): Promise<EducationItem> {
  return apiPost<EducationWrite, EducationItem>(educationUrl(personId), body, opts)
}

export function updateEducation(
  personId: number,
  itemId: number,
  body: EducationWrite,
  opts: { signal?: AbortSignal } = {},
): Promise<EducationItem> {
  return apiPut<EducationWrite, EducationItem>(educationItemUrl(personId, itemId), body, opts)
}

export function deleteEducation(
  personId: number,
  itemId: number,
  opts: { signal?: AbortSignal } = {},
): Promise<void> {
  return apiDelete<void>(educationItemUrl(personId, itemId), opts)
}

export function uploadPhoto(
  personId: number,
  body: PhotoUploadRequest,
  opts: { signal?: AbortSignal } = {},
): Promise<PhotoUploadResponse> {
  return apiPost<PhotoUploadRequest, PhotoUploadResponse>(photoUploadUrl(personId), body, opts)
}

/** Audited reveal — server logs viewer_email + person_id + field unless the
 *  viewer is owner/admin. Empty JSON body (endpoint takes no payload). */
export function revealEmergency(
  personId: number,
  opts: { signal?: AbortSignal } = {},
): Promise<EmergencyReveal> {
  return apiPost<Record<string, never>, EmergencyReveal>(revealEmergencyUrl(personId), {}, opts)
}

export function getBadgeAdmin(signal?: AbortSignal): Promise<BadgeAdminStatus> {
  return apiFetch<BadgeAdminStatus>(badgeAdminUrl(), signal)
}

export function listBadgeTypes(signal?: AbortSignal): Promise<{ types: BadgeType[] }> {
  return apiFetch<{ types: BadgeType[] }>(badgeTypesUrl(), signal)
}

export function getBadgeType(
  typeId: number,
  signal?: AbortSignal,
): Promise<{ type: BadgeType; holders: BadgeHolder[] }> {
  return apiFetch<{ type: BadgeType; holders: BadgeHolder[] }>(badgeTypeUrl(typeId), signal)
}

export function listBadgeRequests(
  signal?: AbortSignal,
): Promise<{ requests: BadgeRequestRow[] }> {
  return apiFetch<{ requests: BadgeRequestRow[] }>(badgeRequestsUrl(), signal)
}

export function submitBadgeRequest(
  body: BadgeRequestWrite,
  opts: { signal?: AbortSignal } = {},
): Promise<{ request_id: number; status: string; recipients: string[]; mailed: boolean; admin_email: string }> {
  return apiPost<BadgeRequestWrite, { request_id: number; status: string; recipients: string[]; mailed: boolean; admin_email: string }>(
    badgeRequestsUrl(),
    body,
    opts,
  )
}

export function acceptBadgeRequest(
  requestId: number,
  opts: { signal?: AbortSignal } = {},
): Promise<{ request_id: number; status: string; type_id: number; granted: number; unresolved: string[] }> {
  return apiPost<Record<string, never>, { request_id: number; status: string; type_id: number; granted: number; unresolved: string[] }>(
    badgeRequestAcceptUrl(requestId),
    {},
    opts,
  )
}

export function rejectBadgeRequest(
  requestId: number,
  opts: { signal?: AbortSignal } = {},
): Promise<{ request_id: number; status: string }> {
  return apiPost<Record<string, never>, { request_id: number; status: string }>(
    badgeRequestRejectUrl(requestId),
    {},
    opts,
  )
}

export function addBadgeHolders(
  typeId: number,
  body: { recipients_csv: string; period?: string | null },
  opts: { signal?: AbortSignal } = {},
): Promise<{ granted: number; unresolved: string[]; invalid: string[] }> {
  return apiPost<{ recipients_csv: string; period?: string | null }, { granted: number; unresolved: string[]; invalid: string[] }>(
    badgeHoldersUrl(typeId),
    body,
    opts,
  )
}

export function removeBadgeGrant(
  grantId: number,
  opts: { signal?: AbortSignal } = {},
): Promise<void> {
  return apiDelete<void>(badgeGrantUrl(grantId), opts)
}
