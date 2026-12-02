"""
FastAPI dependencies for voc-orchestrator.

get_db:
  Yields an asyncpg connection from the service-scoped pool.
  If the pool is not yet initialised (startup failed or not yet called),
  raises a 503 so the caller can retry rather than crashing.

  Tests inject a mock via app.dependency_overrides[get_db].
"""

from typing import Any, AsyncGenerator

from fastapi import HTTPException

from src.services.voc_orchestrator import pool as _svc_pool
from src.shared.middleware import require_internal_key  # noqa: F401 (re-exported for downstream imports)


async def get_db() -> AsyncGenerator[Any, None]:
    """
    Yields an asyncpg connection from the voc-orchestrator pool.

    503 if pool is not initialised (startup failed or asyncpg not installed).
    The connection is auto-released back to the pool when the generator exits.
    """
    p = _svc_pool.get()
    if p is None:
        raise HTTPException(
            status_code=503,
            detail="DB pool not ready — voc-orchestrator starting up or DB unreachable.",
        )
    async with p.acquire() as conn:
        yield conn
