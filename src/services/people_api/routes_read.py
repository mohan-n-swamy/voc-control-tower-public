"""people_api C4 — read surface: /me, /search, /{person_id} composite.

Spec: specs/210-phone-book (lld.md §2 + design/phonebook-data-contract.md).

Hard rules implemented here (binding — do not relax):
- Search: q min 3 chars, ``%`` / ``_`` / ``\\`` escaped (M25
  routes_search.py pattern) paired with ``ESCAPE '\\'`` in SQL,
  ``LIMIT 50``, ``status='active'`` only.
- Composite: override-else-spine resolution (people_profile.profile
  beats people.employee); mobile sentinel '0000000000' -> null;
  birthday / work anniversary are day+month ONLY via
  ``TRIM(to_char(.., 'DD Month'))`` — the raw date_of_birth NEVER
  enters the payload; emergency contact is ``emergency_set`` bool ONLY
  (values live behind POST /{person_id}/emergency/reveal — C6);
  synthetic spine current-role row FIRST in work_history
  (source='spine'); handle = split_part(company_email,'@',1) || '@'
  (null company_email -> null handle); can_edit = owner-or-admin
  (UI hint only — writes re-check server-side in C6).
"""

from __future__ import annotations

import re
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from src.services.people_api.deps import get_ctx, pg_conn
from src.services.people_api.routes_write import _is_owner_or_breakglass
from src.services.people_api.schemas import (
    AlumniResponse,
    MeResponse,
    PersonComposite,
    SearchResponse,
)
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/v1/people", tags=["people_read"])

# Darwinbox placeholder for "no mobile on file" — must render as null,
# never as a dialable-looking number (design/phonebook-data-contract.md).
SENTINEL_MOBILE = "0000000000"

# A mobile fragment shorter than this matches too much to be a search. Four is
# the shortest run that meaningfully narrows a 6,000-person directory.
MOBILE_MIN_DIGITS = 4


def _escape_like(s: str) -> str:
    """Escape SQL LIKE/ILIKE wildcards so user input cannot inject a pattern.

    Order matters: escape backslash first, then ``%`` and ``_``. Pair with
    ``ESCAPE '\\'`` in the SQL clause (M25 routes_search.py precedent —
    without this q='%' becomes '%%%' and matches every active employee:
    table-scan DoS).
    """
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _photo_url(storage_key: Optional[str]) -> Optional[str]:
    """people_profile.photo.storage_key -> served URL (lld §2 URL space)."""
    if not storage_key:
        return None
    return f"/v1/people/photo/file/{storage_key}"


def _resolve_mobile(mobile_display: Optional[str], mobile_e164_10: Optional[str]) -> Optional[str]:
    """Override-else-spine mobile resolution with sentinel blanking.

    people_profile.profile.mobile_display (self-filled) wins; else the
    spine people.employee.mobile_e164_10 — where Darwinbox's
    '0000000000' placeholder means 'not available' and must be null.
    """
    display = (mobile_display or "").strip()
    if display:
        return display
    spine = (mobile_e164_10 or "").strip()
    if not spine or spine == SENTINEL_MOBILE:
        return None
    return spine


# --------------------------------------------------------------------------- #
# SQL — only columns granted to voc_people in mig 195 (lld §1)                  #
# --------------------------------------------------------------------------- #

_ME_SQL = """
    SELECT person_id
      FROM people.employee
     WHERE company_email IS NOT NULL
       AND lower(company_email) = lower(%s)
     ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'pending' THEN 1 ELSE 2 END,
              person_id
     LIMIT 1
"""

