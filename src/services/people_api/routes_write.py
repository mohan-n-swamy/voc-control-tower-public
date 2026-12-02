"""people_api write surface — profile upsert, work-history/education CRUD, emergency reveal.

Spec: specs/210-phone-book/lld.md §2 (endpoint contract) + design/phonebook-data-contract.md.

Every write is gated owner-or-break-glass — lower(company_email) =
lower(ctx.email), OR the caller is in PEOPLE_BREAKGLASS_EMAILS — and
serialized per person via pg_advisory_xact_lock(hashtextextended('people_profile',
person_id)) so concurrent edits of one profile cannot interleave. The lock is
xact-scoped: released automatically at COMMIT/ROLLBACK.

RBAC TIER IS NOT CONSULTED HERE. rbac_admin previously bypassed the gate,
giving all five admins edit rights on every profile; retired 2026-08-06 (see
_is_owner_or_breakglass). Do not reintroduce a tier check on this surface —
VoC operational rank must not confer power over a colleague's own profile.

POST /{person_id}/emergency/reveal is signed-in (any tier): returns the three
emergency_* fields and INSERTs exactly one people_profile.access_log row —
SKIPPED when the viewer is the owner or a break-glass account (data-contract
row "Info: Emergency contact").

PUT /{person_id}/profile deliberately does NOT echo the emergency_* values back
(emergency_set boolean only) — same masking posture as the composite read.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from prometheus_client import REGISTRY, Counter, Histogram
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.services.people_api.deps import get_ctx, pg_conn
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/v1/people", tags=["people_write"])
logger = logging.getLogger("people-api.write")

# Caps (lld §2 hard rules): interests <= 12 items x 40 chars; text fields <= 200
# chars; work_history / education <= 30 rows each per person.
TEXT_CAP = 200
INTERESTS_MAX_ITEMS = 12
INTEREST_ITEM_CAP = 40
# specs/213
SLACK_CAP = 40
PLATE_CAP = 16
VEHICLES_MAX_ROWS = 6
ROW_CAP = 30

# Break-glass identities: the ONLY non-owner edit path on the people surface.
# Default keeps the single account Mohan chose 2026-08-06; override with
# PEOPLE_BREAKGLASS_EMAILS (comma-separated, empty ⇒ strict owner-only).
_DEFAULT_BREAKGLASS = "operator@ops.example.org"

# --------------------------------------------------------------------------- #
# Metrics — service-level names shared across people_api route modules         #
# (lld §2 names them once for the whole service). Whichever route module       #
# imports first registers the collector; the rest reuse it — a plain           #
# module-level Counter(...) in every file would raise "Duplicated timeseries". #
# --------------------------------------------------------------------------- #


def _metric(factory: Any, name: str, doc: str, labelnames: list[str]) -> Any:
    try:
        return factory(name, doc, labelnames)
    except ValueError:
        collector = REGISTRY._names_to_collectors.get(name)
        if collector is None:
            collector = REGISTRY._names_to_collectors.get(name.removesuffix("_total"))
        if collector is None:
            raise
        return collector


REQ_COUNTER = _metric(Counter, "people_api_requests_total", "people-api request count by route", ["route"])
REVEAL_COUNTER = _metric(Counter, "people_api_reveal_total", "emergency-contact reveal count", [])
REQ_LATENCY = _metric(Histogram, "people_api_request_seconds", "people-api request latency seconds by route", ["route"])


# --------------------------------------------------------------------------- #
# Request / response models                                                     #
# --------------------------------------------------------------------------- #


class ProfileUpdate(BaseModel):
    """PUT /{person_id}/profile body — full upsert of the self-editable fields."""

    model_config = ConfigDict(extra="forbid")

    interests: list[str] = Field(default_factory=list, max_length=INTERESTS_MAX_ITEMS)
    personal_email: Optional[str] = Field(default=None, max_length=TEXT_CAP)
    mobile_display: Optional[str] = Field(default=None, max_length=TEXT_CAP)
    office_building: Optional[str] = Field(default=None, max_length=TEXT_CAP)
    emergency_name: Optional[str] = Field(default=None, max_length=TEXT_CAP)
    emergency_relation: Optional[str] = Field(default=None, max_length=TEXT_CAP)
    emergency_phone: Optional[str] = Field(default=None, max_length=TEXT_CAP)
    # specs/213. This class is a DUPLICATE of schemas.ProfileUpdate and the
    # route uses THIS one, which forbids extra fields. Adding slack_handle to
    # schemas.py alone would 422 every request that carries it, with a
    # confusing "extra fields not permitted" detail.
    slack_handle: Optional[str] = Field(default=None, max_length=SLACK_CAP)

    @field_validator("interests")
    @classmethod
    def _interest_items_capped(cls, value: list[str]) -> list[str]:
        for item in value:
            if len(item) > INTEREST_ITEM_CAP:
                raise ValueError(f"each interest is capped at {INTEREST_ITEM_CAP} characters")
        return value


class VehicleUpsert(BaseModel):
    """One vehicle row in a PUT /{person_id}/vehicles body."""

    model_config = ConfigDict(extra="forbid")

    plate: str = Field(..., min_length=1, max_length=PLATE_CAP)
    kind: Literal[
        "CAR",
        "TWO WHEELER",
        "CAR, FAMILY",
        "TWO WHEELER, FAMILY",
        "CAR, SPOUSE",
    ]

    @field_validator("plate")
    @classmethod
    def _plate_has_content(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("plate must not be blank")
        # Reject a plate that normalises to nothing: '---' would store a row
        # whose plate_normalised is '', which then matches a search for ''.
        if not re.sub(r"[^A-Za-z0-9]", "", cleaned):
            raise ValueError("plate must contain at least one letter or digit")
        return cleaned


class VehiclesUpdate(BaseModel):
    """PUT /{person_id}/vehicles body — full-list replace."""

    model_config = ConfigDict(extra="forbid")

    vehicles: list[VehicleUpsert] = Field(default_factory=list, max_length=VEHICLES_MAX_ROWS)


class VehicleRow(BaseModel):
    id: int
    plate: str
    kind: str


class VehiclesResponse(BaseModel):
    person_id: int
    vehicles: list[VehicleRow]
    updated_at: datetime
    updated_by_email: str


class ProfileResponse(BaseModel):
    person_id: int
    interests: list[str]
    personal_email: Optional[str]
    mobile_display: Optional[str]
    office_building: Optional[str]
    slack_handle: Optional[str] = None
    emergency_set: bool
    updated_at: datetime
    updated_by_email: str


class WorkHistoryUpsert(BaseModel):
    """POST /{person_id}/work-history and PUT .../{item_id} body."""

    model_config = ConfigDict(extra="forbid")

    is_NorthstarOps: bool
    title: str = Field(..., min_length=1, max_length=TEXT_CAP)
    org_name: str = Field(..., min_length=1, max_length=TEXT_CAP)
    area_of_work: Optional[str] = Field(default=None, max_length=TEXT_CAP)
    reported_to: Optional[str] = Field(default=None, max_length=TEXT_CAP)
    start_month: date
    end_month: Optional[date] = None

    @model_validator(mode="after")
    def _month_order(self) -> "WorkHistoryUpsert":
        if self.end_month is not None and self.end_month < self.start_month:
            raise ValueError("end_month must be >= start_month")
        return self


class WorkHistoryItem(BaseModel):
    id: int
    person_id: int
    is_NorthstarOps: bool
    title: str
    org_name: str
    area_of_work: Optional[str]
    reported_to: Optional[str]
    start_month: date
    end_month: Optional[date]
    updated_at: datetime
    updated_by_email: str


class EducationUpsert(BaseModel):
    """POST /{person_id}/education and PUT .../{item_id} body."""

    model_config = ConfigDict(extra="forbid")

    degree: str = Field(..., min_length=1, max_length=TEXT_CAP)
    institution: str = Field(..., min_length=1, max_length=TEXT_CAP)
    start_year: Optional[int] = Field(default=None, ge=1900, le=2100)
    end_year: Optional[int] = Field(default=None, ge=1900, le=2100)

    @model_validator(mode="after")
    def _year_order(self) -> "EducationUpsert":
        if self.start_year is not None and self.end_year is not None and self.end_year < self.start_year:
            raise ValueError("end_year must be >= start_year")
        return self


class EducationItem(BaseModel):
    id: int
    person_id: int
    degree: str
    institution: str
    start_year: Optional[int]
    end_year: Optional[int]
    updated_at: datetime
    updated_by_email: str


class DeleteResponse(BaseModel):
    deleted: bool
    id: int


class EmergencyRevealResponse(BaseModel):
    emergency_name: Optional[str]
    emergency_relation: Optional[str]
    emergency_phone: Optional[str]


# --------------------------------------------------------------------------- #
# SQL (people_profile DDL: db/migrations/195_people_profile.sql — lld §1)       #
# --------------------------------------------------------------------------- #

# status='active' is a SECURITY filter, not cosmetics: without it any signed-in
# employee can walk sequential person_ids and reach EXITED colleagues' profiles
# and (via /emergency/reveal) their next-of-kin name + phone — third parties who
# never consented. PRD 210 non-goal: "Exited-employee profiles". Search and the
# org endpoints already filter; these two did not. Caught by the adversarial
# pass 2026-08-06, missed by all 4542 passing tests.
_OWNER_SQL = "SELECT company_email FROM people.employee WHERE person_id = %s AND status = 'active'"

_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtextextended('people_profile', %s))"

_PROFILE_UPSERT_SQL = """
INSERT INTO people_profile.profile (
    person_id, interests, personal_email, mobile_display, office_building,
    emergency_name, emergency_relation, emergency_phone, slack_handle,
    updated_by_email
)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (person_id) DO UPDATE SET
    interests          = EXCLUDED.interests,
    personal_email     = EXCLUDED.personal_email,
    mobile_display     = EXCLUDED.mobile_display,
    office_building    = EXCLUDED.office_building,
    emergency_name     = EXCLUDED.emergency_name,
    emergency_relation = EXCLUDED.emergency_relation,
    emergency_phone    = EXCLUDED.emergency_phone,
    slack_handle       = EXCLUDED.slack_handle,
    updated_at         = now(),
    updated_by_email   = EXCLUDED.updated_by_email
