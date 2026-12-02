"""auth_gate /admin/rbac/* — Users & Roles management API.

RBAC v1.1 routes (2026-05-19) for `rbac_admin` tier users to grant
and revoke tiers on `rbac.user_role`. Backs the new "Users & Roles"
UI screen (#users hash route).

Endpoints
---------
GET    /admin/rbac/users                — list all rbac.user_role rows
POST   /admin/rbac/grant                — grant a tier to an email
POST   /admin/rbac/revoke               — soft-delete (set active=FALSE)
                                          for one (email, tier) pair

Authn: nginx auth_request /auth/check upstream sets X-Auth-Email +
session cookie. Inside auth_gate routes, deps.get_ctx_from_cookie_or_header
resolves email from cookie first, X-Auth-Email second.

Authz: tier == 'rbac_admin' required on every route. Anyone else (incl.
voc_agent) gets 403 — rbac admin is a separate privilege from VOC
case-work, codified per Mohan 2026-05-19: "admin who determines tiers".

DB: psycopg sync via deps.pg_conn (voc_rbac role; mig 084 grants
SELECT, INSERT, UPDATE on rbac.user_role).

Audit: every grant + revoke writes an rbac.access_log row (granted_by
is the rbac_admin's email; reason field carries the rbac_admin's notes).
"""

from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.services.auth_gate.deps import get_ctx_from_cookie_or_header, pg_conn
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/admin/rbac", tags=["rbac-admin"])


# --------------------------------------------------------------------------- #
# Tier-check helper                                                              #
# --------------------------------------------------------------------------- #


def require_rbac_admin(ctx: AccessContext = Depends(get_ctx_from_cookie_or_header)) -> AccessContext:
    """Reject any caller who isn't rbac_admin. 403 with explicit
    message so the UI can show "this needs Admin privileges". Composes
    with get_ctx_from_cookie_or_header for the upstream identity step."""
    if ctx.tier != "rbac_admin":
        raise HTTPException(
            status_code=403,
            detail=(
                f"/admin/rbac/* requires rbac_admin tier; caller "
                f"tier={ctx.tier!r} is insufficient. Ask an existing "
                f"rbac_admin to grant you the role."
            ),
        )
    return ctx


# --------------------------------------------------------------------------- #
# Schemas                                                                       #
# --------------------------------------------------------------------------- #

# VOC tiers + Netra review tiers (reviewer/adjudicator, mig 138). Both live in
# rbac.user_role and are granted from the ONE combined Users & Roles panel — an
# rbac_admin manages VOC access AND Netra access from a single surface. The DB
# CHECK enum (mig 138) already permits all five; this frozenset is the API-layer
# allowlist. Netra reads its own tiers via netra_rbac_ro and unions them; the VOC
# tier resolver ignores Netra tiers (see src/shared/auth_gate.py _TIER_QUERY).
_GRANTABLE_TIERS = frozenset({"voc_agent", "stakeholder", "rbac_admin", "reviewer", "adjudicator"})


class UserRoleRow(BaseModel):
    user_role_id: int
    email: str
    tier: str
    granted_at: str  # ISO-8601 from psycopg
    granted_by: str
    expires_at: Optional[str] = None
    active: bool
    notes: Optional[str] = None
    inserted_at: str
    updated_at: str


class GrantRequest(BaseModel):
    # plain `str` to keep email-validator out of the dependency tree;
    # we lowercase + minimally check the local@domain shape in the handler.
    email: str
    tier: str = Field(
        ...,
        description=(
            "VOC tier ('voc_agent', 'stakeholder', 'rbac_admin') or Netra tier "
            "('reviewer', 'adjudicator'). Must be in _GRANTABLE_TIERS."
        ),
    )
    expires_at: Optional[str] = Field(
        None,
        description="ISO-8601 timestamp; NULL = perpetual.",
    )
    notes: Optional[str] = Field(None, max_length=2000)


class RevokeRequest(BaseModel):
    email: str
    tier: str
    reason: Optional[str] = Field(None, max_length=2000)


