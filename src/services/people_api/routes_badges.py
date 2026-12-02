"""people_api badge surface — catalog, request queue, grants.

Spec 214. Writes that grant or revoke are break-glass only
(routes_write.breakglass_emails). Submit is any signed-in employee.
RBAC tier is never consulted.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from src.lib.photo_store import (
    PhotoTooLargeError,
    decode_photo,
    new_storage_key,
    photo_path,
    write_photo_atomic,
)
from src.services.people_api.badge_mail import admin_email, notify_badge_admin
from src.services.people_api.deps import get_ctx, pg_conn
from src.services.people_api.routes_write import breakglass_emails
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/v1/people/badges", tags=["people_badges"])
logger = logging.getLogger("people-api.badges")

ORG_EMAIL = re.compile(r"^[a-z0-9._%+\-]+@ops\.example\.org$")
Family = Literal["award", "launch", "certification", "accomplishment"]
WHY_CAP = 200
NAME_CAP = 80
HOVER_CAP = 200
PERIOD_CAP = 40

_DEFAULT_GRAPHIC_DIR = "/var/lib/people/badge-graphics"


def _graphic_dir() -> Path:
    return Path(os.getenv("PEOPLE_BADGE_GRAPHIC_DIR", _DEFAULT_GRAPHIC_DIR))


def _is_breakglass(ctx: AccessContext) -> bool:
    return ctx.email.lower() in breakglass_emails()


def _require_breakglass(ctx: AccessContext) -> None:
    if not _is_breakglass(ctx):
        raise HTTPException(status_code=403, detail="badge admin only")


def parse_org_emails(raw: str) -> tuple[list[str], list[str]]:
    """Split a comma/semicolon/newline list. Returns (valid, invalid).

    Valid means @ops.example.org after trim+lower. Duplicates are dropped
    from the valid list, first-seen order kept.
    """
    tokens = [part.strip().lower() for part in re.split(r"[,;\n]+", raw or "") if part.strip()]
    good: list[str] = []
    bad: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        if ORG_EMAIL.fullmatch(token):
            if token not in seen:
                good.append(token)
                seen.add(token)
        else:
            bad.append(token)
    return good, bad


def render_hover(template: str, name: str, period: str | None) -> str:
    period_text = (period or "").strip() or "the period"
    return template.replace("{name}", name).replace("{period}", period_text)


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug or "badge"


def _store_graphic(graphic_data: str, content_type: str) -> str:
    try:
        raw = decode_photo(graphic_data, content_type)
    except PhotoTooLargeError as exc:
        raise HTTPException(status_code=413, detail="graphic exceeds 2 MiB") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    key = new_storage_key(content_type)
    write_photo_atomic(raw, key, _graphic_dir())
    return key


# --------------------------------------------------------------------------- #
# Bodies                                                                        #
# --------------------------------------------------------------------------- #


class BadgeRequestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    existing_type_id: Optional[int] = None
    proposed_name: Optional[str] = Field(default=None, max_length=NAME_CAP)
    proposed_family: Optional[Family] = None
    proposed_hover_template: Optional[str] = Field(default=None, max_length=HOVER_CAP)
    graphic_data: Optional[str] = None
    graphic_content_type: Optional[Literal["image/jpeg", "image/png"]] = None
    recipients_csv: str
    period: Optional[str] = Field(default=None, max_length=PERIOD_CAP)
    why: Optional[str] = Field(default=None, max_length=WHY_CAP)


class HoldersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recipients_csv: str
    period: Optional[str] = Field(default=None, max_length=PERIOD_CAP)


# --------------------------------------------------------------------------- #
# SQL                                                                           #
# --------------------------------------------------------------------------- #


_TYPES_SQL = """
SELECT t.type_id, t.slug, t.name, t.family, t.graphic_url, t.hover_template,
       (SELECT COUNT(DISTINCT g.person_id)
          FROM people_profile.badge_grant g WHERE g.type_id = t.type_id) AS people,
       (SELECT COUNT(*)
          FROM people_profile.badge_grant g WHERE g.type_id = t.type_id) AS grants
  FROM people_profile.badge_type t
 ORDER BY t.family, t.name