# specs/213 — seven identifiers: name, email, designation, site, Slack handle,
# mobile digits, vehicle plate. Named parameters, because eleven positional
# placeholders across six predicates is how a mismatch gets shipped.
#
# Four properties this query must keep, each with a test in test_read.py:
#
#   1. ESCAPE '\' pairs with EVERY predicate. _escape_like alone is not enough:
#      without the escape clause a literal '%' still behaves as a wildcard.
#      This is the M25 wildcard-escape DoS fix applied to five new predicates.
#   2. The mobile branch fires ONLY for a phone-shaped query: no letters, and
#      at least MOBILE_MIN_DIGITS digits. Keying it on "any digits present"
#      was wrong in a way only real data showed: the plate query 'KA01AB'
#      yields digits '01', which matched every mobile containing '01', and
#      those eight alphabetical false hits filled LIMIT 8 and evicted the
#      actual plate owner. The plate branch is likewise disabled when the
#      query has no alphanumerics at all.
#   3. matched_plate is a scalar from a LIMIT 1 LATERAL, so it is non-null only
#      when the plate predicate actually matched. A row reached by name carries
#      NULL and discloses nothing about that person's vehicles.
#   4. The Darwinbox sentinel '0000000000' is excluded from MATCHING, not just
#      from display. _resolve_mobile nulls it on the way out, but the raw value
#      is still in the column, so without NULLIF a query of '000' would match
#      every employee with no mobile on file.
_SEARCH_SQL = r"""
    SELECT e.person_id,
           TRIM(e.first_name || ' ' || e.last_name)                    AS full_name,
           CASE WHEN e.company_email IS NOT NULL
                THEN split_part(e.company_email, '@', 1) || '@' END    AS handle,
           NULLIF(regexp_replace(COALESCE(e.designation, ''),
                                 '\s*\([A-Z]+_\d+\)$', ''), '')        AS designation,
           split_part(e.departments_hierarchy, '|', 1)                 AS department,
           e.office_city,
           ph.storage_key,
           pr.mobile_display,
           e.mobile_e164_10,
           pr.slack_handle,
           v.plate                                                     AS matched_plate
      FROM people.employee e
      LEFT JOIN people_profile.photo   ph ON ph.person_id = e.person_id
      LEFT JOIN people_profile.profile pr ON pr.person_id = e.person_id
      LEFT JOIN LATERAL (
            SELECT vv.plate
              FROM people_profile.vehicle vv
             WHERE vv.person_id = e.person_id
               AND %(plate_digits)s <> ''
               AND vv.plate_normalised LIKE %(plate_pattern)s ESCAPE '\'
             ORDER BY vv.id
             LIMIT 1
      ) v ON TRUE
     WHERE e.status = 'active'
       AND ( (e.first_name || ' ' || e.last_name)            ILIKE %(name_pattern)s  ESCAPE '\'
          OR e.company_email                                 ILIKE %(email_pattern)s ESCAPE '\'
          OR NULLIF(regexp_replace(COALESCE(e.designation,''),
                    '\s*\([A-Z]+_\d+\)$',''),'')             ILIKE %(name_pattern)s  ESCAPE '\'
          OR e.office_city                                   ILIKE %(name_pattern)s  ESCAPE '\'
          OR pr.slack_handle                                 ILIKE %(name_pattern)s  ESCAPE '\'
          OR ( %(mobile_ok)s AND (
                 regexp_replace(COALESCE(pr.mobile_display,''), '\D', '', 'g')
                     LIKE %(digits_pattern)s ESCAPE '\'
              OR regexp_replace(COALESCE(NULLIF(e.mobile_e164_10, '0000000000'), ''),
                                '\D', '', 'g')
                     LIKE %(digits_pattern)s ESCAPE '\'
             ))
          OR v.plate IS NOT NULL )
     -- A genuine identifier match must never be evicted by the cap. Plate
     -- matches rank first, then a name that STARTS with the query, then
     -- alphabetical. Without this, ORDER BY full_name alone let eight
     -- incidental matches push the actual plate owner off an 8-row page.
     ORDER BY (v.plate IS NOT NULL) DESC,
              ((e.first_name || ' ' || e.last_name) ILIKE %(prefix_pattern)s ESCAPE '\') DESC,
              full_name ASC, e.person_id ASC
     LIMIT 8
"""

# dob-guard: date_of_birth appears EXACTLY once below — inside to_char(...) —
# so the year can never reach the payload (test_read.py asserts the count).
# to_char(NULL, ..) and TRIM(NULL) are NULL, so no CASE WHEN wrapper is needed.
_COMPOSITE_SQL = r"""
    SELECT e.person_id,
           e.darwinbox_employee_id,
           TRIM(e.first_name || ' ' || e.last_name)                    AS full_name,
           CASE WHEN e.company_email IS NOT NULL
                THEN split_part(e.company_email, '@', 1) || '@' END    AS handle,
           NULLIF(regexp_replace(COALESCE(e.designation, ''),
                                 '\s*\([A-Z]+_\d+\)$', ''), '')        AS designation,
           split_part(e.departments_hierarchy, '|', 1)                 AS department,
           e.sub_function,
           e.office_city,
           e.company_email,
           e.date_of_joining,
           e.status,
           pr.mobile_display,
           e.mobile_e164_10,
           COALESCE(NULLIF(pr.personal_email, ''), e.personal_email)   AS personal_email,
           pr.office_building,
           COALESCE(pr.interests, '{}'::text[])                        AS interests,
           (pr.emergency_name IS NOT NULL
            OR pr.emergency_relation IS NOT NULL
            OR pr.emergency_phone IS NOT NULL)                         AS emergency_set,
           TRIM(to_char(e.date_of_birth, 'DD Month'))                  AS birthday_day_month,
           TRIM(to_char(e.date_of_joining, 'DD Month'))                AS work_anniversary_day_month,
           CASE WHEN e.date_of_joining IS NOT NULL
                THEN GREATEST(date_part('year',
                     age(CURRENT_DATE, e.date_of_joining))::int, 0) END AS years_at_org,
           ph.storage_key,
           h.manager_resolved_name,
           -- specs/213. APPENDED LAST on purpose: the caller unpacks this row
           -- positionally, so a column inserted anywhere above would silently
           -- shift every field after it.
           pr.slack_handle
      FROM people.employee e
      LEFT JOIN people_profile.profile pr ON pr.person_id = e.person_id
      LEFT JOIN people_profile.photo   ph ON ph.person_id = e.person_id
      LEFT JOIN people.hierarchy_v     h  ON h.person_id  = e.person_id
     WHERE e.person_id = %s
       AND e.status = 'active'
"""