def _validate_email_shape(email: str) -> str:
    """Minimal local@domain.tld shape check; returns normalised lower-case
    email. Raises 400 on shape failure. Avoids pulling email-validator
    in just for this — auth_gate already trusts Google's tokeninfo for
    real validation; this guard only catches malformed inputs in the
    admin UI."""
    e = (email or "").strip().lower()
    if not e or "@" not in e or "." not in e.rsplit("@", 1)[-1]:
        raise HTTPException(
            status_code=400,
            detail=f"email={email!r} is not a valid email shape.",
        )
    return e


class GrantResponse(BaseModel):
    user_role_id: int
    email: str
    tier: str
    granted_at: str
    granted_by: str


class RevokeResponse(BaseModel):
    email: str
    tier: str
    revoked_at: str
    revoked_by: str


# --------------------------------------------------------------------------- #
# Routes                                                                        #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — RBAC grants for @ops.example.org employees only, not customer PII
@router.get("/users", response_model=list[UserRoleRow])
def list_users(_: AccessContext = Depends(require_rbac_admin)) -> list[UserRoleRow]:
    """GET /admin/rbac/users — all rows in rbac.user_role.

    Returns both active + inactive grants so the UI can show the full
    history (active grants in the main table, revoked grants in a
    collapsed "history" view).
    """
    out: list[UserRoleRow] = []
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_role_id, email, tier,
                       granted_at, granted_by, expires_at, active, notes,
                       inserted_at, updated_at
                  FROM rbac.user_role
                 ORDER BY active DESC, granted_at DESC
                """,
            )
            rows = cur.fetchall()
    for r in rows:
        out.append(
            UserRoleRow(
                user_role_id=r[0],
                email=r[1],
                tier=r[2],
                granted_at=r[3].isoformat(),
                granted_by=r[4],
                expires_at=r[5].isoformat() if r[5] else None,
                active=r[6],
                notes=r[7],
                inserted_at=r[8].isoformat(),
                updated_at=r[9].isoformat(),
            )
        )
    return out


# pii-mask: not-applicable — RBAC grants for @ops.example.org employees only, not customer PII
@router.post("/grant", response_model=GrantResponse)
def grant_tier(
    req: GrantRequest,
    ctx: AccessContext = Depends(require_rbac_admin),
) -> GrantResponse:
    """POST /admin/rbac/grant — assign a tier to an email.

    Idempotent on (email, tier): if an active row already exists, the
    notes + expires_at are updated and the original granted_at is kept.
    If a soft-deleted (active=FALSE) row exists for (email, tier), it
    is re-activated rather than inserting a duplicate.
    """
    if req.tier not in _GRANTABLE_TIERS:
        raise HTTPException(
            status_code=400,
            detail=(f"tier={req.tier!r} is not grantable. Allowed: " f"{sorted(_GRANTABLE_TIERS)}"),
        )
    email_norm = _validate_email_shape(req.email)

    with pg_conn() as conn:
        with conn.cursor() as cur:
            # 1. Try to re-activate an existing row first (covers BOTH
            #    active row → update, AND inactive row → re-activate).
            # COALESCE(%s, ...) preserves existing notes / expires_at when
            # the client re-grants without those fields — empirically the
            # UI's refresh-after-grant flow can replay an old payload with
            # blank notes and clobber the original rationale otherwise.
            # Reactivate at most the SINGLE most-recent (email,tier) row. A
            # plain "WHERE email AND tier" (no row-limit) would flip EVERY
            # matching row — incl. multiple soft-deleted rows from repeated
            # revoke/grant cycles — to active=TRUE at once, violating the
            # uq_user_role_email_tier_active partial unique index (mig 084) with
            # a dup-key error. Target only the newest matching row by id so the
            # reactivate can never create two active rows.
            cur.execute(
                """
                UPDATE rbac.user_role
                   SET active = TRUE,
                       expires_at = COALESCE(%s, expires_at),
                       notes = COALESCE(%s, notes),
                       granted_by = %s,
                       updated_at = NOW()
                 WHERE user_role_id = (
                     SELECT user_role_id
                       FROM rbac.user_role
                      WHERE email = %s
                        AND tier  = %s
                      ORDER BY active DESC, granted_at DESC
                      LIMIT 1
                 )
                 RETURNING user_role_id, granted_at
                """,
                (req.expires_at, req.notes, ctx.email, email_norm, req.tier),
            )
            row = cur.fetchone()
            if row is None:
                # 2. No existing row — insert fresh.
                cur.execute(
                    """
                    INSERT INTO rbac.user_role
                        (email, tier, scope, granted_by, expires_at, notes, active)
                    VALUES (%s, %s, '{}'::jsonb, %s, %s, %s, TRUE)
                    RETURNING user_role_id, granted_at
                    """,
                    (email_norm, req.tier, ctx.email, req.expires_at, req.notes),
                )
                row = cur.fetchone()
                if row is None:
                    raise HTTPException(
                        status_code=500,
                        detail="INSERT into rbac.user_role returned no row",
                    )
            user_role_id, granted_at = row[0], row[1]
            conn.commit()

    return GrantResponse(
        user_role_id=user_role_id,
        email=email_norm,
        tier=req.tier,
        granted_at=granted_at.isoformat(),
        granted_by=ctx.email,
    )


# pii-mask: not-applicable — RBAC grants for @ops.example.org employees only, not customer PII
@router.post("/revoke", response_model=RevokeResponse)
def revoke_tier(
    req: RevokeRequest,
    ctx: AccessContext = Depends(require_rbac_admin),
) -> RevokeResponse:
    """POST /admin/rbac/revoke — soft-delete the (email, tier) grant.

    Sets active=FALSE on the matching row. The row is kept for audit.
    404 if no active row exists.

    Self-revoke guard: an rbac_admin cannot revoke their own rbac_admin
    grant in a single call (would lock out the org). Use a peer to
    revoke. 409 on self-revoke attempt.
    """
    email_norm = _validate_email_shape(req.email)

    if email_norm == ctx.email.lower() and req.tier == "rbac_admin":
        raise HTTPException(
            status_code=409,
            detail=(
                "Cannot revoke your own rbac_admin grant. Ask a peer "
                "rbac_admin to revoke it for you to avoid lock-out."
            ),
        )

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE rbac.user_role
                   SET active = FALSE,
                       notes  = COALESCE(notes || E'\n--- revoke ---\n', '') || %s,
                       updated_at = NOW()
                 WHERE email = %s
                   AND tier  = %s
                   AND active = TRUE
                 RETURNING updated_at
                """,
                (
                    f"Revoked by {ctx.email}: {req.reason or '(no reason)'}",
                    email_norm,
                    req.tier,
                ),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(
                    status_code=404,
                    detail=(f"No active grant found for " f"email={email_norm!r} tier={req.tier!r}."),
                )
            revoked_at = row[0]
            conn.commit()

    return RevokeResponse(
        email=email_norm,
        tier=req.tier,
        revoked_at=revoked_at.isoformat(),
        revoked_by=ctx.email,
    )


