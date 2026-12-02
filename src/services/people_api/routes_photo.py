"""people_api photo routes — POST /{person_id}/photo · GET /photo/file/{key}.

specs/210-phone-book lld.md §2 (C7). Byte validation (2 MiB ceiling, JPEG/PNG
magic bytes), opaque storage keys, atomic file replacement, and traversal
guards live in ``src.lib.photo_store`` (directory-explicit, C1). This module
owns the people-specific policy: owner-or-break-glass enforcement against
``people.employee.company_email`` (RBAC tier is NOT consulted — see
``routes_write._is_owner_or_breakglass``), advisory-lock serialization, the
``people_profile.photo`` upsert, and old-file removal AFTER commit
(metadata already points at the new immutable file; stale-file cleanup is
non-critical and retryable).

Error contract (specs/210-phone-book C7 design notes):
  413 — decoded photo exceeds 2 MiB
  422 — bad base64 / magic-byte mismatch / disallowed content_type /
        malformed storage key (traversal probe)
  404 — unknown person_id, or photo metadata/file missing
  403 — non-owner, non-break-glass upload attempt

``PEOPLE_PHOTO_DIR`` is resolved per call so tests can point the storage
root at tmp_path via ``monkeypatch.setenv``. Request/response models are
local to this module — these routes are their single call site (mirrors
academy_api lld §1.12 shape: body {photo_data, content_type}).
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from prometheus_client import Counter
from pydantic import BaseModel

from src.lib.photo_store import (
    PhotoTooLargeError,
    decode_photo,
    new_storage_key,
    photo_path,
    remove_photo,
    write_photo_atomic,
)
from src.services.people_api.deps import get_ctx, pg_conn
from src.services.people_api.routes_write import _is_owner_or_breakglass
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/v1/people", tags=["people_photo"])
logger = logging.getLogger("people-api.photo")

# Per-route-file collector with a unique name (routes_dpmo.py idiom) — never
# re-declare the service-wide people_api_requests_total here (duplicate
# prometheus registration is a startup crash).
REQ_COUNTER = Counter(
    "people_api_photo_requests_total",
    "people_api photo request count by endpoint + status",
    ["endpoint", "status"],
)

_DEFAULT_PHOTO_DIR = "/var/lib/people/photos"


def _photo_dir() -> Path:
    """Profile-photo storage root; env-resolved per call (lld §2 Photo config)."""
    return Path(os.getenv("PEOPLE_PHOTO_DIR", _DEFAULT_PHOTO_DIR))


class PhotoUploadRequest(BaseModel):
    """POST /v1/people/{person_id}/photo body (lld §2 endpoint contract)."""

    photo_data: str  # base64
    content_type: str  # image/jpeg | image/png


class PhotoUploadResponse(BaseModel):
    """Upload result (same shape as TrainingAcademy lld §1.12)."""

    photo_url: str
    uploaded_at: datetime


# pii-mask: not-applicable — mutation returns generated URL and timestamp only
@router.post(
    "/{person_id}/photo",
    summary="Upload a profile photo (owner-or-admin; lld §2)",
    response_model=PhotoUploadResponse,
)
def upload_photo(
    person_id: int,
    payload: PhotoUploadRequest,
    ctx: AccessContext = Depends(get_ctx),
) -> PhotoUploadResponse:
    try:
        raw = decode_photo(payload.photo_data, payload.content_type)
    except PhotoTooLargeError as exc:
        REQ_COUNTER.labels(endpoint="photo_upload", status="413").inc()
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ValueError as exc:
        REQ_COUNTER.labels(endpoint="photo_upload", status="422").inc()
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    storage_key = new_storage_key(payload.content_type)
    photo_dir = _photo_dir()
    new_file_written = False
    previous_storage_key: Optional[str] = None
    uploaded_at = datetime.now(tz=timezone.utc)
    try:
        with pg_conn() as conn:
            try:
                with conn.cursor() as cur:
                    # Serialize concurrent uploads for one person without
                    # requiring row locks on the read-only people spine
                    # (lld §2 Hard rules — verbatim lock expression).
                    cur.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended('people_profile', %s))",
                        (person_id,),
                    )
                    cur.fetchone()
                    # status='active' is a SECURITY filter (PRD 210 non-goal:
                    # "Exited-employee profiles"), consistent with routes_read
                    # _COMPOSITE_SQL and routes_write _OWNER_SQL.
                    cur.execute(
                        "SELECT company_email FROM people.employee " "WHERE person_id = %s AND status = 'active'",
                        (person_id,),
                    )
                    target = cur.fetchone()
                    if target is None:
                        raise HTTPException(status_code=404, detail="person not found")
                    # Same rule as every other people write — owner or a
                    # break-glass identity, never an RBAC tier (routes_write
                    # _is_owner_or_breakglass owns the definition).
                    if not _is_owner_or_breakglass(target[0], ctx):
                        raise HTTPException(
                            status_code=403,
                            detail="only the profile owner may upload this photo",
                        )

                    cur.execute(
                        "SELECT storage_key FROM people_profile.photo WHERE person_id = %s",
                        (person_id,),
                    )
                    previous = cur.fetchone()
                    previous_storage_key = previous[0] if previous else None

                    write_photo_atomic(raw, storage_key, photo_dir)
                    new_file_written = True
                    cur.execute(
                        """
                        INSERT INTO people_profile.photo (
                            person_id, storage_key, content_type, byte_size,
                            uploaded_at, uploaded_by_email
                        )
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (person_id) DO UPDATE SET
                            storage_key = EXCLUDED.storage_key,
                            content_type = EXCLUDED.content_type,
                            byte_size = EXCLUDED.byte_size,
                            uploaded_at = EXCLUDED.uploaded_at,
                            uploaded_by_email = EXCLUDED.uploaded_by_email
                        RETURNING uploaded_at
                        """,
                        (
                            person_id,
                            storage_key,
                            payload.content_type,
                            len(raw),
                            uploaded_at,
                            ctx.email,
                        ),
                    )
                    saved = cur.fetchone()
                    if saved and saved[0] is not None:
                        uploaded_at = saved[0]
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    except HTTPException as exc:
        if new_file_written:
            remove_photo(storage_key, photo_dir)
        REQ_COUNTER.labels(endpoint="photo_upload", status=str(exc.status_code)).inc()
        raise
    except OSError as exc:
        if new_file_written:
            try:
                remove_photo(storage_key, photo_dir)
            except OSError:
                logger.exception("people_profile.photo rollback cleanup failed")
        logger.exception("people_profile.photo disk write failed")
        REQ_COUNTER.labels(endpoint="photo_upload", status="500").inc()
        raise HTTPException(status_code=500, detail="photo store failed") from exc
    except Exception as exc:
        if new_file_written:
            try:
                remove_photo(storage_key, photo_dir)
            except OSError:
                logger.exception("people_profile.photo rollback cleanup failed")
        logger.exception("people_profile.photo metadata update failed")
        REQ_COUNTER.labels(endpoint="photo_upload", status="500").inc()
        raise HTTPException(status_code=500, detail="photo metadata update failed") from exc

    if previous_storage_key and previous_storage_key != storage_key:
        try:
            remove_photo(previous_storage_key, photo_dir)
        except (OSError, ValueError):
            # Metadata already points to the new immutable file. Old-file
            # cleanup is non-critical and can be retried operationally.
            logger.warning("people_profile.photo previous-file cleanup failed")

    REQ_COUNTER.labels(endpoint="photo_upload", status="200").inc()
    return PhotoUploadResponse(
        photo_url=f"/v1/people/photo/file/{storage_key}",
        uploaded_at=uploaded_at,
    )


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.get(
    "/photo/file/{storage_key}",
    summary="Serve an authenticated profile photo (any signed-in caller)",
    response_class=FileResponse,
)
def photo_file(
    storage_key: str,
    ctx: AccessContext = Depends(get_ctx),
) -> FileResponse:
    del ctx  # dependency enforces human/session or internal-service authentication
    photo_dir = _photo_dir()
    try:
        stored_path = photo_path(storage_key, photo_dir)
    except ValueError as exc:
        # Malformed / traversal-shaped key: reject before touching disk or DB.
        REQ_COUNTER.labels(endpoint="photo_file", status="422").inc()
        raise HTTPException(status_code=422, detail="photo storage key invalid") from exc

    with pg_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT content_type FROM people_profile.photo WHERE storage_key = %s",
            (storage_key,),
        )
        row = cur.fetchone()
    if row is None or not stored_path.is_file():
        if row is not None:
            logger.error("people_profile.photo metadata points to missing file")
        REQ_COUNTER.labels(endpoint="photo_file", status="404").inc()
        raise HTTPException(status_code=404, detail="photo not found")

    REQ_COUNTER.labels(endpoint="photo_file", status="200").inc()
    return FileResponse(
        stored_path,
        media_type=row[0],
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
