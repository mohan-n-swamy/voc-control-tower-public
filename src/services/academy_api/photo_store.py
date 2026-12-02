"""F36 learner-photo service wrapper over ``src.lib.photo_store``.

Keeps the TrainingAcademy-specific storage root (``ACADEMY_PHOTO_DIR``) and the
learner-photo URL space; byte validation, opaque keys, atomic replacement,
and traversal guards live in the shared lib. ``PHOTO_DIR`` is read at call
time so tests may monkeypatch it on this module.
"""

from __future__ import annotations

import os
from pathlib import Path

from src.lib import photo_store as _lib
from src.lib.photo_store import (
    PHOTO_ALLOWED,
    PHOTO_MAX_BYTES,
    PhotoTooLargeError,
    decode_photo,
    new_storage_key,
    s3_enabled,
)

PHOTO_DIR = Path(os.getenv("ACADEMY_PHOTO_DIR", "/var/lib/TrainingAcademy/photos"))


def photo_path(storage_key: str) -> Path:
    """Resolve a DB storage key inside PHOTO_DIR; reject any foreign shape."""
    return _lib.photo_path(storage_key, PHOTO_DIR)


def write_photo_atomic(raw: bytes, storage_key: str) -> Path:
    """Durably write bytes then atomically publish the immutable file."""
    return _lib.write_photo_atomic(raw, storage_key, PHOTO_DIR)


def remove_photo(storage_key: str) -> None:
    """Best-effort caller primitive; validates key before deletion."""
    _lib.remove_photo(storage_key, PHOTO_DIR)


def read_photo(storage_key: str) -> bytes | None:
    """Stored bytes from disk or S3, or None when absent."""
    return _lib.read_photo(storage_key, PHOTO_DIR)


def photo_url(storage_key: str) -> str:
    """Authenticated same-origin GET URL for an uploaded photo."""
    _lib.photo_path(storage_key, PHOTO_DIR)  # validate before reflecting into a URL
    return f"/v1/TrainingAcademy/learner-photo/file/{storage_key}"


__all__ = [
    "PHOTO_ALLOWED",
    "PHOTO_DIR",
    "PHOTO_MAX_BYTES",
    "PhotoTooLargeError",
    "decode_photo",
    "new_storage_key",
    "photo_path",
    "photo_url",
    "read_photo",
    "remove_photo",
    "s3_enabled",
    "write_photo_atomic",
]