RETURNING updated_at
"""

# specs/213 — vehicles are a FULL-LIST REPLACE inside one transaction.
# Delete-then-insert rather than a diff: the list is at most 6 rows, the client
# always holds the current list (it rides the composite), and a diff would need
# stable client-side ids for rows the user just typed.
_VEHICLES_DELETE_SQL = "DELETE FROM people_profile.vehicle WHERE person_id = %s"

_VEHICLES_INSERT_SQL = """
INSERT INTO people_profile.vehicle (person_id, plate, kind, updated_by_email)
VALUES (%s, %s, %s, %s)
RETURNING id, plate, kind, updated_at
"""

_VEHICLES_SELECT_SQL = """
SELECT id, plate, kind FROM people_profile.vehicle
 WHERE person_id = %s ORDER BY id
"""

_WH_COUNT_SQL = "SELECT COUNT(*) FROM people_profile.work_history WHERE person_id = %s"

_WH_INSERT_SQL = """
INSERT INTO people_profile.work_history (
    person_id, is_NorthstarOps, title, org_name, area_of_work,
    reported_to, start_month, end_month, updated_by_email
)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
RETURNING id, updated_at
"""

_WH_UPDATE_SQL = """
UPDATE people_profile.work_history SET
    is_NorthstarOps = %s,
    title            = %s,
    org_name         = %s,
    area_of_work     = %s,
    reported_to      = %s,
    start_month      = %s,
    end_month        = %s,
    updated_at       = now(),
    updated_by_email = %s
