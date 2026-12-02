"""
case-summary-api dependencies.

DB connection (psycopg) + Anthropic client. Re-exports require_internal_key
for X-Internal-Key auth on all /v1/* endpoints.

2026-05-15 PII guard sibling-cleanup: added get_ctx so route handlers can
gate the synthesis_text payload through mask_pii_for_tier. Synthesis text
is LLM-generated free narrative that can regurgitate PII from upstream
extractions, so org_viewer must see scrubbed copy.

2026-05-16 Round 3 substrate: pg_conn is now a one-line thunk over
src.lib.fastapi_db.fastapi_sync_conn_ctx (role voc_case_summary, PG_USER
default voc_case_summary — per mig 017).
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Optional

from fastapi import Header, Request

from src.lib.fastapi_db import fastapi_sync_conn_ctx
from src.shared.auth_gate import AccessContext, make_access_context_dep
from src.shared.middleware import require_internal_key  # noqa: F401 — re-exported


@contextmanager
def pg_conn():
    with fastapi_sync_conn_ctx("voc_case_summary") as conn:
        yield conn


def build_anthropic_client() -> Any:
    """Construct an anthropic.Anthropic client. Raises if ANTHROPIC_API_KEY unset."""
    import anthropic  # type: ignore[import]

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY env var not set")
    return anthropic.Anthropic(api_key=api_key)


# --------------------------------------------------------------------------- #
# M24 RBAC — get_ctx dependency                                                 #
# --------------------------------------------------------------------------- #
# Late-bound lookup of pg_conn so tests can monkey-patch
# `src.services.case_summary_api.deps.pg_conn`.

_resolve_access_context = make_access_context_dep(lambda: pg_conn())


def get_ctx(
    request: Request,
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
) -> AccessContext:
    """Resolve caller tier + stash AccessContext on request.state.

    Service-to-service (X-Internal-Key, no X-Auth-Email) → synthetic voc_agent;
    matches voc_complaints_api contract so the workbench backend + bridge worker
    continue to see raw synthesis text. Human browser callers get real
    rbac.user_role lookup with org_viewer as the implicit floor.
    """
    if not x_auth_email or not x_auth_email.strip():
        ctx = AccessContext(
            email="case-summary-api-internal",
            tier="voc_agent",
        )
        request.state.access_context = ctx
        return ctx

    ctx = _resolve_access_context(request=request, x_auth_email=x_auth_email)
    request.state.access_context = ctx
    return ctx


__all__ = ["pg_conn", "build_anthropic_client", "require_internal_key", "get_ctx"]