"""

_HOLDERS_SQL = """
SELECT g.grant_id, g.employee_email, g.person_id, g.period, g.position, g.source,
       g.granted_at,
       TRIM(BOTH FROM COALESCE(e.first_name, '') || ' ' || COALESCE(e.last_name, ''))
  FROM people_profile.badge_grant g
  JOIN people.employee e ON e.person_id = g.person_id
 WHERE g.type_id = %s
 ORDER BY g.granted_at DESC, g.grant_id DESC
"""

_PENDING_SQL = """
SELECT r.request_id, r.requester_email, r.existing_type_id, r.proposed_name,
       r.proposed_family, r.proposed_hover_template, r.graphic_storage_key,
       r.recipients_csv, r.period, r.why, r.status, r.created_at,
       t.name, t.family, t.hover_template, t.graphic_url
  FROM people_profile.badge_request r
  LEFT JOIN people_profile.badge_type t ON t.type_id = r.existing_type_id
 WHERE r.status = 'pending'
 ORDER BY r.created_at ASC, r.request_id ASC
"""

_RESOLVE_SQL = """
SELECT person_id, lower(company_email),
       TRIM(BOTH FROM COALESCE(first_name, '') || ' ' || COALESCE(last_name, ''))
  FROM people.employee
 WHERE status = 'active'
   AND lower(company_email) = ANY(%s)
"""

_GRANT_INSERT = """
INSERT INTO people_profile.badge_grant
  (type_id, employee_email, person_id, period, position, source, granted_by_email)
