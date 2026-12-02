"""penalty_api dependencies — psycopg conn + X-Internal-Key re-export.

Reader role (voc_orchestrator) — SELECT-only on penalty.*.

pg_conn is a one-line thunk over src.lib.fastapi_db.fastapi_sync_conn_ctx —
substrate-extracted 2026-05-16 (Round 3). Tests that monkeypatch
`src.services.penalty_api.deps.pg_conn` continue to work unchanged.
"""

from __future__ import annotations

from contextlib import contextmanager

from src.lib.fastapi_db import fastapi_sync_conn_ctx
from src.shared.middleware import require_internal_key  # noqa: F401 re-export


@contextmanager
def pg_conn():
    with fastapi_sync_conn_ctx("voc_orchestrator") as conn:
        yield conn
