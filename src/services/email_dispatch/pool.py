"""
Service-scoped asyncpg pool for email-dispatch.

Mirrors the pattern in src/services/freshdesk_webhook/pool.py — each service
owns its pool singleton.  Sole-writer grants per 008_roles_and_grants.sql:
voc_email_dispatch can INSERT into email_dispatch.log.

Pool is initialised in main.py lifespan and torn down on shutdown.
Phase 0: init() is not yet called — pool stays None; /readyz returns 503.
Phase 1: lifespan calls init(settings.pg_dsn).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator

_pool: Any = None


def _strip_driver_prefix(dsn: str) -> str:
    """asyncpg expects 'postgresql://' not 'postgresql+psycopg://'."""
    for suffix in ("+asyncpg", "+psycopg"):
        if suffix in dsn:
            return dsn.replace(suffix, "", 1)
    return dsn


async def init(dsn: str, min_size: int = 2, max_size: int = 5) -> None:
    """Open pool.  Called during FastAPI lifespan startup."""
    import asyncpg  # lazy — not available in CI without pip install

    global _pool
    _pool = await asyncpg.create_pool(
        _strip_driver_prefix(dsn),
        min_size=min_size,
        max_size=max_size,
        command_timeout=30,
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
        raise RuntimeError("email-dispatch DB pool not initialised.")
    async with _pool.acquire() as conn:
        yield conn
