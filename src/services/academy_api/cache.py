"""
Redis-backed response cache for academy-api (sync).

Primary: redis-py sync client via redis[hiredis] (REDIS_URL env var).
Fallback: in-memory dict + expiry timestamps when Redis is unreachable.
         Falls back transparently — logs a WARNING, never raises.

Keys embed the module-sync watermark (see response_key): TrainingAcademy data only
changes on a successful module sync, so a fresh sync produces a new key and
stale entries simply expire via TTL — no explicit invalidation needed.

ACADEMY_CACHE_DISABLED=1/true/yes bypasses get/set/invalidate entirely
(test suite + emergency kill-switch).

REDIS_URL default: redis://voc-ct-redis:6379/0  (docker-compose service name)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from datetime import datetime
from typing import Any

import redis
from redis.exceptions import RedisError

logger = logging.getLogger("academy-api.cache")

# --------------------------------------------------------------------------- #
# Configuration                                                                 #
# --------------------------------------------------------------------------- #

REDIS_URL: str = os.getenv("REDIS_URL", "redis://voc-ct-redis:6379/0")

# Endpoint TTLs (seconds). Analytics surfaces recompute on every sync, so a
# 10-minute cap bounds staleness when roster/exclusion rows drift between
# syncs; search is more volatile; filter options are near-static.
TTL_ANALYTICS = 600
TTL_SEARCH = 120
TTL_FILTER_OPTIONS = 1800

_CACHE_DISABLED_ENV = "ACADEMY_CACHE_DISABLED"
_CACHE_DISABLED_TRUTHY = {"1", "true", "yes"}

# In-memory fallback cap — evicts oldest-inserted beyond this size so a
# Redis outage cannot grow the dict without bound.
_FALLBACK_MAX_ENTRIES = 2048

# --------------------------------------------------------------------------- #
# Module-level Redis client (lazy-init on first use)                           #
# --------------------------------------------------------------------------- #

_redis_client: redis.Redis | None = None


def _get_redis() -> redis.Redis:
    """Return (or create) the module-level sync Redis client."""
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.from_url(
            REDIS_URL,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=1,  # fail fast if Redis is absent
            socket_timeout=1,
        )
    return _redis_client


def cache_disabled() -> bool:
    """True when ACADEMY_CACHE_DISABLED is truthy — full cache bypass."""
    return os.getenv(_CACHE_DISABLED_ENV, "").strip().lower() in _CACHE_DISABLED_TRUTHY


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
    if key in _fallback:
        del _fallback[key]  # re-insert so insertion order tracks recency
    _fallback[key] = (value, time.monotonic() + ttl_seconds)
    while len(_fallback) > _FALLBACK_MAX_ENTRIES:
        _fallback.pop(next(iter(_fallback)))  # evict oldest-inserted


def _fallback_invalidate(pattern: str) -> int:
    to_delete = [k for k in _fallback if pattern in k]
    for k in to_delete:
        del _fallback[k]
    return len(to_delete)


# --------------------------------------------------------------------------- #
# Public sync API                                                               #
# --------------------------------------------------------------------------- #


def get_cached(key: str) -> Any | None:
    """
    Return the cached value for *key*, or None on miss / expiry / disabled.

    Tries Redis first; falls back to the in-memory dict on connection error.
    """
    if cache_disabled():
        return None
    try:
        raw = _get_redis().get(key)
        if raw is None:
            return None
        return json.loads(raw)
    except RedisError as exc:
        logger.warning("Redis GET failed — using in-memory fallback: %s", exc)
        return _fallback_get(key)


def set_cached(key: str, value: Any, ttl_seconds: int) -> None:
    """
    Store *value* at *key* with a TTL (seconds); no-op when disabled.

    Tries Redis SETEX; falls back to the in-memory dict on connection error.
    """
    if cache_disabled():
        return
    serialised = json.dumps(value)
    try:
        _get_redis().setex(key, ttl_seconds, serialised)
        # Mirror into fallback so an immediate Redis failure on GET still hits cache.
        _fallback_set(key, value, ttl_seconds)
    except RedisError as exc:
        logger.warning("Redis SETEX failed — using in-memory fallback: %s", exc)
        _fallback_set(key, value, ttl_seconds)


def invalidate(pattern: str) -> int:
    """
    Remove all keys matching *pattern* (glob-style, e.g. 'TrainingAcademy:v1:summary:*').

    Uses SCAN + DEL on Redis; falls back to a substring scan of the in-memory
    dict on connection error. Returns count of evicted keys (0 when disabled).
    """
    if cache_disabled():
        return 0
    count = 0
    try:
        client = _get_redis()
        # SCAN is cursor-based; iterate until cursor returns to 0.
        cursor: int = 0
        while True:
            cursor, keys = client.scan(cursor=cursor, match=pattern, count=100)
            if keys:
                client.delete(*keys)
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


def redis_alive() -> bool:
    """
    Ping Redis and return True if reachable, False otherwise.
    Used by /readyz to include the cache backend in the health response.
    """
    if cache_disabled():
        return False
    try:
        return bool(_get_redis().ping())
    except RedisError:
        return False


# --------------------------------------------------------------------------- #
# Canonical cache-key helper                                                    #
# --------------------------------------------------------------------------- #


def _watermark_fragment(last_synced_at: Any) -> str:
    """Render the sync watermark as a stable ISO (or plain string) fragment."""
    if isinstance(last_synced_at, datetime):
        return last_synced_at.isoformat()
    return str(last_synced_at)


# Cache-key schema namespace. BUMP THIS whenever a cached RESPONSE SHAPE
# changes (a new field on OrgKPI / TrainingDetailResponse / etc.), NOT just when
# a value changes. The key is watermark-keyed, so a code deploy that changes the
# response shape but leaves the sync watermark untouched will otherwise keep
# serving the OLD shape from Redis until the next sync — exactly the 2026-07-30
# bug where /summary added filter_options but served stale {} until the cache was
# manually flushed. Bumping the namespace makes every old key a guaranteed miss,
# so a shape change is self-healing on deploy.
#   v1 -> v2: 2026-07-30, added OrgKPI.filter_options (city/dept scope filters).
#   v2 -> v3: 2026-07-30, added LearnerSearchResult.city + .reporting_manager (cascading filters).
#   v3 -> v4: 2026-07-30, added OrgKPI.filter_options.hubs (hub cascade scope filter).
CACHE_SCHEMA_VERSION = "v6"


def response_key(endpoint: str, last_synced_at: Any, **filters: Any) -> str:
    """
    Canonical response cache key:

        TrainingAcademy:{schema-version}:{endpoint}:{watermark-iso-or-str}:{sha256[:16] of filters}

    Deterministic: filters are sorted by name and serialised with
    ``sort_keys=True``; None-valued (absent) filters are excluded. False/0
    values are meaningful filters and stay in. A new sync watermark, any filter
    change, OR a CACHE_SCHEMA_VERSION bump yields a different key, so stale
    entries never collide and a response-shape change self-invalidates on deploy.
    """
    clean = {name: value for name, value in sorted(filters.items()) if value is not None}
    digest = hashlib.sha256(
        json.dumps(clean, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return f"TrainingAcademy:{CACHE_SCHEMA_VERSION}:{endpoint}:{_watermark_fragment(last_synced_at)}:{digest}"


__all__ = [
    "REDIS_URL",
    "TTL_ANALYTICS",
    "TTL_FILTER_OPTIONS",
    "TTL_SEARCH",
    "cache_disabled",
    "get_cached",
    "invalidate",
    "redis_alive",
    "response_key",
    "set_cached",
]
