"""auth_gate /admin/quality-signal/* — upload NSO Quality Signal HTML editions.

Writes into the deployed dashboard static tree so uploaded issues are served at
/dashboard/v2/newsletters/<file>.html and indexed by newsletters/manifest.json.
Allowed tiers: voc_agent and rbac_admin. org_viewer cannot upload.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from src.services.auth_gate.deps import get_ctx_from_cookie_or_header
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/admin/quality-signal", tags=["quality-signal-admin"])

# BAKED_DIR ships in the image (git-committed editions). NEWSLETTER_DIR is
# where uploads land AND where /dashboard/v2/newsletters is served from —
# a Docker volume in prod (QUALITY_SIGNAL_DATA_DIR) so uploaded editions
# survive image rebuilds. Unset env (dev/tests) keeps both the same path.
BAKED_DIR = Path(__file__).resolve().parent / "static" / "dashboard" / "v2" / "newsletters"
NEWSLETTER_DIR = Path(os.environ.get("QUALITY_SIGNAL_DATA_DIR", str(BAKED_DIR)))
MANIFEST_PATH = NEWSLETTER_DIR / "manifest.json"
MAX_HTML_BYTES = 12 * 1024 * 1024

# Diskless hosts (ops EKS): QUALITY_SIGNAL_DATA_DIR is a scratch dir, and uploads
# plus the manifest are mirrored to s3://bucket/prefix/. Startup restores the
# mirror before seeding, so uploads outlive pod restarts. Single replica only —
# a second pod would not see uploads made on the first until it restarts.
QUALITY_SIGNAL_S3_URI = os.environ.get("QUALITY_SIGNAL_S3_URI", "").strip()


def _s3_target() -> tuple[str, str] | None:
    if not QUALITY_SIGNAL_S3_URI:
        return None
    if not QUALITY_SIGNAL_S3_URI.startswith("s3://"):
        raise ValueError("QUALITY_SIGNAL_S3_URI must be s3://bucket/prefix")
    bucket, _, prefix = QUALITY_SIGNAL_S3_URI[len("s3://"):].partition("/")
    return bucket, prefix.strip("/")


def _s3_client():
    import boto3

    return boto3.client("s3")


def restore_from_s3(data_dir: Path = NEWSLETTER_DIR, client=None) -> int:
    """Download every mirrored object into data_dir. Raises OSError on failure."""
    target = _s3_target()
    if target is None:
        return 0
    bucket, prefix = target
    client = client or _s3_client()
    root = data_dir.resolve()
    count = 0
    try:
        pages = client.get_paginator("list_objects_v2").paginate(
            Bucket=bucket, Prefix=f"{prefix}/" if prefix else ""
        )
        for page in pages:
            for obj in page.get("Contents", []):
                rel = obj["Key"][len(prefix) + 1 :] if prefix else obj["Key"]
                dest = (data_dir / rel).resolve()
                if not rel or rel.endswith("/") or not dest.is_relative_to(root):
                    continue
                body = client.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read()
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(dest.name + ".s3tmp")
                tmp.write_bytes(body)
                tmp.replace(dest)
                count += 1
    except OSError:
        raise
    except Exception as exc:
        raise OSError(f"quality-signal restore from {QUALITY_SIGNAL_S3_URI} failed: {exc}") from exc
    return count


def _mirror_to_s3(path: Path, content_type: str, client=None) -> None:
    target = _s3_target()
    if target is None:
        return
    bucket, prefix = target
    rel = path.relative_to(NEWSLETTER_DIR).as_posix()
    key = f"{prefix}/{rel}" if prefix else rel
    (client or _s3_client()).put_object(
        Bucket=bucket, Key=key, Body=path.read_bytes(),
        ContentType=content_type, ServerSideEncryption="AES256",
    )


def seed_newsletter_data(baked_dir: Path = BAKED_DIR, data_dir: Path = NEWSLETTER_DIR) -> None:
    """Seed the data volume from image-baked editions. Idempotent; never
    overwrites a data-dir file (uploads win over baked copies). Manifest:
    data-dir version is authoritative; baked issues with unseen ids are
    appended after it (treated as older). Runs once per worker at startup —
    copies go tmp→rename so two uvicorn workers can't tear a file."""
    if data_dir == baked_dir:
        return
    if _s3_target() is not None:
        data_dir.mkdir(parents=True, exist_ok=True)
        restore_from_s3(data_dir)
    if not baked_dir.exists():
        return
    data_dir.mkdir(parents=True, exist_ok=True)
    # editions + their image assets (HTML references assets/<slug>/*.webp)
    for src in [*baked_dir.glob("*.html"), *baked_dir.glob("assets/**/*")]:
        if not src.is_file():
            continue
        target = data_dir / src.relative_to(baked_dir)
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        shutil.copyfile(src, tmp)
        tmp.replace(target)
    baked_manifest = baked_dir / "manifest.json"
    data_manifest = data_dir / "manifest.json"
    if not baked_manifest.exists():
        return
    baked = json.loads(baked_manifest.read_text(encoding="utf-8"))
    if not data_manifest.exists():
        merged = baked
    else:
        merged = json.loads(data_manifest.read_text(encoding="utf-8"))
        seen = {i.get("id") for i in merged.get("issues", [])}
        merged["issues"] = list(merged.get("issues", [])) + [
            i for i in baked.get("issues", []) if i.get("id") not in seen
        ]
    tmp = data_manifest.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(data_manifest)


