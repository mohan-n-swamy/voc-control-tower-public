"""
Postgres asyncpg connection pool + advisory-lock helper.

Each service initialises its OWN pool in its lifespan (not shared across
processes). Pool size: 5-10 connections per service (per LLD §Conventions).

Usage:
    from src.shared.db import init_pool, close_pool, get_conn

    # In FastAPI lifespan:
    await init_pool(settings.pg_dsn)   # startup
    await close_pool()                  # shutdown

    # In route handlers (via get_conn dependency):
    async with get_conn() as conn:
        await conn.execute("SELECT 1")

Connection string format: postgresql://user:pass@host:port/db
asyncpg parses postgresql:// and postgresql+asyncpg:// (strips the driver prefix).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, AsyncGenerator

if TYPE_CHECKING:
    pass

# --------------------------------------------------------------------------- #
# Module-level pool — one per service process                                   #
# --------------------------------------------------------------------------- #

_pool: Any = None  # asyncpg.Pool once initialised


def _strip_driver_prefix(dsn: str) -> str:
    """
    asyncpg expects 'postgresql://...' not 'postgresql+psycopg://...'
    Strip the +driver suffix if present.
    """
    if "+asyncpg" in dsn:
        return dsn.replace("+asyncpg", "", 1)
    if "+psycopg" in dsn:
        return dsn.replace("+psycopg", "", 1)
    return dsn


async def init_pool(dsn: str, min_size: int = 5, max_size: int = 10) -> None:
    """
    Open an asyncpg connection pool.  Called once during FastAPI lifespan startup.

    Args:
        dsn:      postgresql://user:pass@host:port/db
        min_size: minimum idle connections (default 5)
        max_size: maximum pool size (default 10)
    """
    import asyncpg  # lazy import — not installed in test env unless asyncpg is available

    global _pool
    clean_dsn = _strip_driver_prefix(dsn)
    _pool = await asyncpg.create_pool(
        clean_dsn,
        min_size=min_size,
        max_size=max_size,
        command_timeout=60,
    )


async def close_pool() -> None:
    """Close the pool gracefully.  Called during FastAPI lifespan shutdown."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


@asynccontextmanager
async def get_conn() -> AsyncGenerator:
    """
    Async context manager: acquires a connection from the pool, yields it,
    releases it back on exit (including on exception).

    Raises RuntimeError if pool not initialised (lifespan startup failed or
    pool not set up in this service).  /readyz catches this and returns 503.
    """
    if _pool is None:
        raise RuntimeError("DB pool not initialised — call init_pool() first.")
    async with _pool.acquire() as conn:
        yield conn


def get_pool() -> Any:
    """Return the pool object (may be None if not yet initialised)."""
    return _pool


# --------------------------------------------------------------------------- #
# Advisory-lock helper (per LLD §2.5 pipeline dedup contract)                   #
# --------------------------------------------------------------------------- #


@asynccontextmanager
async def advisory_lock(conn: Any, key: int) -> AsyncGenerator:
    """
    Acquires pg_advisory_xact_lock(key) on *conn* for the duration of the
    current transaction.  Lock is transaction-scoped and released automatically
    on commit/rollback — no explicit unlock needed.

    Per LLD §2.5: used by the orchestrator to prevent concurrent pipeline runs
    for the same pipeline+window combination.

    Raises asyncpg.PostgresError on lock acquisition failure (surfaced as 409).
    """
    await conn.execute("SELECT pg_advisory_xact_lock($1)", key)
    yield
