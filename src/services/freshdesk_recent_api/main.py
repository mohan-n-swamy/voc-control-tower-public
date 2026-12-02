"""freshdesk_recent_api FastAPI app entry. Port :8016.

Read-only API over `freshdesk_recent.interaction` + `freshdesk_recent.fetch_log`
(M12 W3). Worker `voc_freshdesk_recent` is the sole writer; this service
only reads. Surfaces the 10-day Freshdesk ticket history that case-page
Section 6 (Prior Freshdesk chats) consumes.

Spec: docs/plans/freshdesk-recent-spec.md

Run:
    uvicorn src.services.freshdesk_recent_api.main:app \
        --host 0.0.0.0 --port 8016
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.lib.fastapi_db import _POOLS
from src.services.freshdesk_recent_api.routes import router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("freshdesk-recent-api")
SERVICE_NAME = "freshdesk-recent-api"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator:
    yield
    for pool in _POOLS.values():
        try:
            pool.close()
        except Exception:
            pass


app = create_service_app(SERVICE_NAME, router, lifespan=lifespan)
app.description = (
    "Read-only API over freshdesk_recent.interaction + fetch_log "
    "(M12 W3). Single-writer voc_freshdesk_recent (canon). Writes "
    "happen via the W3 worker (src/workers/freshdesk_recent_sync.py); "
    "this service only reads. 10-day window fixed per spec §11 #2. "
    "Per docs/plans/freshdesk-recent-spec.md."
)
app.version = "1.0.0"


@app.get("/readyz", tags=["ops"], summary="Readiness probe")
async def readyz() -> dict:
    from src.services.freshdesk_recent_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM pg_namespace WHERE nspname = 'freshdesk_recent'")
            schema_present = cur.fetchone() is not None
            if not schema_present:
                raise HTTPException(
                    status_code=503,
                    detail="freshdesk_recent schema missing (mig 067 not applied?)",
                )
            cur.execute("SELECT COUNT(*) FROM freshdesk_recent.interaction")
            n = cur.fetchone()[0]
        return {
            "status": "ready",
            "db": "ok",
            "schema_present": True,
            "interaction_row_count": n,
        }
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"db unreachable: {str(e)[:200]}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