VALUES (%s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (type_id, employee_email, period) DO NOTHING
RETURNING grant_id
"""


def _type_out(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "type_id": row[0],
        "slug": row[1],
        "name": row[2],
        "family": row[3],
        "graphic_url": row[4],
        "hover_template": row[5],
        "is_tiger": str(row[1]).startswith("tiger-"),
        "holder_people": row[6],
        "holder_grants": row[7],
    }


def _resolve(cur: Any, emails: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    if not emails:
        return [], []
    cur.execute(_RESOLVE_SQL, (emails,))
    found = {str(r[1]): {"person_id": r[0], "email": r[1], "full_name": r[2] or r[1]} for r in cur.fetchall()}
    resolvable = [found[e] for e in emails if e in found]
    unresolved = [e for e in emails if e not in found]
    return resolvable, unresolved


# --------------------------------------------------------------------------- #
# Routes                                                                        #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.get("/admin")
def badge_admin_status(ctx: AccessContext = Depends(get_ctx)) -> dict[str, Any]:
    return {"is_admin": _is_breakglass(ctx), "admin_email": admin_email()}


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.get("/types")
def list_types(ctx: AccessContext = Depends(get_ctx)) -> dict[str, Any]:
    _ = ctx
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_TYPES_SQL)
            rows = cur.fetchall()
    return {"types": [_type_out(r) for r in rows]}


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.get("/types/{type_id}")
def get_type(
    type_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    _require_breakglass(ctx)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.type_id, t.slug, t.name, t.family, t.graphic_url, t.hover_template,
                       (SELECT COUNT(DISTINCT g.person_id)
                          FROM people_profile.badge_grant g WHERE g.type_id = t.type_id),
                       (SELECT COUNT(*)
                          FROM people_profile.badge_grant g WHERE g.type_id = t.type_id)
                  FROM people_profile.badge_type t
                 WHERE t.type_id = %s
                """,
                (type_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="badge type not found")
            cur.execute(_HOLDERS_SQL, (type_id,))
            holders = cur.fetchall()
    return {
        "type": _type_out(row),
        "holders": [
            {
                "grant_id": h[0],
                "employee_email": h[1],
                "person_id": h[2],
                "period": h[3] or None,
                "position": h[4],
                "source": h[5],
                "granted_at": h[6],
                "full_name": h[7] or h[1],
            }
            for h in holders
        ],
    }


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.get("/requests")
def list_requests(
    ctx: AccessContext = Depends(get_ctx),
    status: str = "pending",
) -> dict[str, Any]:
    _require_breakglass(ctx)
    if status != "pending":
        raise HTTPException(status_code=400, detail="only pending requests are listed")
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_PENDING_SQL)
            rows = cur.fetchall()
            out = []
            for r in rows:
                good, bad = parse_org_emails(r[7])
                resolvable, unresolved = _resolve(cur, good)
                name = r[12] or r[3]
                family = r[13] or r[4]
                hover = r[14] or r[5]
                graphic = r[15]
                if r[6]:
                    graphic = f"/v1/people/badges/graphic/{r[6]}"
                out.append(
                    {
                        "request_id": r[0],
                        "requester_email": r[1],
                        "existing_type_id": r[2],
                        "name": name,
                        "family": family,
                        "hover_template": hover,
                        "graphic_url": graphic,
                        "recipients": good,
                        "invalid_recipients": bad,
                        "resolvable": resolvable,
                        "unresolved": unresolved,
                        "period": r[8] or None,
                        "why": r[9],
                        "status": r[10],
                        "created_at": r[11],
                    }
                )
    return {"requests": out}


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.post("/requests", status_code=201)
def submit_request(
    body: BadgeRequestIn,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    good, bad = parse_org_emails(body.recipients_csv)
    if bad:
        raise HTTPException(
            status_code=400,
            detail="Recipients must be @ops.example.org addresses",
        )
    if not good:
        raise HTTPException(status_code=400, detail="Add at least one NorthstarOps email")
    period = (body.period or "").strip()
    graphic_key = None
    if body.existing_type_id is None:
        if not (body.proposed_name and body.proposed_family and body.proposed_hover_template):
            raise HTTPException(
                status_code=400,
                detail="New type needs a name, family and hover sentence",
            )
        if not body.graphic_data or not body.graphic_content_type:
            raise HTTPException(
                status_code=400,
                detail="New type needs a square JPEG or PNG, 512 x 512, 2 MB or smaller",
            )
        graphic_key = _store_graphic(body.graphic_data, body.graphic_content_type)
    else:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT type_id FROM people_profile.badge_type WHERE type_id = %s",
                    (body.existing_type_id,),
                )
                if cur.fetchone() is None:
                    raise HTTPException(status_code=404, detail="badge type not found")

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO people_profile.badge_request (
                  requester_email, existing_type_id, proposed_name, proposed_family,
                  proposed_hover_template, graphic_storage_key, recipients_csv,
                  period, why
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING request_id
                """,
                (
                    ctx.email.lower(),
                    body.existing_type_id,
                    (body.proposed_name or "").strip() or None,
                    body.proposed_family,
                    (body.proposed_hover_template or "").strip() or None,
                    graphic_key,
                    ", ".join(good),
                    period,
                    (body.why or "").strip() or None,
                ),
            )
            request_id = cur.fetchone()[0]
        conn.commit()

    label = (body.proposed_name or "").strip() or f"type {body.existing_type_id}"
    mailed = notify_badge_admin(
        subject=f"Phone Book badge request #{request_id}: {label}",
        body=(
            f"{ctx.email} requested {label} for {len(good)} "
            f"recipient(s): {', '.join(good)}.\n"
            f"Period: {period or '(none)'}\n"
            f"Accept or reject at #phonebook/badges\n"
        ),
    )
    return {
        "request_id": request_id,
        "status": "pending",
        "recipients": good,
        "mailed": mailed,
        "admin_email": admin_email(),
    }


def _load_pending(cur: Any, request_id: int) -> tuple[Any, ...]:
    cur.execute(
        """
        SELECT request_id, requester_email, existing_type_id, proposed_name,
               proposed_family, proposed_hover_template, graphic_storage_key,
               recipients_csv, period, status
          FROM people_profile.badge_request
         WHERE request_id = %s
         FOR UPDATE
        """,
        (request_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="request not found")
    if row[9] != "pending":
        raise HTTPException(status_code=409, detail=f"request already {row[9]}")
    return row


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.post("/requests/{request_id}/accept")
def accept_request(
    request_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    _require_breakglass(ctx)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            row = _load_pending(cur, request_id)
            type_id = row[2]
            if type_id is None:
                name = row[3]
                slug_base = slugify(name)
                slug = slug_base
                n = 2
                while True:
                    cur.execute(
                        "SELECT 1 FROM people_profile.badge_type WHERE slug = %s",
                        (slug,),
                    )
                    if cur.fetchone() is None:
                        break
                    slug = f"{slug_base}-{n}"
                    n += 1
                key = row[6]
                graphic_url = f"/v1/people/badges/graphic/{key}" if key else ""
                if not graphic_url:
                    raise HTTPException(
                        status_code=409,
                        detail="new type is missing its graphic",
                    )
                cur.execute(
                    """
                    INSERT INTO people_profile.badge_type (
                      slug, name, family, graphic_url, graphic_storage_key,
                      hover_template, created_from_request_id, created_by_email
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING type_id
                    """,
                    (
                        slug,
                        name,
                        row[4],
                        graphic_url,
                        key,
                        row[5],
                        request_id,
                        ctx.email.lower(),
                    ),
                )
                type_id = cur.fetchone()[0]
            good, _bad = parse_org_emails(row[7])
            resolvable, unresolved = _resolve(cur, good)
            period = row[8] or ""
            granted = 0
            for person in resolvable:
                cur.execute(
                    _GRANT_INSERT,
                    (
                        type_id,
                        person["email"],
                        person["person_id"],
                        period,
                        None,
                        "request",
                        ctx.email.lower(),
                    ),
                )
                if cur.fetchone() is not None:
                    granted += 1
            cur.execute(
                """
                UPDATE people_profile.badge_request
                   SET status = 'accepted',
                       unresolved_emails = %s,
                       resolved_at = now(),
                       resolved_by_email = %s
                 WHERE request_id = %s
                """,
                (unresolved, ctx.email.lower(), request_id),
            )
        conn.commit()
    return {
        "request_id": request_id,
        "status": "accepted",
        "type_id": type_id,
        "granted": granted,
        "resolvable": resolvable,
        "unresolved": unresolved,
    }


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.post("/requests/{request_id}/reject")
def reject_request(
    request_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    _require_breakglass(ctx)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            _load_pending(cur, request_id)
            cur.execute(
                """
                UPDATE people_profile.badge_request
                   SET status = 'rejected',
                       resolved_at = now(),
                       resolved_by_email = %s
                 WHERE request_id = %s
                """,
                (ctx.email.lower(), request_id),
            )
        conn.commit()
    return {"request_id": request_id, "status": "rejected"}


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.post("/types/{type_id}/holders")
def add_holders(
    type_id: int,
    body: HoldersIn,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    _require_breakglass(ctx)
    good, bad = parse_org_emails(body.recipients_csv)
    if not good:
        raise HTTPException(status_code=400, detail="Add at least one NorthstarOps email")
    period = (body.period or "").strip()
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT type_id FROM people_profile.badge_type WHERE type_id = %s",
                (type_id,),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404, detail="badge type not found")
            resolvable, unresolved = _resolve(cur, good)
            granted = 0
            for person in resolvable:
                cur.execute(
                    _GRANT_INSERT,
                    (
                        type_id,
                        person["email"],
                        person["person_id"],
                        period,
                        None,
                        "admin_add",
                        ctx.email.lower(),
                    ),
                )
                if cur.fetchone() is not None:
                    granted += 1
        conn.commit()
    return {
        "granted": granted,
        "resolvable": resolvable,
        "unresolved": unresolved,
        "invalid": bad,
    }


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.delete("/grants/{grant_id}")
def remove_grant(
    grant_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> Response:
    _require_breakglass(ctx)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM people_profile.badge_grant WHERE grant_id = %s RETURNING grant_id",
                (grant_id,),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404, detail="grant not found")
        conn.commit()
    return Response(status_code=204)


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.get("/graphic/{storage_key}")
def serve_graphic(
    storage_key: str,
    ctx: AccessContext = Depends(get_ctx),
) -> FileResponse:
    _ = ctx
    try:
        path = photo_path(storage_key, _graphic_dir())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="graphic key invalid") from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail="graphic not found")
    media = "image/png" if storage_key.endswith(".png") else "image/jpeg"
    return FileResponse(path, media_type=media)
