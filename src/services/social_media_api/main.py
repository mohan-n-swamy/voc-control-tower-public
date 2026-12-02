"""social_media_api FastAPI app entry. Port :8017.

M14 v1 read-mostly API over `social.post` + `social.fetch_log`.
Single-writer voc_social_ingest; this service reads as voc_orchestrator
+ holds column-level UPDATE on matched_* cols only (mig 070 §5).

v1 LOCK (Mohan 2026-05-14): manual associate input only via
POST /v1/social/posts/{id}/link. No auto-extractor in v1.

Spec: docs/plans/m14-social-media-ingest-stage1.md
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.lib.fastapi_db import _POOLS
from src.services.social_media_api.konnect_client import probe_konnect_token  # noqa: F401 - used by tests
from src.services.social_media_api.routes import router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("social-media-api")
SERVICE_NAME = "social-media-api"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator:
    logger.info(f"{SERVICE_NAME} starting up")
    yield
    logger.info(f"{SERVICE_NAME} shutting down")
    for pool in _POOLS.values():
        try:
            pool.close()
        except Exception:
            pass


app = create_service_app(SERVICE_NAME, router, lifespan=lifespan, include_default_healthz=False)
app.description = (
    "M14 v1 read-mostly API over social.post + social.fetch_log. "
    "Single-writer voc_social_ingest (canon). Reads via "
    "voc_orchestrator. Manual associate input path via "
    "POST /v1/social/posts/{id}/link. Per "
    "docs/plans/m14-social-media-ingest-stage1.md."
)
app.version = "1.0.0"


@app.get("/healthz", tags=["ops"], summary="Liveness + Konnect token probe")
async def healthz() -> dict:
    """Konnect token check (cached 60s) — G1 token-rotation surface."""
    probe = await probe_konnect_token()
    if not probe.ok:
        raise HTTPException(
            status_code=503,
            detail=probe.detail,
        )
    return {
        "status": "ok",
        "service": SERVICE_NAME,
        "konnect": probe.detail,
        "commit": os.getenv("GIT_SHA", "unknown"),
    }


@app.get("/readyz", tags=["ops"], summary="Readiness probe — DB schema check")
async def readyz() -> dict:
    from src.services.social_media_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM pg_namespace WHERE nspname = 'social'")
            schema_present = cur.fetchone() is not None
            if not schema_present:
                raise HTTPException(
                    status_code=503,
                    detail="social schema missing (mig 070 not applied?)",
                )
            cur.execute("SELECT COUNT(*) FROM social.post")
            n = cur.fetchone()[0]
        return {
            "status": "ready",
            "db": "ok",
            "schema_present": True,
            "post_row_count": int(n),
        }
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"db unreachable: {str(e)[:200]}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