WHERE id = %s AND person_id = %s
RETURNING id, updated_at
"""

_WH_DELETE_SQL = "DELETE FROM people_profile.work_history WHERE id = %s AND person_id = %s RETURNING id"

_EDU_COUNT_SQL = "SELECT COUNT(*) FROM people_profile.education WHERE person_id = %s"

_EDU_INSERT_SQL = """
INSERT INTO people_profile.education (
    person_id, degree, institution, start_year, end_year, updated_by_email
)
VALUES (%s, %s, %s, %s, %s, %s)
RETURNING id, updated_at
"""

_EDU_UPDATE_SQL = """
UPDATE people_profile.education SET
    degree           = %s,
    institution      = %s,
    start_year       = %s,
    end_year         = %s,
    updated_at       = now(),
    updated_by_email = %s
WHERE id = %s AND person_id = %s
RETURNING id, updated_at
"""

_EDU_DELETE_SQL = "DELETE FROM people_profile.education WHERE id = %s AND person_id = %s RETURNING id"

_EMERGENCY_SQL = (
    "SELECT emergency_name, emergency_relation, emergency_phone FROM people_profile.profile WHERE person_id = %s"
)

_ACCESS_LOG_INSERT_SQL = "INSERT INTO people_profile.access_log (viewer_email, person_id, field) VALUES (%s, %s, %s)"


# --------------------------------------------------------------------------- #
# Gate helpers                                                                  #
# --------------------------------------------------------------------------- #


def _take_person_lock(cur: Any, person_id: int) -> None:
    """Serialize all writes for one person. xact-scoped — no unlock call."""
    cur.execute(_LOCK_SQL, (person_id,))
    cur.fetchone()


def breakglass_emails() -> frozenset[str]:
    """Lower-cased break-glass identities, resolved per call (tests setenv).

    PEOPLE_BREAKGLASS_EMAILS is a comma-separated list. Empty string ⇒ no
    break-glass at all (owner-only), which is a valid deployment.
    """
    raw = os.getenv("PEOPLE_BREAKGLASS_EMAILS", _DEFAULT_BREAKGLASS)
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())


def _is_owner_or_breakglass(company_email: Optional[str], ctx: AccessContext) -> bool:
    """Owner, or one named break-glass account. RBAC TIER IS NOT CONSULTED.

    rbac_admin used to short-circuit to True here (TrainingAcademy learner_photo
    precedent), which handed all five admins edit rights over all 1,757
    profiles. Retired 2026-08-06 by Mohan ("rbac cant apply to people at
    all"): a profile's interests, personal email, emergency contact and photo
    are the employee's own, not an operational record an admin curates.

    What replaces it is an IDENTITY allow-list, not a tier — so granting
    someone rbac_admin for VoC work never again grants power over people.
    Deliberate residual: a break-glass reveal still skips the access_log row
    (same branch as owner), so that one account can read next-of-kin
    untraced. Mohan chose this over the audited variant 2026-08-06.
    """
    if bool(company_email) and str(company_email).lower() == ctx.email.lower():
        return True
    return ctx.email.lower() in breakglass_emails()


def _normalise_slack(value: Optional[str]) -> Optional[str]:
    """Store a Slack handle WITHOUT its leading '@'; the UI renders that.

    Users type it both ways. Storing both forms means the search predicate
    matches one and not the other, so the shape is settled here, once, on the
    way in. Empty after stripping is None, not '', so `slack_handle IS NULL`
    stays the single "not set" test.
    """
    if value is None:
        return None
    cleaned = value.strip().lstrip("@").strip()
    return cleaned or None


def _assert_owner_or_breakglass(cur: Any, person_id: int, ctx: AccessContext) -> Optional[str]:
    """404 when the person does not exist; 403 unless owner-or-break-glass.

    Returns company_email for callers that need it.
    """
    cur.execute(_OWNER_SQL, (person_id,))
    row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="person not found")
    company_email = row[0]
    if not _is_owner_or_breakglass(company_email, ctx):
        raise HTTPException(
            status_code=403,
            detail="only the profile owner may edit this profile",
        )
    return company_email


# --------------------------------------------------------------------------- #
# PUT /{person_id}/profile — full upsert                                        #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — response echoes caller-typed profile fields only;
# emergency_* values are NOT echoed (emergency_set boolean instead).
@router.put(
    "/{person_id}/profile",
    response_model=ProfileResponse,
    summary="Upsert self-editable profile fields (owner-or-admin)",
)
def put_profile(
    person_id: int,
    payload: ProfileUpdate,
    ctx: AccessContext = Depends(get_ctx),
) -> ProfileResponse:
    REQ_COUNTER.labels(route="put_profile").inc()
    with REQ_LATENCY.labels(route="put_profile").time():
        with pg_conn() as conn:
            try:
                with conn.cursor() as cur:
                    _take_person_lock(cur, person_id)
                    _assert_owner_or_breakglass(cur, person_id, ctx)
                    cur.execute(
                        _PROFILE_UPSERT_SQL,
                        (
                            person_id,
                            payload.interests,
                            payload.personal_email,
                            payload.mobile_display,
                            payload.office_building,
                            payload.emergency_name,
                            payload.emergency_relation,
                            payload.emergency_phone,
                            _normalise_slack(payload.slack_handle),
                            ctx.email,
                        ),
                    )
                    row = cur.fetchone()
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    updated_at = row[0] if row else datetime.now(tz=timezone.utc)
    return ProfileResponse(
        person_id=person_id,
        interests=payload.interests,
        personal_email=payload.personal_email,
        mobile_display=payload.mobile_display,
        office_building=payload.office_building,
        slack_handle=_normalise_slack(payload.slack_handle),
        emergency_set=any(
            value is not None for value in (payload.emergency_name, payload.emergency_relation, payload.emergency_phone)
        ),
        updated_at=updated_at,
        updated_by_email=ctx.email,
    )


# --------------------------------------------------------------------------- #
# PUT /{person_id}/vehicles — full-list replace (specs/213)                     #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — plates are caller-typed and already visible on the
# composite to every signed-in employee (prd.md A3).
@router.put(
    "/{person_id}/vehicles",
    response_model=VehiclesResponse,
    summary="Replace the vehicle list (owner-or-break-glass)",
)
def put_vehicles(
    person_id: int,
    payload: VehiclesUpdate,
    ctx: AccessContext = Depends(get_ctx),
) -> VehiclesResponse:
    """Replace every vehicle row for this person.

    Same gate as every other people_profile write: owner, or a named
    break-glass identity. RBAC tier grants NOTHING here.

    An empty list is a legitimate "I sold my car" and deletes every row. That
    is safe in a way the emergency contact is NOT (R29): vehicles ride the
    composite, so the client always holds the current list, and a blank
    submission is a choice rather than an absence.
    """
    REQ_COUNTER.labels(route="put_vehicles").inc()
    with REQ_LATENCY.labels(route="put_vehicles").time():
        with pg_conn() as conn:
            try:
                with conn.cursor() as cur:
                    _take_person_lock(cur, person_id)
                    _assert_owner_or_breakglass(cur, person_id, ctx)
                    # Delete + insert inside ONE transaction. A failure between
                    # them rolls back to the previous list rather than leaving
                    # the person with no vehicles.
                    cur.execute(_VEHICLES_DELETE_SQL, (person_id,))
                    for item in payload.vehicles:
                        cur.execute(
                            _VEHICLES_INSERT_SQL,
                            (person_id, item.plate, item.kind, ctx.email),
                        )
                    cur.execute(_VEHICLES_SELECT_SQL, (person_id,))
                    rows = cur.fetchall()
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    return VehiclesResponse(
        person_id=person_id,
        vehicles=[VehicleRow(id=r[0], plate=r[1], kind=r[2]) for r in rows],
        updated_at=datetime.now(tz=timezone.utc),
        updated_by_email=ctx.email,
    )


# --------------------------------------------------------------------------- #
# Work-history CRUD                                                             #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.post(
    "/{person_id}/work-history",
    response_model=WorkHistoryItem,
    summary="Add a work-history row (owner-or-admin; 30-row cap)",
)
def post_work_history(
    person_id: int,
    payload: WorkHistoryUpsert,
    ctx: AccessContext = Depends(get_ctx),
) -> WorkHistoryItem:
    REQ_COUNTER.labels(route="post_work_history").inc()
    with REQ_LATENCY.labels(route="post_work_history").time():
        with pg_conn() as conn:
            try:
                with conn.cursor() as cur:
                    _take_person_lock(cur, person_id)
                    _assert_owner_or_breakglass(cur, person_id, ctx)
                    cur.execute(_WH_COUNT_SQL, (person_id,))
                    count_row = cur.fetchone()
                    if count_row is not None and int(count_row[0]) >= ROW_CAP:
                        raise HTTPException(status_code=409, detail=f"work history is capped at {ROW_CAP} rows")
                    cur.execute(
                        _WH_INSERT_SQL,
                        (
                            person_id,
                            payload.is_NorthstarOps,
                            payload.title,
                            payload.org_name,
                            payload.area_of_work,
                            payload.reported_to,
                            payload.start_month,
                            payload.end_month,
                            ctx.email,
                        ),
                    )
                    row = cur.fetchone()
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    return WorkHistoryItem(
        id=int(row[0]),
        person_id=person_id,
        is_NorthstarOps=payload.is_NorthstarOps,
        title=payload.title,
        org_name=payload.org_name,
        area_of_work=payload.area_of_work,
        reported_to=payload.reported_to,
        start_month=payload.start_month,
        end_month=payload.end_month,
        updated_at=row[1],
        updated_by_email=ctx.email,
    )


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.put(
    "/{person_id}/work-history/{item_id}",
    response_model=WorkHistoryItem,
    summary="Replace a work-history row (owner-or-admin)",
)
def put_work_history(
    person_id: int,
    item_id: int,
    payload: WorkHistoryUpsert,
    ctx: AccessContext = Depends(get_ctx),
) -> WorkHistoryItem:
    REQ_COUNTER.labels(route="put_work_history").inc()
    with REQ_LATENCY.labels(route="put_work_history").time():
        with pg_conn() as conn:
            try:
                with conn.cursor() as cur:
                    _take_person_lock(cur, person_id)
                    _assert_owner_or_breakglass(cur, person_id, ctx)
                    cur.execute(
                        _WH_UPDATE_SQL,
                        (
                            payload.is_NorthstarOps,
                            payload.title,
                            payload.org_name,
                            payload.area_of_work,
                            payload.reported_to,
                            payload.start_month,
                            payload.end_month,
                            ctx.email,
                            item_id,
                            person_id,
                        ),
                    )
                    row = cur.fetchone()
                    if row is None:
                        raise HTTPException(status_code=404, detail="work history item not found")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    return WorkHistoryItem(
        id=int(row[0]),
        person_id=person_id,
        is_NorthstarOps=payload.is_NorthstarOps,
        title=payload.title,
        org_name=payload.org_name,
        area_of_work=payload.area_of_work,
        reported_to=payload.reported_to,
        start_month=payload.start_month,
        end_month=payload.end_month,
        updated_at=row[1],
        updated_by_email=ctx.email,
    )


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.delete(
    "/{person_id}/work-history/{item_id}",
    response_model=DeleteResponse,
    summary="Delete a work-history row (owner-or-admin)",
)
def delete_work_history(
    person_id: int,
    item_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> DeleteResponse:
    REQ_COUNTER.labels(route="delete_work_history").inc()
    with REQ_LATENCY.labels(route="delete_work_history").time():
        with pg_conn() as conn:
            try:
                with conn.cursor() as cur:
                    _take_person_lock(cur, person_id)
                    _assert_owner_or_breakglass(cur, person_id, ctx)
                    cur.execute(_WH_DELETE_SQL, (item_id, person_id))
                    row = cur.fetchone()
                    if row is None:
                        raise HTTPException(status_code=404, detail="work history item not found")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    return DeleteResponse(deleted=True, id=int(row[0]))


# --------------------------------------------------------------------------- #
# Education CRUD                                                                #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.post(
    "/{person_id}/education",
    response_model=EducationItem,
    summary="Add an education row (owner-or-admin; 30-row cap)",
)
def post_education(
    person_id: int,
    payload: EducationUpsert,
    ctx: AccessContext = Depends(get_ctx),
) -> EducationItem:
    REQ_COUNTER.labels(route="post_education").inc()
    with REQ_LATENCY.labels(route="post_education").time():
        with pg_conn() as conn:
            try:
                with conn.cursor() as cur:
                    _take_person_lock(cur, person_id)
                    _assert_owner_or_breakglass(cur, person_id, ctx)
                    cur.execute(_EDU_COUNT_SQL, (person_id,))
                    count_row = cur.fetchone()
                    if count_row is not None and int(count_row[0]) >= ROW_CAP:
                        raise HTTPException(status_code=409, detail=f"education is capped at {ROW_CAP} rows")
                    cur.execute(
                        _EDU_INSERT_SQL,
                        (
                            person_id,
                            payload.degree,
                            payload.institution,
                            payload.start_year,
                            payload.end_year,
                            ctx.email,
                        ),
                    )
                    row = cur.fetchone()
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    return EducationItem(
        id=int(row[0]),
        person_id=person_id,
        degree=payload.degree,
        institution=payload.institution,
        start_year=payload.start_year,
        end_year=payload.end_year,
        updated_at=row[1],
        updated_by_email=ctx.email,
    )


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.put(
    "/{person_id}/education/{item_id}",
    response_model=EducationItem,
    summary="Replace an education row (owner-or-admin)",
)
def put_education(
    person_id: int,
    item_id: int,
    payload: EducationUpsert,
    ctx: AccessContext = Depends(get_ctx),
) -> EducationItem:
    REQ_COUNTER.labels(route="put_education").inc()
    with REQ_LATENCY.labels(route="put_education").time():
        with pg_conn() as conn:
            try:
                with conn.cursor() as cur:
                    _take_person_lock(cur, person_id)
                    _assert_owner_or_breakglass(cur, person_id, ctx)
                    cur.execute(
                        _EDU_UPDATE_SQL,
                        (
                            payload.degree,
                            payload.institution,
                            payload.start_year,
                            payload.end_year,
                            ctx.email,
                            item_id,
                            person_id,
                        ),
                    )
                    row = cur.fetchone()
                    if row is None:
                        raise HTTPException(status_code=404, detail="education item not found")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    return EducationItem(
        id=int(row[0]),
        person_id=person_id,
        degree=payload.degree,
        institution=payload.institution,
        start_year=payload.start_year,
        end_year=payload.end_year,
        updated_at=row[1],
        updated_by_email=ctx.email,
    )


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.delete(
    "/{person_id}/education/{item_id}",
    response_model=DeleteResponse,
    summary="Delete an education row (owner-or-admin)",
)
def delete_education(
    person_id: int,
    item_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> DeleteResponse:
    REQ_COUNTER.labels(route="delete_education").inc()
    with REQ_LATENCY.labels(route="delete_education").time():
        with pg_conn() as conn:
            try:
                with conn.cursor() as cur:
                    _take_person_lock(cur, person_id)
                    _assert_owner_or_breakglass(cur, person_id, ctx)
                    cur.execute(_EDU_DELETE_SQL, (item_id, person_id))
                    row = cur.fetchone()
                    if row is None:
                        raise HTTPException(status_code=404, detail="education item not found")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    return DeleteResponse(deleted=True, id=int(row[0]))


# --------------------------------------------------------------------------- #
# POST /{person_id}/emergency/reveal — audited emergency-contact reveal        #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — reveal IS the audited exemption path; every
# non-owner/non-admin reveal writes one people_profile.access_log row.
@router.post(
    "/{person_id}/emergency/reveal",
    response_model=EmergencyRevealResponse,
    summary="Reveal emergency contact (signed-in; non-owner access audit-logged)",
)
def reveal_emergency(
    person_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> EmergencyRevealResponse:
    REQ_COUNTER.labels(route="reveal_emergency").inc()
    with REQ_LATENCY.labels(route="reveal_emergency").time():
        with pg_conn() as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(_OWNER_SQL, (person_id,))
                    owner_row = cur.fetchone()
                    if owner_row is None:
                        raise HTTPException(status_code=404, detail="person not found")
                    cur.execute(_EMERGENCY_SQL, (person_id,))
                    emergency = cur.fetchone()
                    if emergency is None or all(value is None for value in emergency):
                        raise HTTPException(status_code=404, detail="emergency contact not set")
                    if not _is_owner_or_breakglass(owner_row[0], ctx):
                        # Non-owner view: exactly one audit row per reveal.
                        cur.execute(_ACCESS_LOG_INSERT_SQL, (ctx.email, person_id, "emergency_contact"))
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    REVEAL_COUNTER.inc()
    return EmergencyRevealResponse(
        emergency_name=emergency[0],
        emergency_relation=emergency[1],
        emergency_phone=emergency[2],
    )
