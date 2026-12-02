"""request_journey_api dependencies — psycopg conn + X-Internal-Key + M24 RBAC.

2026-05-15 Pass-3 Axis 7 PII guard: added get_ctx so the 3 read endpoints
(/v1/request/{id}/timeline, /v1/by-specialist, /v1/by-patient) can route
through mask_pii_for_tier. request_journey.event has 510K rows with
payload_text non-null + actor_name spec'd to carry customer-staff
identifier — forward-proof now per Axis 7 P1.

Mirrors voc_complaints_api/deps.py contract (service-to-service callers
without X-Auth-Email fall through to a synthetic voc_agent identity).

2026-05-16 Round 3 substrate: pg_conn is now a one-line thunk over
src.lib.fastapi_db.fastapi_sync_conn_ctx (role voc_request_journey,
PG_USER default voc_request_journey, password VOC_PG_REQUEST_JOURNEY_PASSWORD).
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Optional

from fastapi import Header, Request

from src.lib.fastapi_db import fastapi_sync_conn_ctx
from src.shared.auth_gate import AccessContext, make_access_context_dep
from src.shared.middleware import require_internal_key  # noqa: F401 re-export


@contextmanager
def pg_conn():
    with fastapi_sync_conn_ctx("voc_request_journey") as conn:
        yield conn


# --------------------------------------------------------------------------- #
# M24 RBAC — get_ctx dependency                                                 #
# --------------------------------------------------------------------------- #
# Tier resolution + access_log writes use the same voc_request_journey role
# (granted SELECT on rbac.user_role + INSERT on rbac.access_log via mig 091).
# Late-bound so tests can monkey-patch
# `src.services.request_journey_api.deps.pg_conn`.

_resolve_access_context = make_access_context_dep(lambda: pg_conn())


def get_ctx(
    request: Request,
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
) -> AccessContext:
    """Resolve caller tier + stash AccessContext on request.state.

    Service-to-service callers (X-Internal-Key only, no X-Auth-Email) fall
    through to a synthetic voc_agent identity — matches voc_complaints_api +
    customer_360_api contract so internal panel fetchers + cron workers
    continue to work unchanged. Human browser callers via auth_gate get a
    real rbac.user_role lookup; floor is org_viewer.
    """
    if not x_auth_email or not x_auth_email.strip():
        ctx = AccessContext(
            email="request-journey-api-internal",
            tier="voc_agent",
        )
        request.state.access_context = ctx
        return ctx

    ctx = _resolve_access_context(request=request, x_auth_email=x_auth_email)
    request.state.access_context = ctx
    return ctx


__all__ = ["pg_conn", "require_internal_key", "get_ctx"]
