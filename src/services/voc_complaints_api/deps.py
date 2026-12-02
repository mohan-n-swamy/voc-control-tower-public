"""voc_complaints_api deps — sync psycopg pg_conn + X-Internal-Key + M24 RBAC.

Connects as voc_orchestrator (reader role; mig 077 §3.2 grants
SELECT on all voc_complaints.* + column-level UPDATE on case
51-col allowlist for Phase 1b PATCH endpoints). Even read-only
Phase 1a uses orchestrator role so the one pool serves Phase 1b
PATCH later (per spec §7).

M24 RBAC wiring (2026-05-15):
- get_ctx: FastAPI dependency that reads X-Auth-Email, resolves the
  tier via rbac.user_role, stashes AccessContext on request.state,
  and returns it. Every route gating on tier (require_tier()) MUST
  include get_ctx as a dependency so request.state.access_context
  is populated before require_tier reads it.
- get_ctx connects via the same pg_conn (voc_orchestrator role —
  granted SELECT on rbac.user_role by mig 084).

2026-05-16 Round 3 substrate: pg_conn is now a one-line thunk over
src.lib.fastapi_db.fastapi_sync_conn_ctx. The substrate role
'voc_complaints_reader' encodes VOC_ORCHESTRATOR_DATABASE_URL as the
first-class extra_dsn_envs override (pre-empts DATABASE_URL — matches
the legacy behaviour of this file before extraction). 400+ test patches
against `src.services.voc_complaints_api.deps.pg_conn` are preserved —
the symbol stays a service-local @contextmanager.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Optional

from fastapi import Depends, Header, Request  # noqa: F401 — Depends re-exported in some downstream usage

from src.lib.fastapi_db import fastapi_sync_conn_ctx
from src.shared.auth_gate import AccessContext, make_access_context_dep
from src.shared.middleware import require_internal_key  # noqa: F401  re-export


@contextmanager
def pg_conn():
    with fastapi_sync_conn_ctx("voc_complaints_reader") as conn:
        yield conn


# --------------------------------------------------------------------------- #
# M24 RBAC — get_ctx dependency                                                 #
# --------------------------------------------------------------------------- #
# The shared lib's make_access_context_dep() captures the pg_conn factory in
# a closure. We resolve `pg_conn` by name on EACH call (not at import time)
# so tests that monkey-patch `src.services.voc_complaints_api.deps.pg_conn`
# can intercept the DB call. The lambda below performs the late-bound lookup.

_resolve_access_context = make_access_context_dep(lambda: pg_conn())


def get_ctx(
    request: Request,
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
) -> AccessContext:
    """FastAPI dependency. Resolves caller tier + stashes ctx on request.state.

    Two paths:
      1. Human caller (browser via nginx auth_request): X-Auth-Email is set.
         Shared lib resolves rbac.user_role → AccessContext with the real
         tier. org_viewer is the implicit floor.
      2. Service-to-service caller (X-Internal-Key present, no X-Auth-Email):
         the caller has already proven service identity via require_internal_key.
         Treat as a system context with tier='voc_agent' so existing internal
         callers (workbench backend, cron workers, /reflector ingest) keep
         working without a header rename. This matches the actor_identity()
         pattern in routes_mutations (falls back to 'voc_orchestrator' /
         'system' when X-Actor-Email absent).

    The shared lib's get_access_context stays strict (401 on missing
    X-Auth-Email) — that's the right contract for the introspection
    /v1/auth/me endpoint where a missing header is a real misconfiguration.
    Per-service policy (this function) decides whether to fall through to
    the system identity or surface the 401.
    """
    if not x_auth_email or not x_auth_email.strip():
        # Service-to-service path. require_internal_key has already gated.
        ctx = AccessContext(
            email="voc-complaints-api-internal",
            tier="voc_agent",
        )
        request.state.access_context = ctx
        return ctx

    ctx = _resolve_access_context(request=request, x_auth_email=x_auth_email)
    # Stash on request.state so require_tier() can read without re-running
    # the DB query (which would be sync work in an async handler).
    request.state.access_context = ctx
    return ctx


def get_strict_ctx(
    request: Request,
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
) -> AccessContext:
    """Strict variant of get_ctx — 401 when X-Auth-Email is missing.

    Used by /v1/auth/me where a missing X-Auth-Email IS a real
    misconfiguration (the workbench UI cannot introspect without it).
    """
    ctx = _resolve_access_context(request=request, x_auth_email=x_auth_email)
    request.state.access_context = ctx
    return ctx


__all__ = ["pg_conn", "require_internal_key", "get_ctx", "get_strict_ctx"]