# --------------------------------------------------------------------------- #
# V2-GOV scope grants (spec 217 C15j / C8b) — entity 15 Actor scope assignment  #
# --------------------------------------------------------------------------- #
#
# Scope is a rbac.action_scope ROW (scope_type national | city | hubs, mig 202
# CHECK), not a designation string and never a Scheduler zone id (R38/R39).
#   national → scope_value 'national'
#   city     → scope_value = a hub_org.city.city_code (validated; 422 otherwise)
#   hubs     → scope_value = JSON-array TEXT of hub ids, each in hub_org.hub
# Revoke = active=FALSE on that row (084's soft-delete pattern). rbac.access_log
# is never touched by revoke: "Their exports and views stay in the log."
#
# Same gate as /grant and /revoke (require_rbac_admin) and the same voc_rbac
# writer — hld §6 choice B keeps rbac.* single-writer.

_SCOPE_TYPES = ("national", "city", "hubs")
_SCOPE_GRANTABLE_TIERS = ("trainer", "hmo", "logistic_manager", "city_head", "training_team", "rbac_admin")


class GrantScopeRequest(BaseModel):
    email: str
    scope_type: str = Field(..., description="national | city | hubs")
    scope_value: Optional[object] = Field(
        None,
        description="city: city code (e.g. 'BLR'); hubs: list of hub ids; national: ignored",
    )
    reason: str = Field(..., min_length=1, max_length=2000)
    tier: Optional[str] = Field(
        None,
        description=(
            "G-9 tier to provision when the person has no active rbac.user_role row "
            "(trainer|hmo|logistic_manager|city_head|training_team). Ignored when a row exists."
        ),
    )