_WORK_HISTORY_SQL = """
    SELECT id, is_NorthstarOps, title, org_name, area_of_work, reported_to,
           start_month, end_month
      FROM people_profile.work_history
     WHERE person_id = %s
     ORDER BY start_month DESC, id DESC
"""

_EDUCATION_SQL = """
    SELECT id, degree, institution, start_year, end_year
      FROM people_profile.education
     WHERE person_id = %s
     ORDER BY COALESCE(end_year, 9999) DESC, id DESC
"""

# specs/213. plate_normalised is deliberately NOT selected: it is a search key,
# and shipping it would invite a client to match on it and drift from the SQL.
_VEHICLES_SQL = """
    SELECT id, plate, kind
      FROM people_profile.vehicle
     WHERE person_id = %s
     ORDER BY id
"""

_BADGES_SQL = """
    SELECT g.grant_id, t.type_id, t.slug, t.name, t.family, t.graphic_url,
           t.hover_template, g.period, g.position, g.source
      FROM people_profile.badge_grant g
      JOIN people_profile.badge_type t ON t.type_id = g.type_id
     WHERE g.person_id = %s
     ORDER BY
       CASE WHEN g.period ~ '^Q[1-4]-20[0-9]{2}$'
         THEN substring(g.period from 4)::int * 10
              + substring(g.period from 2 for 1)::int
         ELSE 0
       END DESC,
       g.granted_at DESC,
       g.grant_id DESC
"""


# --------------------------------------------------------------------------- #
# GET /v1/people/me                                                             #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.get(
    "/me",
    summary="Resolve the signed-in user's person_id (X-Auth-Email -> spine)",
)
def get_me(ctx: AccessContext = Depends(get_ctx)) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_ME_SQL, (ctx.email,))
            row = cur.fetchone()
    if row is None:
        # Contract (lld §2): no spine row -> 404 "profile not found";
        # the UI renders its dedicated empty state — never guess a person.
        raise HTTPException(status_code=404, detail="profile not found")
    return {"person_id": row[0]}


# --------------------------------------------------------------------------- #
# GET /v1/people/search                                                         #
# --------------------------------------------------------------------------- #


@router.get(
    "/search",
    summary="Active-people search — name ILIKE %q% OR email ILIKE q%, LIMIT 50",
    response_model=SearchResponse,
)
def search_people(
    q: str = Query(
        ...,
        min_length=3,
        max_length=128,
        description="Min 3 chars; %/_/\\ are escaped server-side.",
    ),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    _ = ctx  # auth-gated read; no per-tier shaping on the search surface
    q_token = q.strip()
    if len(q_token) < 3:
        raise HTTPException(
            status_code=400,
            detail="q must contain at least 3 non-whitespace characters",
        )
    safe = _escape_like(q_token)
    # Digits only. An empty string disables the mobile branch entirely, so an
    # alphabetic query never degrades into LIKE '%%' over every mobile.
    digits = re.sub(r"\D", "", q_token)
    # A mobile search is a NUMERIC query. Letters in the token mean the user is
    # searching a plate, a name or a handle, and the digits inside it are
    # incidental: 'KA01AB' must not be read as a search for '01'.
    mobile_ok = bool(digits) and len(digits) >= MOBILE_MIN_DIGITS and not re.search(r"[A-Za-z]", q_token)
    # Alphanumerics only, upper-cased — the same shape the plate_normalised
    # generated column produces (migration 196), and the same shape
    # normalisePlate produces in TypeScript. All three must agree (R17).
    plate_digits = re.sub(r"[^A-Za-z0-9]", "", q_token).upper()
    params = {
        "name_pattern": f"%{safe}%",
        "email_pattern": f"{safe}%",
        "digits": digits,
        "mobile_ok": mobile_ok,
        "digits_pattern": f"%{_escape_like(digits)}%",
        "prefix_pattern": f"{safe}%",
        "plate_digits": plate_digits,
        "plate_pattern": f"%{_escape_like(plate_digits)}%",
    }
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_SEARCH_SQL, params)
            rows = cur.fetchall()
    results = [
        {
            "person_id": r[0],
            "full_name": r[1],
            "handle": r[2],
            "designation": r[3],
            "department": r[4],
            "office_city": r[5],
            "photo_url": _photo_url(r[6]),
            "mobile": _resolve_mobile(r[7], r[8]),
            "slack_handle": r[9],
            "matched_plate": r[10],
        }
        for r in rows
    ]
    return {"results": results}


