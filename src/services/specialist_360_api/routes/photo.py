"""Authenticated reads for imported Scheduler audit portraits; no write route."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, Response

from src.lib.photo_store import PHOTO_ALLOWED, PHOTO_MAX_BYTES, photo_path, read_photo, s3_enabled
from src.services.specialist_360_api import photo_store
from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.deps import get_db

router = APIRouter(prefix="/v2/identity/photo", tags=["identity_v2"])

_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


@router.get(
    "/file/{storage_key}",
    response_class=FileResponse,
    dependencies=[Depends(verify_internal_key)],
)
async def photo_file(storage_key: str, conn: Any = Depends(get_db)) -> Response:
    try:
        stored_path = photo_path(storage_key, photo_store.PHOTO_DIR)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="photo not found") from exc

    row = await conn.fetchrow(
        "SELECT content_type, size_bytes FROM specialist_360.photo WHERE storage_key = $1",
        storage_key,
    )
    if (
        row is None
        or row["content_type"] not in PHOTO_ALLOWED
        or not 0 < row["size_bytes"] <= PHOTO_MAX_BYTES
    ):
        raise HTTPException(status_code=404, detail="photo not found")

    if s3_enabled():
        try:
            raw = read_photo(storage_key, photo_store.PHOTO_DIR)
        except OSError:
            raw = None
        if raw is None or len(raw) != row["size_bytes"]:
            raise HTTPException(status_code=404, detail="photo not found")
        return Response(content=raw, media_type=row["content_type"], headers=_HEADERS)

    if (
        stored_path.is_symlink()
        or not stored_path.is_file()
        or stored_path.stat().st_size != row["size_bytes"]
    ):
        raise HTTPException(status_code=404, detail="photo not found")

    return FileResponse(stored_path, media_type=row["content_type"], headers=_HEADERS)
