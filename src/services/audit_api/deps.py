"""audit_api dependencies — psycopg conn + X-Internal-Key re-export.

Connects as voc_orchestrator (reader role with SELECT on audit.pii_access).
audit-api is read-only; writes happen via audit.log_reveal(...) called by
the audit-emitting modules themselves (customer_360 reveal fns, etc.).

pg_conn is a one-line thunk over src.lib.fastapi_db.fastapi_sync_conn_ctx —
substrate-extracted 2026-05-16 (Round 3 of the substrate series). Tests
that monkeypatch `src.services.audit_api.deps.pg_conn` continue to work.
"""

from __future__ import annotations

from contextlib import contextmanager

from src.lib.fastapi_db import fastapi_sync_conn_ctx
from src.shared.middleware import require_internal_key  # noqa: F401  re-export


@contextmanager
def pg_conn():
    with fastapi_sync_conn_ctx("voc_orchestrator") as conn:
        yield conn
