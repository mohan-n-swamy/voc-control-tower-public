"""
Redis-backed cache for specialist-360-api.

Primary: asyncio Redis client via redis[hiredis] (REDIS_URL env var).
Fallback: in-memory dict + expiry timestamps when Redis is unreachable.
         Falls back transparently — logs a WARNING, never raises.

Same public API as the former in-memory stub so call sites need only add
`await` (get_cached / set_cached / invalidate are now coroutines).

REDIS_URL default: redis://voc-ct-redis:6379/0  (docker-compose service name)
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

import redis.asyncio as aioredis
from redis.asyncio.client import Redis
from redis.exceptions import RedisError

logger = logging.getLogger("specialist-360-api.cache")

# --------------------------------------------------------------------------- #
# Configuration                                                                 #
# --------------------------------------------------------------------------- #

REDIS_URL: str = os.getenv("REDIS_URL", "redis://voc-ct-redis:6379/0")

# --------------------------------------------------------------------------- #
# Module-level Redis client (lazy-init on first use)                           #
# --------------------------------------------------------------------------- #

_redis_client: Redis | None = None


def _get_redis() -> Redis:
    """Return (or create) the module-level asyncio Redis client."""
    global _redis_client
    if _redis_client is None:
        _redis_client = aioredis.from_url(
            REDIS_URL,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=1,  # fail fast if Redis is absent
            socket_timeout=1,
        )
    return _redis_client


# --------------------------------------------------------------------------- #
# In-memory fallback store — (value, expires_at) pairs                         #
# --------------------------------------------------------------------------- #

_fallback: dict[str, tuple[Any, float]] = {}


def _fallback_get(key: str) -> Any | None:
    entry = _fallback.get(key)
    if entry is None:
        return None
    value, expires_at = entry
    if time.monotonic() > expires_at:
        del _fallback[key]
        return None
    return value


def _fallback_set(key: str, value: Any, ttl_seconds: int) -> None:
    _fallback[key] = (value, time.monotonic() + ttl_seconds)


def _fallback_invalidate(pattern: str) -> int:
    to_delete = [k for k in _fallback if pattern in k]
    for k in to_delete:
        del _fallback[k]
    return len(to_delete)


# --------------------------------------------------------------------------- #
# Public async API                                                              #
# --------------------------------------------------------------------------- #


async def get_cached(key: str) -> Any | None:
    """
    Return the cached value for *key*, or None on miss / expiry.

    Tries Redis first; falls back to the in-memory dict on connection error.
    """
    try:
        raw = await _get_redis().get(key)
        if raw is None:
            return None
        return json.loads(raw)
    except RedisError as exc:
        logger.warning("Redis GET failed — using in-memory fallback: %s", exc)
        return _fallback_get(key)


async def set_cached(key: str, value: Any, ttl_seconds: int = 3600) -> None:
    """
    Store *value* at *key* with a TTL (seconds).

    Tries Redis SETEX; falls back to the in-memory dict on connection error.
    """
    serialised = json.dumps(value)
    try:
        await _get_redis().setex(key, ttl_seconds, serialised)
        # Mirror into fallback so an immediate Redis failure on GET still hits cache.
        _fallback_set(key, value, ttl_seconds)
    except RedisError as exc:
        logger.warning("Redis SETEX failed — using in-memory fallback: %s", exc)
        _fallback_set(key, value, ttl_seconds)


async def invalidate(pattern: str) -> int:
    """
    Remove all keys matching *pattern* (glob-style, e.g. 'specialist:profile:*').

    Uses SCAN + DEL on Redis; falls back to a startswith/contains scan of the
    in-memory dict on connection error.

    Returns count of evicted keys.
    """
    count = 0
    try:
        client = _get_redis()
        # SCAN is cursor-based; iterate until cursor returns to 0.
        cursor: int = 0
        while True:
            cursor, keys = await client.scan(cursor=cursor, match=pattern, count=100)
            if keys:
                await client.delete(*keys)
                count += len(keys)
            if cursor == 0:
                break
    except RedisError as exc:
        logger.warning("Redis SCAN/DEL failed — using in-memory fallback: %s", exc)
        count = _fallback_invalidate(pattern)
    else:
        # Also clear the fallback mirror (pattern may be a prefix, not glob).
        _fallback_invalidate(pattern)
    return count


# --------------------------------------------------------------------------- #
# Health check                                                                  #
# --------------------------------------------------------------------------- #


async def redis_alive() -> bool:
    """
    Ping Redis and return True if reachable, False otherwise.
    Used by /readyz to include Redis in the health response.
    """
    try:
        return await _get_redis().ping()
    except RedisError:
        return False


# --------------------------------------------------------------------------- #
# Canonical cache-key helpers (unchanged)                                       #
# --------------------------------------------------------------------------- #


def cache_key_profile(specialist_id: int) -> str:
    """Canonical cache key for a full FieldSpecialist profile."""
    return f"specialist:profile:{specialist_id}"


def cache_key_percentiles(specialist_id: int, window: str) -> str:
    """Canonical cache key for percentile window (90d or lifetime)."""
    return f"specialist:percentiles:{specialist_id}:{window}"
