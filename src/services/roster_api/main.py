"""roster_api FastAPI app. Port :8011. Per docs/plans/roster-spec.md."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.lib.fastapi_db import _POOLS
from src.services.roster_api.routes import router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("roster-api")
SERVICE_NAME = "roster-api"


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
    "Read-only daily roster snapshot. Single-writer is voc_roster (M7). "
    "Source: GOLD.LOGISTICS.DAILY_SPECIALIST_DATA. ~400 routed FieldSpecialist/day."
)
app.version = "1.0.0"


@app.get("/readyz", tags=["ops"], summary="Readiness probe")
async def readyz() -> dict:
    from src.services.roster_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM roster.daily")
            n = cur.fetchone()[0]
        return {"status": "ready", "db": "ok", "roster_row_count": n}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"db unreachable: {str(e)[:200]}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
