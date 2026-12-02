"""Shared photo filesystem primitives (lifted from academy_api F36).

Database ownership stays with each service's routes so the filesystem write
and metadata transaction are visibly coupled. This module owns only validated
bytes, opaque storage keys, atomic file replacement, and traversal-safe reads.

Directory-explicit: every path-touching function takes ``photo_dir`` so each
service (TrainingAcademy learner photos, people_api profile photos) configures its own
storage root and URL space in a thin service-local wrapper.

Object storage: when ``PHOTO_S3_BUCKET`` is set, bytes live in S3 instead of on
disk (the ops EKS deployment has no persistent volumes). A ``photo_dir`` maps to
``s3://$PHOTO_S3_BUCKET/$PHOTO_S3_PREFIX/<parent>-<name>/<key>``, e.g.
``/var/lib/TrainingAcademy/photos`` -> ``voc-control-tower/TrainingAcademy-photos/<key>``.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import tempfile
import uuid
from pathlib import Path

PHOTO_MAX_BYTES = 2 * 1024 * 1024
PHOTO_ALLOWED = frozenset({"image/jpeg", "image/png"})
_MAX_BASE64_CHARS = 4 * ((PHOTO_MAX_BYTES + 2) // 3)

_STORAGE_KEY_RE = re.compile(r"^[0-9a-f]{32}\.(?:jpg|png)$")
_SIGNATURES = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
}


class PhotoTooLargeError(ValueError):
    """Raised when decoded photo bytes exceed the 2 MiB ceiling."""


def decode_photo(photo_data: str, content_type: str) -> bytes:
    """Decode base64 and verify declared MIME against the file signature."""
    if content_type not in PHOTO_ALLOWED:
        raise ValueError(f"content_type must be one of {sorted(PHOTO_ALLOWED)}")
    encoded = photo_data.strip()
    if len(encoded) > _MAX_BASE64_CHARS:
        raise PhotoTooLargeError("photo exceeds 2 MiB")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("photo_data is not valid base64") from exc
    if not raw:
        raise ValueError("photo_data is empty")
    if len(raw) > PHOTO_MAX_BYTES:
        raise PhotoTooLargeError("photo exceeds 2 MiB")
    if not any(raw.startswith(signature) for signature in _SIGNATURES[content_type]):
        raise ValueError("photo bytes do not match content_type")
    return raw


def new_storage_key(content_type: str) -> str:
    """Return an opaque, path-safe immutable filename."""
    ext = "jpg" if content_type == "image/jpeg" else "png"
    return f"{uuid.uuid4().hex}.{ext}"


def photo_path(storage_key: str, photo_dir: Path) -> Path:
    """Resolve a DB storage key inside photo_dir; reject any foreign shape."""
    if not _STORAGE_KEY_RE.fullmatch(storage_key):
        raise ValueError("photo storage key invalid")
    return photo_dir / storage_key


def s3_enabled() -> bool:
    return bool(os.getenv("PHOTO_S3_BUCKET", "").strip())


def _s3_client():
    import boto3

    return boto3.client("s3")


def s3_location(storage_key: str, photo_dir: Path) -> tuple[str, str]:
    """Bucket and object key for a validated storage key under photo_dir."""
    photo_path(storage_key, photo_dir)
    prefix = os.getenv("PHOTO_S3_PREFIX", "").strip("/")
    folder = f"{photo_dir.parent.name}-{photo_dir.name}"
    key = "/".join(part for part in (prefix, folder, storage_key) if part)
    return os.environ["PHOTO_S3_BUCKET"].strip(), key


def _s3_error(exc: Exception) -> OSError:
    # Callers already treat OSError as "storage failed"; keep that contract for S3.
    return OSError(f"photo object store failed: {exc}")


def read_photo(storage_key: str, photo_dir: Path) -> bytes | None:
    """Stored bytes, or None when absent. Callers own metadata checks."""
    if s3_enabled():
        bucket, key = s3_location(storage_key, photo_dir)
        client = _s3_client()
        try:
            return client.get_object(Bucket=bucket, Key=key)["Body"].read()
        except client.exceptions.NoSuchKey:
            return None
        except Exception as exc:
            raise _s3_error(exc) from exc
    path = photo_path(storage_key, photo_dir)
    if path.is_symlink() or not path.is_file():
        return None
    return path.read_bytes()


def write_photo_atomic(raw: bytes, storage_key: str, photo_dir: Path) -> Path:
    """Durably write bytes then atomically publish the immutable file."""
    destination = photo_path(storage_key, photo_dir)
    if s3_enabled():
        bucket, key = s3_location(storage_key, photo_dir)
        try:
            _s3_client().put_object(
                Bucket=bucket, Key=key, Body=raw, ServerSideEncryption="AES256"
            )
        except Exception as exc:
            raise _s3_error(exc) from exc
        return destination
    photo_dir.mkdir(parents=True, exist_ok=True)
    file_descriptor, temporary_name = tempfile.mkstemp(prefix=".upload-", dir=photo_dir)
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(file_descriptor, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, destination)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise
    return destination


def remove_photo(storage_key: str, photo_dir: Path) -> None:
    """Best-effort caller primitive; validates key before deletion."""
    if s3_enabled():
        bucket, key = s3_location(storage_key, photo_dir)
        try:
            _s3_client().delete_object(Bucket=bucket, Key=key)
        except Exception as exc:
            raise _s3_error(exc) from exc
        return
    photo_path(storage_key, photo_dir).unlink(missing_ok=True)


__all__ = [
    "PHOTO_ALLOWED",
    "PHOTO_MAX_BYTES",
    "PhotoTooLargeError",
    "decode_photo",
    "new_storage_key",
    "photo_path",
    "read_photo",
    "remove_photo",
    "s3_enabled",
    "s3_location",
    "write_photo_atomic",
]
