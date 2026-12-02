"""M24 RBAC wiring for specialist-360-api.

The shared `auth_gate.make_access_context_dep()` expects a SYNC psycopg
connection factory (it uses `with pg_conn() as conn: conn.cursor()`).
specialist-360-api's main pool is asyncpg — incompatible. We open a short
sync psycopg connection per RBAC lookup. ~5ms overhead is acceptable
because tier-resolution runs once per request (not per panel).

Service-to-service callers (X-Internal-Key but no X-Auth-Email) get
`voc_agent` tier — matches voc_complaints_api.deps.get_ctx so internal
fan-outs from the workbench keep working without an X-Auth-Email header.

Spec: docs/plans/m24-rbac-stage1.md + canon row 26 (M26 full-detail
applies PII masking based on tier).

2026-05-16 Round 3 substrate: the bespoke _rbac_pg_conn() is now a one-line
thunk over src.lib.fastapi_db.fastapi_sync_conn_ctx. The substrate's
driver-suffix stripping (postgresql+asyncpg → postgresql) preserves the
defensive behaviour the original ctx.py had inlined. extra_dsn_envs
preserves the legacy precedence (settings.database_url is the explicit
override; without it, DATABASE_URL env wins; composed DSN otherwise).
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Optional

from fastapi import Header, Request

from src.lib.fastapi_db import fastapi_sync_conn_ctx
from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.config import settings
from src.shared.auth_gate import AccessContext, make_access_context_dep


@contextmanager
def _rbac_pg_conn():
    """Short-lived sync psycopg connection for the RBAC tier lookup.

    Uses the same DATABASE_URL / PG_* envs as the asyncpg pool but opens
    a fresh sync connection (asyncpg connections can't be reused
    cross-loop, and the shared lib wants a `with` context manager).

    Precedence:
      1. settings.database_url if set (config override)
      2. DATABASE_URL env (substrate default)
      3. Composed DSN from settings.pg_host/port/db + specialist_360 user/pwd

    The substrate handles driver-suffix stripping (postgresql+asyncpg) and
    DATABASE_URL fallback. We pass settings.database_url via dsn_override
    when configured; otherwise fall through to substrate env resolution.
    """
    # settings.database_url takes precedence over env vars per legacy ctx.py.
    cfg_dsn = (settings.database_url or "").strip()
    if cfg_dsn:
        with fastapi_sync_conn_ctx("voc_orchestrator", dsn_override=cfg_dsn) as conn:
            yield conn
        return

    # Fall through to the substrate's DATABASE_URL / composed-DSN walk.
    # Compose using settings.pg_user etc. via environment shim — preserves
    # the explicit settings-object precedence for non-DSN fields.
    overrides: dict[str, str] = {}
    if settings.pg_host:
        overrides["PG_HOST"] = settings.pg_host
    if settings.pg_port:
        overrides["PG_PORT"] = str(settings.pg_port)
    if settings.pg_db:
        overrides["PG_DB"] = settings.pg_db
    if settings.pg_user:
        overrides["PG_USER"] = settings.pg_user
    if settings.pg_password:
        overrides["PG_PASSWORD"] = settings.pg_password

    saved: dict[str, Optional[str]] = {k: os.environ.get(k) for k in overrides}
    try:
        for k, v in overrides.items():
            os.environ[k] = v
        with fastapi_sync_conn_ctx("voc_orchestrator") as conn:
            yield conn
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# Bind the factory once. make_access_context_dep returns the FastAPI dep
# function that reads X-Auth-Email + calls _resolve_tier_sync(factory, email).
_resolve_access_context = make_access_context_dep(lambda: _rbac_pg_conn())


def get_ctx(
    request: Request,
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
    x_internal_key: Optional[str] = Header(default=None, alias="X-Internal-Key"),
) -> AccessContext:
    """FastAPI dependency. Resolves caller tier + stashes ctx on request.state.

    Two paths (mirrors voc_complaints_api.deps.get_ctx):
      1. Human caller via nginx auth_request: X-Auth-Email is set, resolve
         rbac.user_role for the real tier (org_viewer floor if no row).
      2. Service-to-service caller (X-Internal-Key present, no X-Auth-Email):
         verify_internal_key proves service identity here. Treat
         as voc_agent so internal fan-outs from the workbench keep working.

    On any DB failure inside the shared lib, _resolve_tier_sync degrades
    to org_viewer (safer default than 500).
    """
    if not x_auth_email or not x_auth_email.strip():
        verify_internal_key(x_internal_key)
        ctx = AccessContext(
            email="specialist-360-api-internal",
            tier="voc_agent",
        )
        request.state.access_context = ctx
        return ctx

    ctx = _resolve_access_context(request=request, x_auth_email=x_auth_email)
    request.state.access_context = ctx
    return ctx


__all__ = ["get_ctx"]
