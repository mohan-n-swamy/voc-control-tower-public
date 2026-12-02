"""people_api FastAPI app entry. Port :8025.

Phone Book — employee directory over the People Hub spine (people.employee
+ people.hierarchy_v, read-only) + people_profile.* self-service tables
(this service is their single writer). Per specs/210-phone-book/lld.md §2.

Run:
    uvicorn src.services.people_api.main:app --host 0.0.0.0 --port 8025
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.lib.fastapi_db import _POOLS
from src.services.people_api import (
    routes_badges,
    routes_org,
    routes_photo,
    routes_read,
    routes_shell,
    routes_write,
)
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("people-api")
SERVICE_NAME = "people-api"

# Aggregate router — each routes_* module owns APIRouter(prefix="/v1/people").
# C4 (read) / C5 (org) / C6 (write) / C7 (photo) replace the stub modules
# wholesale; this assembly line does NOT change when they land.
router = APIRouter()
router.include_router(routes_badges.router)
router.include_router(routes_read.router)
router.include_router(routes_org.router)
router.include_router(routes_write.router)
router.include_router(routes_photo.router)
router.include_router(routes_shell.router)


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
    "Phone Book — NorthstarOps employee directory. Read-only over the "
    "people spine (people.employee + people.hierarchy_v); single writer "
    "for people_profile.* self-service fields. "
    "Per specs/210-phone-book/lld.md."
)
app.version = "1.0.0"


@app.get("/readyz", tags=["ops"], summary="Readiness probe (people spine reachable)")
async def readyz() -> dict:
    from src.services.people_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM people.employee WHERE status = 'active'")
            n = cur.fetchone()[0]
        return {"status": "ready", "db": "ok", "active_employee_count": n}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"db unreachable: {str(e)[:200]}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