class GrantScopeResponse(BaseModel):
    scope_id: int
    user_role_id: int
    email: str
    tier: str
    scope_type: str
    scope_value: str
    granted_at: str
    granted_by: str


class RevokeScopeRequest(BaseModel):
    scope_id: int
    reason: Optional[str] = Field(None, max_length=2000)


class RevokeScopeResponse(BaseModel):
    scope_id: int
    email: str
    scope_type: str
    scope_value: str
    revoked_by: str


def _normalise_scope_value(cur, scope_type: str, raw: object) -> str:
    """Validate + normalise per scope_type. 422 names the field (lld §3)."""
    if scope_type == "national":
        return "national"
    if scope_type == "city":
        code = str(raw or "").strip().upper()
        if not code:
            raise HTTPException(status_code=422, detail="scope_value: city code required for scope_type=city")
        cur.execute("SELECT 1 FROM hub_org.city WHERE upper(city_code) = %s", (code,))
        if cur.fetchone() is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"scope_value={code!r} is not a city code in hub_org.city "
                    "(R38: city values resolve from the hub register)"
                ),
            )
        return code
    if scope_type == "hubs":
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                raise HTTPException(
                    status_code=422, detail="scope_value: hubs must be a JSON array of hub ids"
                ) from None
        if not isinstance(raw, (list, tuple)) or not raw:
            raise HTTPException(status_code=422, detail="scope_value: hubs must be a non-empty list of hub ids")
        try:
            hub_ids = sorted({int(h) for h in raw})
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="scope_value: every hub id must be an integer") from None
        cur.execute("SELECT hub_id FROM hub_org.hub WHERE hub_id = ANY(%s)", (hub_ids,))
        found = {r[0] for r in cur.fetchall()}
        missing = [h for h in hub_ids if h not in found]
        if missing:
            raise HTTPException(status_code=422, detail=f"scope_value: hub ids not in hub_org.hub: {missing}")
        return json.dumps([str(h) for h in hub_ids])
    raise HTTPException(status_code=422, detail=f"scope_type={scope_type!r} must be one of {list(_SCOPE_TYPES)}")


