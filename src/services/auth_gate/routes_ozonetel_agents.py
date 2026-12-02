"""auth_gate /admin/rbac/TelephonyProvider-agents/* — TelephonyProvider agent map CRUD.

specs/203 (2026-07-22): admin maintenance for the mig-170
`voc_complaints.TelephonyProvider_agent` table — VOC user email → TelephonyProvider agentID
used by the click-to-call dial route. Backs the "TelephonyProvider agents" section
of the Users & Roles screen (#users hash route).

Endpoints
---------
GET  /admin/rbac/TelephonyProvider-agents             — list all rows (active + inactive)
POST /admin/rbac/TelephonyProvider-agents/upsert      — insert or update by email
POST /admin/rbac/TelephonyProvider-agents/deactivate  — soft-delete (active=FALSE)

Authn/authz: identical to routes_rbac_admin — cookie/X-Auth-Email identity
via get_ctx_from_cookie_or_header, tier == 'rbac_admin' required on every
route (same require_rbac_admin dependency).

DB: psycopg sync via deps.pg_conn (voc_rbac role; mig 170 grants SELECT,
INSERT, UPDATE on voc_complaints.TelephonyProvider_agent — no DELETE, deactivate is
the only removal path so rows stay auditable).
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.services.auth_gate.deps import pg_conn
from src.services.auth_gate.routes_rbac_admin import (
    _validate_email_shape,
    require_rbac_admin,
)
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/admin/rbac/TelephonyProvider-agents", tags=["rbac-admin"])


# --------------------------------------------------------------------------- #
# Schemas                                                                       #
# --------------------------------------------------------------------------- #


class TelephonyProviderAgentRow(BaseModel):
    email: str
    TelephonyProvider_agent_id: str
    display_name: Optional[str] = None
    active: bool
    created_at: str  # ISO-8601 from psycopg
    updated_at: str
    created_by: Optional[str] = None


class UpsertAgentRequest(BaseModel):
    # plain `str` — same rationale as routes_rbac_admin (no email-validator
    # dep; shape-checked in the handler).
    email: str
    TelephonyProvider_agent_id: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="CloudAgent agentID — case-sensitive, stored verbatim.",
    )
    display_name: Optional[str] = Field(None, max_length=200)
    active: bool = True


class DeactivateAgentRequest(BaseModel):
    email: str


# --------------------------------------------------------------------------- #
# Routes                                                                        #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — internal @ops.example.org staff emails, not customer PII
@router.get("", response_model=list[TelephonyProviderAgentRow])
def list_agents(_: AccessContext = Depends(require_rbac_admin)) -> list[TelephonyProviderAgentRow]:
    """GET /admin/rbac/TelephonyProvider-agents — all rows, active first."""
    out: list[TelephonyProviderAgentRow] = []
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT email, TelephonyProvider_agent_id, display_name, active,
                       created_at, updated_at, created_by
                  FROM voc_complaints.TelephonyProvider_agent
                 ORDER BY active DESC, email
                """,
            )
            rows = cur.fetchall()
    for r in rows:
        out.append(
            TelephonyProviderAgentRow(
                email=r[0],
                TelephonyProvider_agent_id=r[1],
                display_name=r[2],
                active=r[3],
                created_at=r[4].isoformat(),
                updated_at=r[5].isoformat(),
                created_by=r[6],
            )
        )
    return out


# pii-mask: not-applicable — internal @ops.example.org staff emails, not customer PII
@router.post("/upsert", response_model=TelephonyProviderAgentRow)
def upsert_agent(
    req: UpsertAgentRequest,
    ctx: AccessContext = Depends(require_rbac_admin),
) -> TelephonyProviderAgentRow:
    """POST /admin/rbac/TelephonyProvider-agents/upsert — insert or update by email.

    Idempotent on email (the PK): an existing row gets the new agentID /
    display_name / active flag and a bumped updated_at; the original
    created_at / created_by are kept. Re-activation is just an upsert with
    active=TRUE.
    """
    email_norm = _validate_email_shape(req.email)
    agent_id = req.TelephonyProvider_agent_id.strip()
    if not agent_id:
        raise HTTPException(status_code=400, detail="TelephonyProvider_agent_id must be non-blank.")
    display_name = (req.display_name or "").strip() or None

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO voc_complaints.TelephonyProvider_agent
                    (email, TelephonyProvider_agent_id, display_name, active, created_by)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (email) DO UPDATE
                   SET TelephonyProvider_agent_id = EXCLUDED.TelephonyProvider_agent_id,
                       display_name      = EXCLUDED.display_name,
                       active            = EXCLUDED.active,
                       updated_at        = NOW()
                RETURNING email, TelephonyProvider_agent_id, display_name, active,
                          created_at, updated_at, created_by
                """,
                (email_norm, agent_id, display_name, req.active, ctx.email),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(
                    status_code=500,
                    detail="UPSERT into voc_complaints.TelephonyProvider_agent returned no row",
                )
            conn.commit()

    return TelephonyProviderAgentRow(
        email=row[0],
        TelephonyProvider_agent_id=row[1],
        display_name=row[2],
        active=row[3],
        created_at=row[4].isoformat(),
        updated_at=row[5].isoformat(),
        created_by=row[6],
    )


# pii-mask: not-applicable — internal @ops.example.org staff emails, not customer PII
@router.post("/deactivate", response_model=TelephonyProviderAgentRow)
def deactivate_agent(
    req: DeactivateAgentRequest,
    _: AccessContext = Depends(require_rbac_admin),
) -> TelephonyProviderAgentRow:
    """POST /admin/rbac/TelephonyProvider-agents/deactivate — soft-delete by email.

    Sets active=FALSE; the row is kept for audit and the dial resolver stops
    matching it (falls through to env override / email prefix). 404 if no
    active row exists.
    """
    email_norm = _validate_email_shape(req.email)

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE voc_complaints.TelephonyProvider_agent
                   SET active = FALSE,
                       updated_at = NOW()
                 WHERE email = %s
                   AND active = TRUE
                RETURNING email, TelephonyProvider_agent_id, display_name, active,
                          created_at, updated_at, created_by
                """,
                (email_norm,),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"No active TelephonyProvider agent row for email={email_norm!r}.",
                )
            conn.commit()

    return TelephonyProviderAgentRow(
        email=row[0],
        TelephonyProvider_agent_id=row[1],
        display_name=row[2],
        active=row[3],
        created_at=row[4].isoformat(),
        updated_at=row[5].isoformat(),
        created_by=row[6],
    )


__all__ = ["router"]
