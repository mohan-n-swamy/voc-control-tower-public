"""FieldSpecialist portrait URL and batch override over the shared filesystem store."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from src.lib.photo_store import photo_path

PHOTO_DIR = Path(os.getenv("SPECIALIST_PHOTO_DIR", "/var/lib/specialist/photos"))


def photo_url(storage_key: str) -> str:
    """Same-origin authenticated path; never expose the Scheduler download URL."""
    photo_path(storage_key, PHOTO_DIR)
    return f"/specialist-360/v2/identity/photo/file/{storage_key}"


async def apply_photo_overrides(conn: Any, rows: Sequence[Mapping[str, Any]]) -> list[dict]:
    """Resolve this result's FieldSpecialist IDs once, retaining each existing fallback."""
    if not rows:
        return []
    photos = await conn.fetch(
        "SELECT specialist_id, storage_key FROM specialist_360.photo WHERE specialist_id = ANY($1::bigint[])",
        list(dict.fromkeys(row["specialist_id"] for row in rows)),
    )
    urls = {row["specialist_id"]: photo_url(row["storage_key"]) for row in photos}
    return [dict(row, photo_url=urls.get(row["specialist_id"], row.get("photo_url"))) for row in rows]
