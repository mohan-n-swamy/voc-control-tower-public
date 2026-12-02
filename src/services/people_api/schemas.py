"""people_api Pydantic wire shapes — specs/210-phone-book/lld.md §2 VERBATIM.

Single home for every /v1/people response model + request body. C4–C7 route
files import from here; frontend TypeScript interfaces
(frontend/src/api/phonebook.ts, C8) mirror these names. Do not rename fields.

PII walls baked into the shapes (design/phonebook-data-contract.md):
  - PersonComposite has NO date_of_birth (only birthday_day_month — the year
    never leaves the DB), NO emergency values (only emergency_set: bool),
    and `mobile` is null when the spine holds the '0000000000' sentinel
    (server nulls it; the raw sentinel never reaches the wire).
  - Emergency values travel ONLY via EmergencyRevealResponse (audited path:
    POST /{person_id}/emergency/reveal + people_profile.access_log INSERT).
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, Field, StringConstraints

# --------------------------------------------------------------------------- #
# Input caps (lld.md §2 Hard rules) — C6 enforces these via these constants     #
# --------------------------------------------------------------------------- #

INTERESTS_MAX_ITEMS = 12
INTEREST_MAX_CHARS = 40
TEXT_FIELD_MAX_CHARS = 200
SECTION_MAX_ROWS = 30  # work_history rows AND education rows, each, per person

# specs/213 — Phone Book fidelity
SLACK_HANDLE_MAX_CHARS = 40
VEHICLES_MAX_ROWS = 6
PLATE_MAX_CHARS = 16

Interest = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=INTEREST_MAX_CHARS)]

# The five plate types the design offers. Mirrors the vehicle_kind_check
# CHECK constraint in migration 196 EXACTLY: change one and you must change
# the other, or a write that passes validation fails at the database.
VehicleKind = Literal[
    "CAR",
    "TWO WHEELER",
    "CAR, FAMILY",
    "TWO WHEELER, FAMILY",
    "CAR, SPOUSE",
]


# --------------------------------------------------------------------------- #
# Read models                                                                   #
# --------------------------------------------------------------------------- #


class MeResponse(BaseModel):
    """GET /v1/people/me — X-Auth-Email ↔ company_email (case-insensitive)."""

    person_id: int


class SearchRow(BaseModel):
    """One row of GET /v1/people/search?q= (active only, LIMIT 50)."""

    person_id: int
    full_name: str
    handle: Optional[str] = None  # split_part(company_email,'@',1)||'@'; null email → null
    designation: Optional[str] = None
    department: Optional[str] = None  # split_part(departments_hierarchy,'|',1)
    office_city: Optional[str] = None
    photo_url: Optional[str] = None  # /v1/people/photo/file/{key}; null → initials avatar
    # specs/213 — the search result row shows enough to act without opening
    # the profile. mobile is resolved profile-else-spine with the sentinel
    # nulled, exactly as the composite resolves it.
    mobile: Optional[str] = None
    slack_handle: Optional[str] = None
    # Set ONLY when this row was reached by a plate match, and carries the one
    # matching plate. The full vehicle list never ships on a search row: a
    # directory search must not become a way to enumerate everyone's cars.
    matched_plate: Optional[str] = None


class SearchResponse(BaseModel):
    results: list[SearchRow] = Field(default_factory=list)


class OrgNode(BaseModel):
    """One org-tree node (data contract §Org tree: exactly these 5 fields)."""

    person_id: int
    full_name: str
    handle: Optional[str] = None
    designation: Optional[str] = None
    report_count: int = 0


class OrgResponse(BaseModel):
    """GET /v1/people/{person_id}/org.

    NOTE: `self` is a legal pydantic-v2 field name (BaseModel.__init__ takes
    its instance arg positional-only). Construct via
    OrgResponse(manager=…, peers=…, self=…, reports=…) or **{"self": node}.
    """

    manager: Optional[OrgNode] = None
    peers: list[OrgNode] = Field(default_factory=list)
    self: OrgNode
    reports: list[OrgNode] = Field(default_factory=list)


class ReportsResponse(BaseModel):
    """GET /v1/people/{person_id}/reports."""

    reports: list[OrgNode] = Field(default_factory=list)


class ManagerResponse(BaseModel):
    """GET /v1/people/{person_id}/manager (expand one level up)."""

    manager: Optional[OrgNode] = None


class WorkHistoryItem(BaseModel):
    """One work-history row in the composite.

    The synthetic current-role row (spine designation + date_of_joining +
    hierarchy_v.manager_resolved_name) is FIRST in the list, read-only,
    with source='spine' and id=None. DB rows carry source='profile'.
    """

    id: Optional[int] = None  # None only for the synthetic spine row
    source: Literal["spine", "profile"] = "profile"
    is_NorthstarOps: bool
    title: str
    org_name: str
    area_of_work: Optional[str] = None
    reported_to: Optional[str] = None
    start_month: Optional[date] = None  # Optional: spine row tolerates null date_of_joining
    end_month: Optional[date] = None


class EducationItem(BaseModel):
    id: int
    degree: str
    institution: str
    start_year: Optional[int] = None
    end_year: Optional[int] = None


class AlumniRow(BaseModel):
    """One former employee, for the edit-mode manager select.

    Exit YEAR only, and no contact fields: this feeds a dropdown of names.
    """

    full_name: str
    designation: Optional[str] = None
    left_year: Optional[int] = None


class AlumniResponse(BaseModel):
    results: list[AlumniRow] = Field(default_factory=list)


class VehicleItem(BaseModel):
    """One row of people_profile.vehicle.

    plate_normalised NEVER ships. It is a search key, and putting it on the
    wire would invite a client to match on it and drift from the SQL.
    """

    id: int
    plate: str
    kind: VehicleKind


class BadgeGrant(BaseModel):
    """One earned stamp on the profile rack (spec 214)."""

    grant_id: int
    type_id: int
    slug: str
    name: str
    family: Literal["award", "launch", "certification", "accomplishment"]
    graphic_url: str
    hover_text: str
    period: Optional[str] = None
    position: Optional[str] = None
    source: Literal["tiger_sheet", "request", "admin_add"]
    is_tiger: bool = False


class PersonComposite(BaseModel):
    """GET /v1/people/{person_id} — lld.md §2 PersonComposite VERBATIM.

    No date_of_birth, no year, no emergency values, no mobile sentinel.
    """

    person_id: int
    darwinbox_employee_id: str  # TEXT in people.employee (mig 190); display "EMP <id>"
    full_name: str  # first_name || ' ' || last_name (server concat)
    handle: Optional[str] = None
    designation: Optional[str] = None  # trailing "(DES_…)" code stripped server-side
    department: Optional[str] = None
    sub_function: Optional[str] = None
    office_city: Optional[str] = None  # spine-locked
    office_building: Optional[str] = None  # self-filled (people_profile.profile)
    company_email: Optional[str] = None
    personal_email: Optional[str] = None  # profile override else spine
    mobile: Optional[str] = None  # profile mobile_display else spine; '0000000000' → None
    date_of_joining: Optional[date] = None
    birthday_day_month: Optional[str] = None  # to_char(dob,'DD Month') — YEAR NEVER PRESENT
    work_anniversary_day_month: Optional[str] = None  # 'DD Month' from date_of_joining
    years_at_org: Optional[int] = None  # floor(whole years since date_of_joining)
    status: str
    interests: list[str] = Field(default_factory=list)
    emergency_set: bool = False  # values only via EmergencyRevealResponse
    photo_url: Optional[str] = None
    can_edit: bool = False  # lower(company_email)=lower(ctx.email) OR break-glass; NOT tier-based
    work_history: list[WorkHistoryItem] = Field(default_factory=list)
    education: list[EducationItem] = Field(default_factory=list)
    # specs/213. Appended AFTER education so payload field order stays stable
    # for anything reading positionally.
    slack_handle: Optional[str] = None  # stored WITHOUT '@'; the UI renders it
    vehicles: list[VehicleItem] = Field(default_factory=list)
    # specs/214 — achievements. Empty array is the empty rack. No cap here;
    # the profile UI shows 10 then "Show all".
    badges: list[BadgeGrant] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Write bodies (owner-or-admin; caps per lld.md §2 Hard rules)                  #
# --------------------------------------------------------------------------- #


class ProfileUpdate(BaseModel):
    """PUT /v1/people/{person_id}/profile — upsert people_profile.profile."""

    interests: list[Interest] = Field(default_factory=list, max_length=INTERESTS_MAX_ITEMS)
    personal_email: Optional[str] = Field(default=None, max_length=TEXT_FIELD_MAX_CHARS)
    mobile_display: Optional[str] = Field(default=None, max_length=TEXT_FIELD_MAX_CHARS)
    office_building: Optional[str] = Field(default=None, max_length=TEXT_FIELD_MAX_CHARS)
    emergency_name: Optional[str] = Field(default=None, max_length=TEXT_FIELD_MAX_CHARS)
    emergency_relation: Optional[str] = Field(default=None, max_length=TEXT_FIELD_MAX_CHARS)
    emergency_phone: Optional[str] = Field(default=None, max_length=TEXT_FIELD_MAX_CHARS)
    slack_handle: Optional[str] = Field(default=None, max_length=SLACK_HANDLE_MAX_CHARS)


class VehicleUpsert(BaseModel):
    """One vehicle row in a PUT /{person_id}/vehicles body."""

    plate: str = Field(min_length=1, max_length=PLATE_MAX_CHARS)
    kind: VehicleKind


class VehiclesUpdate(BaseModel):
    """PUT /v1/people/{person_id}/vehicles — FULL-LIST REPLACE.

    An empty list is a legitimate "I have no vehicles" and deletes every row.
    That is safe here in a way it is NOT for the emergency contact (R29):
    vehicles ride the composite, so the client always has the current list to
    send back, and a blank submission is a choice rather than an absence.
    """

    vehicles: list[VehicleUpsert] = Field(default_factory=list, max_length=VEHICLES_MAX_ROWS)


class WorkHistoryUpsert(BaseModel):
    """POST /v1/people/{person_id}/work-history + PUT …/work-history/{item_id}."""

    is_NorthstarOps: bool
    title: str = Field(min_length=1, max_length=TEXT_FIELD_MAX_CHARS)
    org_name: str = Field(min_length=1, max_length=TEXT_FIELD_MAX_CHARS)
    area_of_work: Optional[str] = Field(default=None, max_length=TEXT_FIELD_MAX_CHARS)
    reported_to: Optional[str] = Field(default=None, max_length=TEXT_FIELD_MAX_CHARS)
    start_month: date
    end_month: Optional[date] = None  # DB CHECK wh_dates: end >= start


class EducationUpsert(BaseModel):
    """POST /v1/people/{person_id}/education + PUT …/education/{item_id}."""

    degree: str = Field(min_length=1, max_length=TEXT_FIELD_MAX_CHARS)
    institution: str = Field(min_length=1, max_length=TEXT_FIELD_MAX_CHARS)
    start_year: Optional[int] = Field(default=None, ge=1900, le=2100)
    end_year: Optional[int] = Field(default=None, ge=1900, le=2100)  # DB CHECK edu_years


class PhotoUploadRequest(BaseModel):
    """POST /v1/people/{person_id}/photo — TrainingAcademy learner-photo shape.

    photo_data: base64; ≤ 2 MiB decoded + magic-byte checked by
    src/lib/photo_store (C1). nginx caps the envelope at 4m.
    """

    photo_data: str
    content_type: Literal["image/jpeg", "image/png"]


class PhotoUploadResponse(BaseModel):
    photo_url: str


class EmergencyRevealResponse(BaseModel):
    """POST /v1/people/{person_id}/emergency/reveal — the ONLY path emergency
    values travel. C6 inserts people_profile.access_log per call (skip when
    viewer is owner/admin)."""

    emergency_name: Optional[str] = None
    emergency_relation: Optional[str] = None
    emergency_phone: Optional[str] = None


__all__ = [
    "INTERESTS_MAX_ITEMS",
    "INTEREST_MAX_CHARS",
    "TEXT_FIELD_MAX_CHARS",
    "SECTION_MAX_ROWS",
    "SLACK_HANDLE_MAX_CHARS",
    "VEHICLES_MAX_ROWS",
    "PLATE_MAX_CHARS",
    "AlumniRow",
    "AlumniResponse",
    "VehicleKind",
    "VehicleItem",
    "VehicleUpsert",
    "VehiclesUpdate",
    "BadgeGrant",
    "MeResponse",
    "SearchRow",
    "SearchResponse",
    "OrgNode",
    "OrgResponse",
    "ReportsResponse",
    "ManagerResponse",
    "WorkHistoryItem",
    "EducationItem",
    "PersonComposite",
    "ProfileUpdate",
    "WorkHistoryUpsert",
    "EducationUpsert",
    "PhotoUploadRequest",
    "PhotoUploadResponse",
    "EmergencyRevealResponse",
]
