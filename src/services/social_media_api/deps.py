"""social_media_api deps — sync psycopg pg_conn + X-Internal-Key + M24 RBAC.

Connects as voc_orchestrator (reader role; mig 070 §5 grants
SELECT on social.post/fetch_log + column-level UPDATE on
matched_* cols of social.post).

2026-05-15 PII guard sibling-cleanup (Pass-3 Axis 7): added get_ctx so
route handlers can gate on AccessContext.tier and route the response
payload through mask_pii_for_tier. Mirrors customer_360_api/deps.py.

2026-05-16 Round 3 substrate: pg_conn is now a one-line thunk over
src.lib.fastapi_db.fastapi_sync_conn_ctx. The substrate role
'voc_social_reader' encodes VOC_ORCHESTRATOR_DATABASE_URL as the
first-class extra_dsn_envs override (pre-empts DATABASE_URL — matches
the legacy behaviour of this file before extraction).
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Optional

from fastapi import Header, Request

from src.lib.fastapi_db import fastapi_sync_conn_ctx
from src.shared.auth_gate import AccessContext, make_access_context_dep
from src.shared.middleware import require_internal_key  # noqa: F401  re-export


@contextmanager
def pg_conn():
    with fastapi_sync_conn_ctx("voc_social_reader") as conn:
        yield conn


# --------------------------------------------------------------------------- #
# M24 RBAC — get_ctx dependency                                                 #
# --------------------------------------------------------------------------- #
# Late-bound lookup of pg_conn so tests can monkey-patch
# `src.services.social_media_api.deps.pg_conn`.

_resolve_access_context = make_access_context_dep(lambda: pg_conn())


def get_ctx(
    request: Request,
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
) -> AccessContext:
    """Resolve caller tier + stash AccessContext on request.state.

    Service-to-service callers (X-Internal-Key only, no X-Auth-Email) fall
    through to a synthetic voc_agent identity — matches voc_complaints_api
    contract so cron workers + orchestrator continue to work unchanged.
    Human callers (browser via auth_gate) get a real rbac.user_role lookup;
    floor is org_viewer.
    """
    if not x_auth_email or not x_auth_email.strip():
        ctx = AccessContext(
            email="social-media-api-internal",
            tier="voc_agent",
        )
        request.state.access_context = ctx
        return ctx

    ctx = _resolve_access_context(request=request, x_auth_email=x_auth_email)
    request.state.access_context = ctx
    return ctx


__all__ = ["pg_conn", "require_internal_key", "get_ctx"]
