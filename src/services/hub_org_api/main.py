"""hub_org_api FastAPI app entry. Port :8008.

Read-only API over hub_org schema. Per docs/plans/hub_org-spec.md.

Run:
    uvicorn src.services.hub_org_api.main:app --host 0.0.0.0 --port 8008
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.lib.fastapi_db import _POOLS
from src.services.hub_org_api.routes import router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("hub-org-api")
SERVICE_NAME = "hub-org-api"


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
    "Read-only hub identity + city master + live specialist membership. "
    "Tight bounded context: hub_id, hmo_specialist_id, hub_specialists view. "
    "Daily Snowflake sync. Per docs/plans/hub_org-spec.md."
)
app.version = "1.0.0"


@app.get("/readyz", tags=["ops"], summary="Readiness probe (Postgres reachable)")
async def readyz() -> dict:
    from src.services.hub_org_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM hub_org.hub WHERE is_active=TRUE")
            n = cur.fetchone()[0]
        return {"status": "ready", "db": "ok", "active_hub_count": n}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"db unreachable: {str(e)[:200]}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
