"""
Service-scoped asyncpg pool for freshdesk-webhook.

Mirrors the pattern in src/services/voc_orchestrator/pool.py — each service
owns its pool singleton.  Sole-writer grants per 008_roles_and_grants.sql:
voc_freshdesk_webhook can INSERT into webhook.event and nps.callback_queue.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator

_pool: Any = None


def _strip_driver_prefix(dsn: str) -> str:
    for suffix in ("+asyncpg", "+psycopg"):
        if suffix in dsn:
            return dsn.replace(suffix, "", 1)
    return dsn


async def init(dsn: str, min_size: int = 3, max_size: int = 8) -> None:
    """Open pool.  Called during FastAPI lifespan startup."""
    import asyncpg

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
    return _pool


def set_pool(p: Any) -> None:
    """Allow tests to inject a mock pool."""
    global _pool
    _pool = p


@asynccontextmanager
async def acquire() -> AsyncGenerator:
    if _pool is None:
        raise RuntimeError("freshdesk-webhook DB pool not initialised.")
    async with _pool.acquire() as conn:
        yield conn