# --------------------------------------------------------------------------- #
# GET /v1/people/by-handle/{handle} — resolve an email local-part to a person   #
#                                                                               #
# DECLARED BEFORE /{person_id}, same reason as /alumni: FastAPI matches in      #
# declaration order and the int route would swallow this one.                   #
# --------------------------------------------------------------------------- #

# Scoped to ACTIVE on purpose. Handles are unique among active people (probed
# 2026-08-13: 1,748 active, 1,748 distinct handles, 0 duplicates) but NOT across
# all statuses: 8 local-parts repeat once exited rows are included, from rejoins
# and reused names. Without this filter a rejoiner makes their own URL ambiguous.
_BY_HANDLE_SQL = """
    SELECT person_id
      FROM people.employee
     WHERE status = 'active'
       AND company_email IS NOT NULL
       AND lower(split_part(company_email, '@', 1)) = lower(%s)
     ORDER BY person_id
     LIMIT 1
"""


# pii-mask: not-applicable — returns a single integer id, no personal fields.
@router.get(
    "/by-handle/{handle}",
    summary="Resolve an email local-part (e.g. alex.r) to a person_id",
    response_model=MeResponse,
)
def person_by_handle(
    handle: str = Path(..., min_length=1, max_length=128),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    _ = ctx  # signed-in read
    token = handle.strip().lstrip("@")
    if not token:
        raise HTTPException(status_code=404, detail="handle not found")
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_BY_HANDLE_SQL, (token,))
            row = cur.fetchone()
    if row is None:
        # 404 rather than a guess: the UI renders its dedicated empty state.
        raise HTTPException(status_code=404, detail=f"handle={handle!r} not found")
    return {"person_id": row[0]}


# --------------------------------------------------------------------------- #
# GET /v1/people/alumni — former employees, for the edit-mode manager select    #
#                                                                               #
# DECLARED BEFORE /{person_id} ON PURPOSE. FastAPI matches routes in            #
# declaration order, and /{person_id} would otherwise swallow /alumni and try   #
# to parse "alumni" as an int, returning 422 instead of this list.              #
# --------------------------------------------------------------------------- #


# Former employees only. Exit YEAR only, and no contact fields at all: this
# feeds a dropdown of names, and an ex-employee's phone or email is not
# something a directory search should hand out.
_ALUMNI_SQL = r"""
    SELECT TRIM(e.first_name || ' ' || e.last_name)                    AS full_name,
           NULLIF(regexp_replace(COALESCE(e.designation, ''),
                                 '\s*\([A-Z]+_\d+\)$', ''), '')        AS designation,
           date_part('year', e.date_of_exit)::int                      AS left_year
      FROM people.employee e
     WHERE e.status <> 'active'
       AND (e.first_name || ' ' || e.last_name) ILIKE %(name_pattern)s ESCAPE '\'
     ORDER BY e.date_of_exit DESC NULLS LAST, full_name ASC
     LIMIT 20
"""


# pii-mask: not-applicable — name, designation and exit YEAR only. No contact
# field, no date of birth, no exact exit date. Nothing here is tier-shaped.
@router.get(
    "/alumni",
    summary="Former employees matching q — name, designation, exit year only",
    response_model=AlumniResponse,
)
def search_alumni(
    q: str = Query(..., min_length=2, max_length=128),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    _ = ctx  # signed-in read; no per-tier shaping
    q_token = q.strip()
    if len(q_token) < 2:
        raise HTTPException(
            status_code=400,
            detail="q must contain at least 2 non-whitespace characters",
        )
    params = {"name_pattern": f"%{_escape_like(q_token)}%"}
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_ALUMNI_SQL, params)
            rows = cur.fetchall()
    return {"results": [{"full_name": r[0], "designation": r[1], "left_year": r[2]} for r in rows]}