class QualitySignalIssue(BaseModel):
    id: str
    month: str
    week: str
    title: str
    kicker: str
    href: str


class QualitySignalManifest(BaseModel):
    issues: list[QualitySignalIssue]


def require_quality_signal_admin(
    ctx: AccessContext = Depends(get_ctx_from_cookie_or_header),
) -> AccessContext:
    if ctx.tier not in {"voc_agent", "rbac_admin"}:
        raise HTTPException(status_code=403, detail="VOC admin rights required")
    return ctx


def _safe_issue_id(issue_id: str) -> str:
    value = issue_id.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise HTTPException(status_code=400, detail="issue_id must be YYYY-MM-DD")
    return value


def _read_manifest() -> dict[str, Any]:
    if not MANIFEST_PATH.exists():
        return {"issues": []}
    try:
        data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail="newsletter manifest is invalid JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
        raise HTTPException(status_code=500, detail="newsletter manifest has invalid shape")
    return data


def _write_manifest(data: dict[str, Any]) -> None:
    NEWSLETTER_DIR.mkdir(parents=True, exist_ok=True)
    tmp = MANIFEST_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(MANIFEST_PATH)


# pii-mask: not-applicable — publication metadata only, no customer fields
@router.get("/manifest", response_model=QualitySignalManifest)
def get_manifest(_: AccessContext = Depends(get_ctx_from_cookie_or_header)) -> dict[str, Any]:
    return _read_manifest()


# pii-mask: not-applicable — publication upload returns metadata only, no customer fields
@router.post("/upload", response_model=QualitySignalIssue)
async def upload_issue(
    issue_id: str = Form(...),
    month: str = Form(...),
    week: str = Form(...),
    title: str = Form(...),
    kicker: str = Form("Uploaded edition"),
    file: UploadFile = File(...),
    _: AccessContext = Depends(require_quality_signal_admin),
) -> QualitySignalIssue:
    safe_id = _safe_issue_id(issue_id)
    filename = f"NSO-Quality-Signal-{safe_id}.html"
    if file.content_type and file.content_type not in {"text/html", "application/octet-stream"}:
        raise HTTPException(status_code=400, detail="Upload must be an HTML file")
    payload = await file.read(MAX_HTML_BYTES + 1)
    if len(payload) > MAX_HTML_BYTES:
        raise HTTPException(status_code=413, detail="HTML file too large")
    stripped = payload.lstrip()[:64].lower()
    if not stripped.startswith(b"<!doctype html") and not stripped.startswith(b"<html"):
        raise HTTPException(status_code=400, detail="Upload must start with HTML")

    NEWSLETTER_DIR.mkdir(parents=True, exist_ok=True)
    target = NEWSLETTER_DIR / filename
    target.write_bytes(payload)

    issue = QualitySignalIssue(
        id=safe_id,
        month=month.strip(),
        week=week.strip(),
        title=title.strip(),
        kicker=kicker.strip() or "Uploaded edition",
        href=f"newsletters/{filename}",
    )
    manifest = _read_manifest()
    existing = [i for i in manifest["issues"] if i.get("id") != safe_id]
    manifest["issues"] = [issue.dict(), *existing]
    _write_manifest(manifest)
    try:
        _mirror_to_s3(target, "text/html; charset=utf-8")
        _mirror_to_s3(MANIFEST_PATH, "application/json")
    except Exception as exc:
        raise HTTPException(status_code=500, detail="newsletter storage failed") from exc
    return issue


__all__ = ["router", "require_quality_signal_admin", "seed_newsletter_data", "NEWSLETTER_DIR"]
