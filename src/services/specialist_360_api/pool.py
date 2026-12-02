"""
Service-scoped asyncpg pool for specialist-360-api.

Each service owns its own pool singleton.  This module mirrors the pattern
established by voc_orchestrator/pool.py so tests can override this service's
pool independently without affecting other services.

Pool is initialised in main.py lifespan and torn down on shutdown.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator

_pool: Any = None  # asyncpg.Pool once init() is called


def _strip_driver_prefix(dsn: str) -> str:
    """asyncpg expects 'postgresql://' not 'postgresql+psycopg://'."""
    for suffix in ("+asyncpg", "+psycopg"):
        if suffix in dsn:
            return dsn.replace(suffix, "", 1)
    return dsn


async def init(dsn: str, min_size: int = 8, max_size: int = 32) -> None:
    """Open pool.  Called during FastAPI lifespan startup.

    Pool-sizing rationale (M26 iter-2, audit ref m26-stress-test-iter1.md §F1):
    M26 /v2/specialist/{id}/full-detail fans out across 8 panels via asyncio.gather;
    each panel acquires its OWN pool connection. max_size=8 left ZERO headroom
    for sibling routes (search, identity_v2, composition_v2) and degraded to
    50%+ null panels on the second concurrent caller.

    max_size=32 = 4x headroom for 4 concurrent /full-detail callers.
    min_size=8  = enough warm conns to serve a single full-detail without
                  cold-start panel timeouts.
    """
    import asyncpg  # lazy — not available in CI without pip install

    global _pool
    _pool = await asyncpg.create_pool(
        _strip_driver_prefix(dsn),
        min_size=min_size,
        max_size=max_size,
        command_timeout=60,
    )


async def close() -> None:
    """Close pool.  Called during FastAPI lifespan shutdown."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def get() -> Any:
    """Return pool or None."""
    return _pool


def set_pool(p: Any) -> None:
    """Allow tests to inject a mock pool without patching internals."""
    global _pool
    _pool = p


@asynccontextmanager
async def acquire() -> AsyncGenerator:
    """Acquire a connection from the pool."""
    if _pool is None:
        raise RuntimeError("specialist-360-api DB pool not initialised.")
    async with _pool.acquire() as conn:
        yield conn
