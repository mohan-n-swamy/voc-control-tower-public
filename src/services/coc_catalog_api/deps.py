"""coc_catalog_api dependencies — psycopg conn + X-Internal-Key auth re-export.

pg_conn is a one-line thunk over src.lib.fastapi_db.fastapi_sync_conn_ctx —
substrate-extracted 2026-05-16. The role 'voc_coc_catalog' is registered in
the shared lib's _SERVICE_REGISTRY (PG_USER default = voc_coc_catalog per
migration 042).

Tests that monkeypatch `src.services.coc_catalog_api.deps.pg_conn` continue
to work — the symbol remains a service-local @contextmanager, only its body
delegates.
"""

from __future__ import annotations

from contextlib import contextmanager

from src.lib.fastapi_db import fastapi_sync_conn_ctx
from src.shared.middleware import require_internal_key  # noqa: F401 — re-exported


@contextmanager
def pg_conn():
    """Yield a psycopg connection (substrate via src.lib.fastapi_db)."""
    with fastapi_sync_conn_ctx("voc_coc_catalog") as conn:
        yield conn
