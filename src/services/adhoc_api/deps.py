"""adhoc_api deps — two DSNs (orchestrator vs adhoc) + X-Internal-Key re-export.

Single-writer canon (mig 071 §5):
  - voc_adhoc is the INSERT writer for adhoc.complaint + complaint_history +
    extractor_log, and the UPDATE writer for the llm_* columns + audit cols
    on complaint.
  - voc_orchestrator gets SELECT + column-level UPDATE on the override_*,
    status, lifecycle, specialist_id, edited_* cols (PATCH path).

API service holds BOTH DSNs; pg_conn uses orchestrator (reader), pg_conn_write
uses voc_adhoc. Mirrors M14 social-media-api / M12 W3 freshdesk_recent_api.

2026-05-15 PII guard sibling-cleanup: added get_ctx so route handlers can
gate the raw_content / llm_summary / override_summary payload through
mask_pii_for_tier. raw_content is customer-typed prose (highest PII-
regurgitation risk in the codebase).

2026-05-16 Round 3 substrate: both pg_conn + pg_conn_write are one-line
thunks over src.lib.fastapi_db.fastapi_sync_conn_ctx. The substrate roles
'voc_complaints_reader' (orchestrator-with-VOC_ORCHESTRATOR_DATABASE_URL
override) and 'voc_adhoc' (writer-with-WORKER_DATABASE_URL override)
encode the per-role DSN-precedence canon. Tests that monkeypatch
`src.services.adhoc_api.deps.pg_conn` AND `pg_conn_write` continue to work.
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
    """Reader DSN — voc_orchestrator. SELECT + override_* / status PATCH UPDATEs.

    Substrate role 'voc_complaints_reader' (also used by voc_complaints_api):
    pre-checks VOC_ORCHESTRATOR_DATABASE_URL before DATABASE_URL fallback,
    matching the legacy _orchestrator_dsn() helper.
    """
    with fastapi_sync_conn_ctx("voc_complaints_reader") as conn:
        yield conn


@contextmanager
def pg_conn_write():
    """Writer DSN — voc_adhoc. INSERT on complaint / history / extractor_log
    + UPDATE on llm_* / raw_* / audit cols.

    Substrate role 'voc_adhoc': pre-checks WORKER_DATABASE_URL as the
    explicit override env (matches legacy _adhoc_dsn() precedence —
    WORKER_DATABASE_URL is the deploy-side systemd-timer overlay used by
    the bridge worker; same env shadows the API writer-path).
    """
    with fastapi_sync_conn_ctx("voc_adhoc") as conn:
        yield conn


# --------------------------------------------------------------------------- #
# M24 RBAC — get_ctx dependency                                                 #
# --------------------------------------------------------------------------- #
# Use the orchestrator pg_conn for tier resolution (voc_orchestrator has the
# SELECT grant on rbac.user_role per mig 084). Late-bound so tests can
# monkey-patch `src.services.adhoc_api.deps.pg_conn`.

_resolve_access_context = make_access_context_dep(lambda: pg_conn())


def get_ctx(
    request: Request,
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
) -> AccessContext:
    """Resolve caller tier + stash AccessContext on request.state.

    Service-to-service (X-Internal-Key, no X-Auth-Email) → synthetic voc_agent;
    matches voc_complaints_api contract. Workbench backend + extractor
    background tasks continue to see raw content unchanged.
    """
    if not x_auth_email or not x_auth_email.strip():
        ctx = AccessContext(
            email="adhoc-api-internal",
            tier="voc_agent",
        )
        request.state.access_context = ctx
        return ctx

    ctx = _resolve_access_context(request=request, x_auth_email=x_auth_email)
    request.state.access_context = ctx
    return ctx


__all__ = [
    "pg_conn",
    "pg_conn_write",
    "require_internal_key",
    "get_ctx",
]
