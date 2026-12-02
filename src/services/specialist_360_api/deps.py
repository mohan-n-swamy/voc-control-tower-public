"""
FastAPI dependency providers for specialist-360-api.

get_db: yields an asyncpg connection from the service-scoped pool.
Tests inject a mock via app.dependency_overrides[get_db].
"""

from __future__ import annotations

from typing import Any, AsyncGenerator

from fastapi import Depends, HTTPException

from src.services.specialist_360_api import pool as _svc_pool
from src.services.specialist_360_api.auth import verify_internal_key  # noqa: F401 re-exported


async def get_db() -> AsyncGenerator[Any, None]:
    """
    Yield an asyncpg connection from the specialist-360-api pool.

    503 if pool not initialised (startup failed or DB unreachable).
    """
    p = _svc_pool.get()
    if p is None:
        raise HTTPException(
            status_code=503,
            detail="DB pool not ready — specialist-360-api starting up or DB unreachable.",
        )
    async with p.acquire() as conn:
        yield conn


# --------------------------------------------------------------------------- #
# get_ctx — spec 217 (V2-specialist). Resolves the caller's G-9 tier and stashes  #
# it on request.state so src/shared/auth_gate.require_tier() composes.        #
# --------------------------------------------------------------------------- #
#
# Dual path (same policy as people_api / academy_api):
#   1. Human caller: X-Auth-Email set → rbac.user_role lookup on the request's
#      asyncpg connection. The SQL is auth_gate._TIER_QUERY (DERIVED from
#      TIER_ORDER, so a tier minted in the map is resolved here without a second
#      hand-kept list — the 2026-07-09 drift class). Only the placeholder style
#      changes (%s → $1) because this service is asyncpg, not psycopg.
#   2. Service-to-service: no X-Auth-Email → X-Internal-Key must validate, then
#      a synthetic voc_agent context (rank 10) is issued.
#
# A DB miss degrades to org_viewer (rank 0) — every write gate then 403s,
# which is the safe direction.

from fastapi import Header, Request  # noqa: E402

from src.shared.auth_gate import _TIER_QUERY, AccessContext  # noqa: E402

_TIER_QUERY_ASYNCPG = _TIER_QUERY.replace("%s", "$1")
INTERNAL_CTX_EMAIL = "specialist-360-api-internal"


async def get_ctx(
    request: Request,
    x_auth_email: str | None = Header(default=None, alias="X-Auth-Email"),
    x_internal_key: str | None = Header(default=None, alias="X-Internal-Key"),
    conn: Any = Depends(get_db),
) -> AccessContext:
    if not x_auth_email or not x_auth_email.strip():
        verify_internal_key(x_internal_key)
        ctx = AccessContext(email=INTERNAL_CTX_EMAIL, tier="voc_agent")
        request.state.access_context = ctx
        return ctx

    email = x_auth_email.strip().lower()
    try:
        row = await conn.fetchrow(_TIER_QUERY_ASYNCPG, email)
    except Exception:  # DB miss → viewer floor, never 500 on a read
        row = None
    if row is None:
        ctx = AccessContext(email=email, tier="org_viewer")
    else:
        scope = row["scope"]
        ctx = AccessContext(
            email=email,
            tier=row["tier"],
            granted_at=row["granted_at"],
            expires_at=row["expires_at"],
            scope=scope if isinstance(scope, dict) else {},
        )
    request.state.access_context = ctx
    return ctx
