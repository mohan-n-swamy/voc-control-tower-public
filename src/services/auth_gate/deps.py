"""auth_gate deps — psycopg pg_conn + M24 RBAC tier resolution.

auth_gate was stateless until 2026-05-19. RBAC v1.1 rollout (rbac_admin
tier + /admin/rbac/* routes + /auth/whoami tier-aware response) added a
DB dependency: read+write access to `rbac.user_role` for the admin
routes; SELECT-only for tier resolution in /auth/whoami.

Connects as `voc_rbac` — the single sole-writer role created by mig 084
with SELECT, INSERT, UPDATE grants on `rbac.user_role` and SELECT, INSERT
on `rbac.access_log` (mig 091).

Composition:
- pg_conn       — @contextmanager thunk over `fastapi_sync_conn_ctx("voc_rbac")`.
- get_ctx       — FastAPI dependency that resolves the caller email
                  (from the auth_gate session cookie OR X-Auth-Email
                  header, in that order) into an AccessContext via the
                  shared M24 lib.

Why the cookie-first path: /auth/whoami is called BY the browser hitting
auth_gate directly. There is no nginx auth_request_set in front of
auth_gate itself (auth_gate IS the gate). So the session cookie is the
authoritative source of identity inside auth_gate's own routes.

For /admin/rbac/* (task #8) we still gate via require_tier('rbac_admin'),
which reads request.state.access_context populated here.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Optional

from fastapi import Cookie, Header, HTTPException, Request

from src.lib.fastapi_db import fastapi_sync_conn_ctx
from src.shared.auth_gate import AccessContext, _resolve_tier_sync


@contextmanager
def pg_conn():
    with fastapi_sync_conn_ctx("voc_rbac") as conn:
        yield conn


def resolve_tier_for_email(email: str) -> AccessContext:
    """Resolve tier for an email via the shared M24 lib.

    Wraps `_resolve_tier_sync` with this service's pg_conn factory.
    Degrades to `org_viewer` on any DB failure (matches the shared
    lib's contract — safer than returning 500 when an authed user is
    just trying to check their tier).
    """
    return _resolve_tier_sync(lambda: pg_conn(), email.strip().lower())


def get_ctx_from_cookie_or_header(
    request: Request,
    voc_ct_session: Optional[str] = Cookie(default=None),
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
) -> AccessContext:
    """FastAPI dependency for auth_gate's OWN routes.

    Identity-resolution order:
      1. Session cookie (browser hitting auth_gate directly — the normal
         path for /auth/whoami and /admin/rbac/*).
      2. X-Auth-Email header (service-to-service or unusual proxy paths).
      3. 401 if neither is present.

    Cookie verification is the canonical authoritative path inside
    auth_gate — the cookie was signed by THIS service and carries the
    email that the Google ID token resolved to.
    """
    email: Optional[str] = None

    if voc_ct_session:
        # Local import to avoid a circular import at module load.
        from src.services.auth_gate.main import verify_session

        sess = verify_session(voc_ct_session)
        if sess is not None:
            email = sess.get("email")

    if not email and x_auth_email and x_auth_email.strip():
        email = x_auth_email.strip().lower()

    if not email:
        raise HTTPException(
            status_code=401,
            detail="No authenticated identity (missing session cookie and X-Auth-Email)",
        )

    ctx = resolve_tier_for_email(email)
    request.state.access_context = ctx
    return ctx


__all__ = ["pg_conn", "resolve_tier_for_email", "get_ctx_from_cookie_or_header"]
