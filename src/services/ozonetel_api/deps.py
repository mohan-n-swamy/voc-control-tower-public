"""TelephonyProvider_api deps — psycopg conn + X-Internal-Key + M24 RBAC.

2026-05-15 Pass-3 Axis 7 PII guard (forward-proof):
TelephonyProvider.call_summary + TelephonyProvider.transcript carry customer-voice LLM
narrative (summary_text · key_quote · raw_text · next_action_hint).
Today the call_summary table is 0 rows in prod; the moment W2
case_summary_recommender or M11 W1 begins emitting, every read leaks
for org_viewer unless the response is routed through
mask_pii_for_tier. Wired BEFORE go-live, mirroring the
voc_complaints_api / customer_360_api / freshdesk_recent_api contract.

2026-05-16 Round 3 substrate: pg_conn is now a one-line thunk over
src.lib.fastapi_db.fastapi_sync_conn_ctx (registered role 'voc_telephony',
PG_USER default voc_telephony, password VOC_PG_TELEPHONY_PASSWORD).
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
    with fastapi_sync_conn_ctx("voc_telephony") as conn:
        yield conn


# --------------------------------------------------------------------------- #
# M24 RBAC — get_ctx dependency                                                 #
# --------------------------------------------------------------------------- #
# Late-bound lookup of pg_conn so tests can monkey-patch
# `src.services.ozonetel_api.deps.pg_conn`. Mirrors sibling services
# (voc_complaints_api / customer_360_api / freshdesk_recent_api).

_resolve_access_context = make_access_context_dep(lambda: pg_conn())


def get_ctx(
    request: Request,
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
) -> AccessContext:
    """Resolve caller tier + stash AccessContext on request.state.

    Two paths (mirrors voc_complaints_api deps):
      1. Human caller (browser via nginx auth_request): X-Auth-Email is set →
         rbac.user_role lookup; org_viewer is the implicit floor.
      2. Service-to-service caller (X-Internal-Key only, no X-Auth-Email) →
         synthetic voc_agent identity so cron workers + orchestrator + the
         workbench backend continue to work unchanged. require_internal_key
         has already gated upstream.
    """
    if not x_auth_email or not x_auth_email.strip():
        ctx = AccessContext(
            email="telephony-provider-api-internal",
            tier="voc_agent",
        )
        request.state.access_context = ctx
        return ctx

    ctx = _resolve_access_context(request=request, x_auth_email=x_auth_email)
    request.state.access_context = ctx
    return ctx


__all__ = ["pg_conn", "require_internal_key", "get_ctx"]
