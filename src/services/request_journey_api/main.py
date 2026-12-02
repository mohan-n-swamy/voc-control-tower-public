"""request_journey_api FastAPI app entry. Port :8009.

Read-only API over request_journey schema (Phase 1A: journey table only).
Per docs/plans/request_journey-spec.md.

Run:
    uvicorn src.services.request_journey_api.main:app --host 0.0.0.0 --port 8009
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.lib.fastapi_db import _POOLS
from src.services.request_journey_api.routes import router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("request-journey-api")
SERVICE_NAME = "request-journey-api"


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
    "Read-only per-request state snapshot. THE JOIN SPINE: every NPS/penalty/"
    "complaint/order hangs off request_id. Drives DPMO denominator, case page §10, "
    "leaderboard fan-out. Hourly Snowflake sync. Per docs/plans/request_journey-spec.md."
)
app.version = "1.0.0"


@app.get("/readyz", tags=["ops"], summary="Readiness probe (Postgres reachable)")
async def readyz() -> dict:
    from src.services.request_journey_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT EXISTS (SELECT 1 FROM request_journey.journey LIMIT 1)")
            has_rows = bool(cur.fetchone()[0])
        return {"status": "ready", "db": "ok", "has_rows": has_rows}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"db unreachable: {str(e)[:200]}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