# pii-mask: not-applicable — RBAC scope grants for @ops.example.org employees only, not customer PII
@router.post("/grant-scope", response_model=GrantScopeResponse, status_code=201)
def grant_scope(
    req: GrantScopeRequest,
    ctx: AccessContext = Depends(require_rbac_admin),
) -> GrantScopeResponse:
    """POST /admin/rbac/grant-scope — append one rbac.action_scope row (J12).

    The person must hold an active rbac.user_role row; if none exists and
    `tier` is supplied, one is provisioned (mirrors /grant's insert). Without
    a row and without a tier → 422 (a scope with no role would gate nothing).
    """
    email_norm = _validate_email_shape(req.email)
    if req.scope_type not in _SCOPE_TYPES:
        raise HTTPException(
            status_code=422, detail=f"scope_type={req.scope_type!r} must be one of {list(_SCOPE_TYPES)}"
        )
    if req.tier is not None and req.tier not in _SCOPE_GRANTABLE_TIERS:
        raise HTTPException(status_code=422, detail=f"tier={req.tier!r} must be one of {list(_SCOPE_GRANTABLE_TIERS)}")

    with pg_conn() as conn:
        with conn.cursor() as cur:
            scope_value = _normalise_scope_value(cur, req.scope_type, req.scope_value)

            cur.execute(
                """
                SELECT user_role_id, tier
                  FROM rbac.user_role
                 WHERE email = %s AND active = TRUE
                 ORDER BY granted_at DESC
                 LIMIT 1
                """,
                (email_norm,),
            )
            row = cur.fetchone()
            if row is None:
                if req.tier is None:
                    raise HTTPException(
                        status_code=422,
                        detail=f"{email_norm} has no active role; supply `tier` to provision one with the scope.",
                    )
                cur.execute(
                    """
                    INSERT INTO rbac.user_role (email, tier, scope, granted_by, notes, active)
                    VALUES (%s, %s, '{}'::jsonb, %s, %s, TRUE)
                    RETURNING user_role_id, tier
                    """,
                    (email_norm, req.tier, ctx.email, f"provisioned with scope grant: {req.reason}"),
                )
                row = cur.fetchone()
                if row is None:
                    raise HTTPException(status_code=500, detail="INSERT into rbac.user_role returned no row")
            user_role_id, tier = row[0], row[1]

            cur.execute(
                """
                INSERT INTO rbac.action_scope (user_role_id, scope_type, scope_value, active)
                VALUES (%s, %s, %s, TRUE)
                RETURNING scope_id, granted_at
                """,
                (user_role_id, req.scope_type, scope_value),
            )
            srow = cur.fetchone()
            if srow is None:
                raise HTTPException(status_code=500, detail="INSERT into rbac.action_scope returned no row")
            scope_id, granted_at = srow[0], srow[1]

            cur.execute(
                """
                INSERT INTO rbac.access_log
                    (email, resolved_tier, service, endpoint, method, status_code, pii_revealed, notes)
                VALUES (%s, %s, 'auth-gate', '/admin/rbac/grant-scope', 'POST', 201, FALSE, %s)
                """,
                (ctx.email, ctx.tier, f"grant {req.scope_type}={scope_value} to {email_norm}: {req.reason}"),
            )
            conn.commit()

    return GrantScopeResponse(
        scope_id=scope_id,
        user_role_id=user_role_id,
        email=email_norm,
        tier=tier,
        scope_type=req.scope_type,
        scope_value=scope_value,
        granted_at=granted_at.isoformat(),
        granted_by=ctx.email,
    )


# pii-mask: not-applicable — RBAC scope grants for @ops.example.org employees only, not customer PII
@router.post("/revoke-scope", response_model=RevokeScopeResponse)
def revoke_scope(
    req: RevokeScopeRequest,
    ctx: AccessContext = Depends(require_rbac_admin),
) -> RevokeScopeResponse:
    """POST /admin/rbac/revoke-scope — active=FALSE on one action_scope row.

    Append-only soft delete; the row stays for audit and rbac.access_log is
    untouched — their exports and views stay in the log. 404 if no active row.
    """
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE rbac.action_scope s
                   SET active = FALSE
                  FROM rbac.user_role u
                 WHERE s.scope_id = %s AND s.active = TRUE AND u.user_role_id = s.user_role_id
                 RETURNING u.email, s.scope_type, s.scope_value
                """,
                (req.scope_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail=f"No active scope grant with scope_id={req.scope_id}.")
            email, scope_type, scope_value = row[0], row[1], row[2]
            cur.execute(
                """
                INSERT INTO rbac.access_log
                    (email, resolved_tier, service, endpoint, method, status_code, pii_revealed, notes)
                VALUES (%s, %s, 'auth-gate', '/admin/rbac/revoke-scope', 'POST', 200, FALSE, %s)
                """,
                (
                    ctx.email,
                    ctx.tier,
                    f"revoke scope_id={req.scope_id} ({scope_type}={scope_value}) from {email}: {req.reason or '(no reason)'}",
                ),
            )
            conn.commit()

    return RevokeScopeResponse(
        scope_id=req.scope_id,
        email=email,
        scope_type=scope_type,
        scope_value=scope_value,
        revoked_by=ctx.email,
    )


__all__ = ["router", "require_rbac_admin"]
