"""adhoc_api idempotency — in-memory TTL dict (R2).

Keys on (entered_by, idempotency_key). 15-min TTL. Double-submit returns
same complaint_id without re-inserting. Per spec R2.

Module-level state — single-process API service, fine for our scale.
Restart wipes the cache; downstream CHECK / R10 duplicate-1h heuristic
still catches genuine duplicates.
"""

from __future__ import annotations

import threading
import time
from typing import Optional

_TTL_SECONDS = 15 * 60  # 15 min per spec R2
_lock = threading.Lock()
# key = (entered_by, idempotency_key) -> (complaint_id, inserted_at_epoch)
_cache: dict[tuple[str, str], tuple[int, float]] = {}


def _prune_locked(now: float) -> None:
    expired = [k for k, (_, ts) in _cache.items() if now - ts > _TTL_SECONDS]
    for k in expired:
        _cache.pop(k, None)


def lookup(entered_by: str, idempotency_key: str) -> Optional[int]:
    """Return complaint_id if (entered_by, key) seen within TTL; else None."""
    if not entered_by or not idempotency_key:
        return None
    now = time.time()
    with _lock:
        _prune_locked(now)
        hit = _cache.get((entered_by, idempotency_key))
        if hit is None:
            return None
        cid, ts = hit
        if now - ts > _TTL_SECONDS:
            _cache.pop((entered_by, idempotency_key), None)
            return None
        return cid


def store(entered_by: str, idempotency_key: str, complaint_id: int) -> None:
    """Record (entered_by, key) → complaint_id for TTL window."""
    if not entered_by or not idempotency_key:
        return
    now = time.time()
    with _lock:
        _cache[(entered_by, idempotency_key)] = (complaint_id, now)


def reset() -> None:
    """Tests use this; not part of public API."""
    with _lock:
        _cache.clear()
