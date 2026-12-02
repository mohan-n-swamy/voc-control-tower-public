"""
freshdesk-webhook FastAPI application entry point.

from __future__ import annotations

Hot process — single uvicorn worker, 120 MiB RAM budget.
Per LLD §1, §Conventions.

Run:
    uvicorn src.services.freshdesk_webhook.main:app --host 0.0.0.0 --port 8001
"""

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.services.freshdesk_webhook import pool as _svc_pool
from src.services.freshdesk_webhook.config import settings
from src.services.freshdesk_webhook.metrics import DB_POOL_SIZE  # noqa: F401 - used in /metrics endpoint
from src.services.freshdesk_webhook.routes import router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("freshdesk-webhook")

SERVICE_NAME = "freshdesk-webhook"


# --------------------------------------------------------------------------- #
# Lifespan: startup / shutdown hooks                                            #
# --------------------------------------------------------------------------- #


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator:
    try:
        await _svc_pool.init(
            settings.pg_dsn,
            min_size=3,
            max_size=8,
        )
        logger.info("freshdesk-webhook DB pool ready")
    except Exception as exc:
        logger.warning(
            "freshdesk-webhook DB pool init failed (non-fatal — /readyz will return 503): %s",
            exc,
        )

    yield

    await _svc_pool.close()


# --------------------------------------------------------------------------- #
# Application                                                                   #
# --------------------------------------------------------------------------- #

app = create_service_app(SERVICE_NAME, router, lifespan=lifespan)
app.description = "Receive + persist Freshdesk webhook events for the VoC group."
app.version = "0.1.0"


# --------------------------------------------------------------------------- #
# Health / readiness / metrics                                                  #
# --------------------------------------------------------------------------- #


@app.get("/readyz", tags=["ops"], summary="Readiness probe")
async def readyz() -> dict:
    """
    Returns 200 if Postgres pool is alive (connection acquired successfully).
    503 if pool not initialised or DB unreachable.
    """
    from fastapi.responses import JSONResponse

    p = _svc_pool.get()
    if p is None:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unavailable",
                "service": SERVICE_NAME,
                "db": "pool not initialised",
            },
        )
    try:
        async with _svc_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return {"status": "ok", "service": SERVICE_NAME, "db": "reachable"}
    except Exception as exc:
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable", "service": SERVICE_NAME, "db": str(exc)},
        )


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics", response_class=PlainTextResponse)
async def metrics() -> PlainTextResponse:
    """
    Prometheus exposition format — real counters and gauges.

    Counters:
      voc_freshdesk_webhook_requests_total{result}
      voc_freshdesk_webhook_events_persisted_total
      voc_freshdesk_webhook_enqueued_total{trigger}
      voc_freshdesk_webhook_signature_failures_total

    Gauges:
      voc_freshdesk_webhook_db_pool_size
    """
    # Update pool size gauge at scrape time
    p = _svc_pool.get()
    if p is not None:
        try:
            DB_POOL_SIZE.set(p.get_size())
        except Exception:
            pass  # pool may not expose get_size in all asyncpg versions
    else:
        DB_POOL_SIZE.set(0)

    return PlainTextResponse(
        content=generate_latest().decode("utf-8"),
        media_type=CONTENT_TYPE_LATEST,
    )
