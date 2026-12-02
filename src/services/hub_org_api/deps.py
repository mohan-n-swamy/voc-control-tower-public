"""hub_org_api dependencies — psycopg conn + X-Internal-Key re-export.

PG_USER default = voc_hub_org (per migration grants).

pg_conn is a one-line thunk over src.lib.fastapi_db.fastapi_sync_conn_ctx —
substrate-extracted 2026-05-16 (Round 3). Tests that monkeypatch
`src.services.hub_org_api.deps.pg_conn` continue to work unchanged.
"""

from __future__ import annotations

from contextlib import contextmanager

from src.lib.fastapi_db import fastapi_sync_conn_ctx
from src.shared.middleware import require_internal_key  # noqa: F401 re-export


@contextmanager
def pg_conn():
    with fastapi_sync_conn_ctx("voc_hub_org") as conn:
        yield conn
