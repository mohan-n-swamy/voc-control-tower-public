"""people_api deps — sync psycopg pg_conn (role voc_people) + dual-path get_ctx.

Shape: src/services/hub_org_api/deps.py one-line thunk + the
src/services/academy_api/deps.py dual-path get_ctx (X-Auth-Email human path;
X-Internal-Key service path → synthetic tier voc_agent). Per
specs/210-phone-book/lld.md §2.

voc_people is a LOGIN role (mig 195): full DML on people_profile.*,
column-scoped SELECT on people.employee, SELECT on people.hierarchy_v,
SELECT on rbac.user_role (tier resolution).

Prometheus metric singletons live HERE (not main.py) because routes_*
import them and main.py imports routes_* — importing from main would be
circular. lld.md §2 names: people_api_requests_total{route},
people_api_reveal_total, people_api_request_seconds{route}.

Tests monkey-patch `src.services.people_api.deps.pg_conn` — keep the
service-local @contextmanager symbol (do not inline the substrate call
at import sites).
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Optional

from fastapi import Header, Request
from prometheus_client import Counter, Histogram

from src.lib.fastapi_db import fastapi_sync_conn_ctx
from src.shared.auth_gate import AccessContext, make_access_context_dep
from src.shared.middleware import require_internal_key  # noqa: F401  re-export


@contextmanager
def pg_conn():
    with fastapi_sync_conn_ctx("voc_people") as conn:
        yield conn


# --------------------------------------------------------------------------- #
# Prometheus metrics (lld.md §2) — module-level singletons                      #
# --------------------------------------------------------------------------- #

people_api_requests_total = Counter(
    "people_api_requests_total",
    "people_api requests by route",
    ["route"],
)
people_api_reveal_total = Counter(
    "people_api_reveal_total",
    "Emergency-contact reveals (audited via people_profile.access_log)",
)
people_api_request_seconds = Histogram(
    "people_api_request_seconds",
    "people_api request latency by route",
    ["route"],
)


# make_access_context_dep captures pg_conn in a closure; resolve by name on
# each call so tests monkey-patching deps.pg_conn still intercept the lookup.
_resolve_access_context = make_access_context_dep(lambda: pg_conn())


def get_ctx(
    request: Request,
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
    x_internal_key: Optional[str] = Header(default=None, alias="X-Internal-Key"),
) -> AccessContext:
    """FastAPI dependency. Resolves caller tier + stashes ctx on request.state.

    Two paths (identical policy to academy_api / voc_complaints_api):
      1. Human caller: X-Auth-Email set → shared lib resolves rbac.user_role
         → AccessContext with real tier. org_viewer is the implicit floor.
      2. Service-to-service: no X-Auth-Email → validate X-Internal-Key before
         creating the system context tier='voc_agent'.
    """
    if not x_auth_email or not x_auth_email.strip():
        require_internal_key(x_internal_key)
        ctx = AccessContext(
            email="people-api-internal",
            tier="voc_agent",
        )
        request.state.access_context = ctx
        return ctx

    ctx = _resolve_access_context(request=request, x_auth_email=x_auth_email)
    request.state.access_context = ctx
    return ctx


__all__ = [
    "pg_conn",
    "require_internal_key",
    "get_ctx",
    "people_api_requests_total",
    "people_api_reveal_total",
    "people_api_request_seconds",
]
