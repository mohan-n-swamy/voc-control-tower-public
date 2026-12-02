"""customer_360_api deps — psycopg conn + X-Internal-Key + M24 RBAC.

2026-05-15 PII guard sibling-cleanup: added get_ctx so route handlers can
gate on AccessContext.tier and route the response payload through
mask_pii_for_tier. Mirrors voc_complaints_api/deps.py contract.

2026-05-16 Round 3 substrate: pg_conn is now a one-line thunk over
src.lib.fastapi_db.fastapi_sync_conn_ctx (role voc_orchestrator).
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Optional

from fastapi import Header, Request

from src.lib.fastapi_db import fastapi_sync_conn_ctx
from src.shared.auth_gate import AccessContext, make_access_context_dep
from src.shared.middleware import require_internal_key  # noqa: F401


@contextmanager
def pg_conn():
    with fastapi_sync_conn_ctx("voc_orchestrator") as conn:
        yield conn


# --------------------------------------------------------------------------- #
# M24 RBAC — get_ctx dependency                                                 #
# --------------------------------------------------------------------------- #
# Late-bound lookup of pg_conn so tests can monkey-patch
# `src.services.customer_360_api.deps.pg_conn`.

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
            email="customer-360-api-internal",
            tier="voc_agent",
        )
        request.state.access_context = ctx
        return ctx

    ctx = _resolve_access_context(request=request, x_auth_email=x_auth_email)
    request.state.access_context = ctx
    return ctx


__all__ = ["pg_conn", "require_internal_key", "get_ctx"]
