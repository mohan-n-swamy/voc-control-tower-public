"""
FastAPI dependencies for email-dispatch.

1. get_db — database session stub (yields None in Phase 0).
2. Re-exports require_internal_key from shared middleware.

Auth: X-Internal-Key on all /v1/* endpoints (per LLD §Conventions).
"""

from typing import Any

from src.shared.middleware import require_internal_key  # noqa: F401 — re-exported for convenience


async def get_db() -> Any:
    """
    Yields a Postgres connection from the shared pool.
    Phase 0 stub — yields None.
    Phase 1: yield psycopg async conn from src.shared.db pool.
    """
    # TODO Phase 1: async with get_conn() as conn: yield conn
    yield None
