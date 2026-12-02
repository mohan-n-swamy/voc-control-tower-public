"""freshdesk_recent_api dependencies — psycopg sync conn + X-Internal-Key.

Connects as `voc_orchestrator` (reader role with SELECT grant on the
freshdesk_recent schema per mig 067 §5). Read-only; writes happen in the
W3 worker under `voc_freshdesk_recent` credentials.

2026-05-15 PII guard sibling-cleanup: added get_ctx so route handlers can
gate the fd_subject payload through mask_pii_for_tier. fd_subject is
customer-typed ticket subject text (PII regurgitation surface).

2026-05-16 Round 3 substrate: pg_conn is now a one-line thunk over
src.lib.fastapi_db.fastapi_sync_conn_ctx — was 20 lines of inline DSN
compose duplicated across 14 services.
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
    with fastapi_sync_conn_ctx("voc_orchestrator") as conn:
        yield conn


# --------------------------------------------------------------------------- #
# M24 RBAC — get_ctx dependency                                                 #
# --------------------------------------------------------------------------- #
# Late-bound lookup of pg_conn so tests can monkey-patch
# `src.services.freshdesk_recent_api.deps.pg_conn`.

_resolve_access_context = make_access_context_dep(lambda: pg_conn())


def get_ctx(
    request: Request,
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
) -> AccessContext:
    """Resolve caller tier + stash AccessContext on request.state.

    Service-to-service (X-Internal-Key, no X-Auth-Email) → synthetic voc_agent;
    matches voc_complaints_api contract. Internal panel fetchers (voc-complaints
    /full freshdesk_recent panel) continue to see raw fd_subject.
    """
    if not x_auth_email or not x_auth_email.strip():
        ctx = AccessContext(
            email="freshdesk-recent-api-internal",
            tier="voc_agent",
        )
        request.state.access_context = ctx
        return ctx

    ctx = _resolve_access_context(request=request, x_auth_email=x_auth_email)
    request.state.access_context = ctx
    return ctx


__all__ = ["pg_conn", "require_internal_key", "get_ctx"]