# --------------------------------------------------------------------------- #
# GET /v1/people/{person_id} — composite                                        #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.get(
    "/{person_id}",
    summary="Person composite — spine + profile overrides + history + education",
    response_model=PersonComposite,
)
def get_person(
    person_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_COMPOSITE_SQL, (person_id,))
            row = cur.fetchone()
            if row is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"person_id={person_id} not found",
                )
            cur.execute(_WORK_HISTORY_SQL, (person_id,))
            wh_rows = cur.fetchall()
            cur.execute(_EDUCATION_SQL, (person_id,))
            edu_rows = cur.fetchall()
            cur.execute(_VEHICLES_SQL, (person_id,))
            veh_rows = cur.fetchall()
            cur.execute(_BADGES_SQL, (person_id,))
            badge_rows = cur.fetchall()

    (
        pid,
        darwinbox_employee_id,
        full_name,
        handle,
        designation,
        department,
        sub_function,
        office_city,
        company_email,
        date_of_joining,
        status,
        mobile_display,
        mobile_e164_10,
        personal_email,
        office_building,
        interests,
        emergency_set,
        birthday_day_month,
        work_anniversary_day_month,
        years_at_org,
        photo_key,
        manager_resolved_name,
        slack_handle,
    ) = row

    # UI hint only — writes re-check server-side. Must mirror the write gate
    # exactly (routes_write._is_owner_or_breakglass), or the UI offers Edit
    # buttons that 403 on save. RBAC tier is NOT part of the rule: an
    # rbac_admin check here previously lit up Edit on all 1,757 profiles for
    # five accounts. Retired 2026-08-06.
    can_edit = _is_owner_or_breakglass(company_email, ctx)

    # Synthetic spine current-role row FIRST (source='spine', read-only):
    # spine designation + date_of_joining + hierarchy_v.manager_resolved_name
    # per design/phonebook-data-contract.md §Work history.
    work_history: list[dict[str, Any]] = [
        {
            "id": None,
            "source": "spine",
            "is_NorthstarOps": True,
            "title": designation or "",
            "org_name": "NorthstarOps",
            "area_of_work": sub_function,
            "reported_to": manager_resolved_name,
            "start_month": date_of_joining,
            "end_month": None,
        }
    ]
    work_history += [
        {
            "id": r[0],
            "source": "profile",
            "is_NorthstarOps": r[1],
            "title": r[2],
            "org_name": r[3],
            "area_of_work": r[4],
            "reported_to": r[5],
            "start_month": r[6],
            "end_month": r[7],
        }
        for r in wh_rows
    ]
    education = [
        {
            "id": r[0],
            "degree": r[1],
            "institution": r[2],
            "start_year": r[3],
            "end_year": r[4],
        }
        for r in edu_rows
    ]
    vehicles = [{"id": r[0], "plate": r[1], "kind": r[2]} for r in veh_rows]
    badges = [
        {
            "grant_id": r[0],
            "type_id": r[1],
            "slug": r[2],
            "name": r[3],
            "family": r[4],
            "graphic_url": r[5],
            "hover_text": (r[6] or "Awarded {name} for {period}")
            .replace("{name}", r[3])
            .replace("{period}", (r[7] or "").strip() or "the period"),
            "period": r[7] or None,
            "position": r[8],
            "source": r[9],
            "is_tiger": str(r[2]).startswith("tiger-"),
        }
        for r in badge_rows
    ]

    return {
        "person_id": pid,
        "darwinbox_employee_id": darwinbox_employee_id,
        "full_name": full_name,
        "handle": handle,
        "designation": designation,
        "department": department,
        "sub_function": sub_function,
        "office_city": office_city,
        "office_building": office_building,
        "company_email": company_email,
        "personal_email": personal_email,
        "mobile": _resolve_mobile(mobile_display, mobile_e164_10),
        "date_of_joining": date_of_joining,
        "birthday_day_month": birthday_day_month,
        "work_anniversary_day_month": work_anniversary_day_month,
        "years_at_org": years_at_org,
        "status": status,
        "interests": list(interests or []),
        "emergency_set": bool(emergency_set),
        "photo_url": _photo_url(photo_key),
        "can_edit": can_edit,
        "work_history": work_history,
        "education": education,
        "slack_handle": slack_handle,
        "vehicles": vehicles,
        "badges": badges,
    }
