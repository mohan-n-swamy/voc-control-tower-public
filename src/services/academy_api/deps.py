"""academy_api deps — sync psycopg pg_conn + X-Auth-Email tier resolution.

Connects via fastapi_db role key `voc_academy_reader` (C10 registry seat).
Login user = voc_orchestrator (voc_academy is NOLOGIN privilege group per
mig 148 / C1). Grants: SELECT on TrainingAcademy.* + training.* + rbac.user_role.

Every checkout gets `SET statement_timeout` (default 25s, env
ACADEMY_STATEMENT_TIMEOUT_MS) so no request query outlives the nginx 30s
proxy_read_timeout; psycopg QueryCanceled maps to HTTP 503 in main.py.

Mirrors src/services/voc_complaints_api/deps.py dual-path get_ctx:
  1. Human (X-Auth-Email) → make_access_context_dep → real tier.
  2. Module-to-module (no email; X-Internal-Key already proven upstream
     OR compose-internal call) → synthetic tier=voc_agent.

Tests monkey-patch `src.services.academy_api.deps.pg_conn` — keep the
service-local @contextmanager symbol (do not inline the substrate call
at import sites).
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Optional

from fastapi import Depends, Header, Request  # noqa: F401 — Depends re-exported downstream

from src.lib.fastapi_db import fastapi_sync_conn_ctx
from src.shared.auth_gate import AccessContext, make_access_context_dep
from src.shared.middleware import require_internal_key  # noqa: F401  re-export

# Session statement cap for every academy_api query. nginx fronts this service
# with proxy_read_timeout = 30s; 25s leaves room for the API to return a clean
# 503 (QueryCanceled handler in main.py) before the proxy 504s — a client 504
# does NOT cancel server-side work, so without this cap retried requests stack
# multi-minute reconciliation queries and saturate the DB.
_STATEMENT_TIMEOUT_ENV = "ACADEMY_STATEMENT_TIMEOUT_MS"
_DEFAULT_STATEMENT_TIMEOUT_MS = 25000


def _statement_timeout_ms() -> int:
    """Resolve the per-statement cap; fall back to the default on bad input."""

    raw = os.environ.get(_STATEMENT_TIMEOUT_ENV, "").strip()
    if not raw:
        return _DEFAULT_STATEMENT_TIMEOUT_MS
    try:
        value = int(raw)
    except ValueError:
        return _DEFAULT_STATEMENT_TIMEOUT_MS
    return value if value > 0 else _DEFAULT_STATEMENT_TIMEOUT_MS


@contextmanager
def pg_conn():
    with fastapi_sync_conn_ctx("voc_academy_reader") as conn:
        # fastapi_sync_conn_ctx yields pooled connections once the lifespan
        # pool exists (session state does NOT reliably survive checkin), so the
        # SET is re-applied on every checkout. SET takes no bind params; the
        # value is int-validated above, so literal interpolation is safe.
        conn.execute(f"SET statement_timeout = '{_statement_timeout_ms()}ms'")
        yield conn


# make_access_context_dep captures pg_conn in a closure; resolve by name on
# each call so tests monkey-patching deps.pg_conn still intercept the lookup.
_resolve_access_context = make_access_context_dep(lambda: pg_conn())


def get_ctx(
    request: Request,
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
    x_internal_key: Optional[str] = Header(default=None, alias="X-Internal-Key"),
) -> AccessContext:
    """FastAPI dependency. Resolves caller tier + stashes ctx on request.state.

    Two paths (identical policy to voc_complaints_api):
      1. Human caller: X-Auth-Email set → shared lib resolves rbac.user_role
         → AccessContext with real tier. org_viewer is the implicit floor.
      2. Service-to-service: no X-Auth-Email → validate X-Internal-Key before
         creating the system context tier='voc_agent'.
    """
    if not x_auth_email or not x_auth_email.strip():
        require_internal_key(x_internal_key)
        ctx = AccessContext(
            email="academy-api-internal",
            tier="voc_agent",
        )
        request.state.access_context = ctx
        return ctx

    ctx = _resolve_access_context(request=request, x_auth_email=x_auth_email)
    request.state.access_context = ctx
    return ctx


def get_strict_ctx(
    request: Request,
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
) -> AccessContext:
    """Strict variant — 401 when X-Auth-Email is missing.

    Reserved for endpoints that cannot operate without a human identity
    (none in v1 SEE core; kept for parity with voc_complaints_api).
    """
    ctx = _resolve_access_context(request=request, x_auth_email=x_auth_email)
    request.state.access_context = ctx
    return ctx


__all__ = ["pg_conn", "require_internal_key", "get_ctx", "get_strict_ctx"]
