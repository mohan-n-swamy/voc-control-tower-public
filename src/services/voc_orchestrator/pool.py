"""
Service-scoped asyncpg pool for voc-orchestrator.

Each service owns its own pool singleton.  This module is a thin wrapper
around src.shared.db so that tests can override just this service's pool
without affecting other services.

Pool is initialised in main.py lifespan and torn down on shutdown.
Deps (get_conn) read from this module's _pool reference, not src.shared.db._pool.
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


async def init(dsn: str, min_size: int = 5, max_size: int = 10) -> None:
    """Open pool.  Called during FastAPI lifespan startup."""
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
        raise RuntimeError("voc-orchestrator DB pool not initialised.")
    async with _pool.acquire() as conn:
        yield conn
