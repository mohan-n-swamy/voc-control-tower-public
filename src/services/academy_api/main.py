"""academy_api FastAPI app entry. Port :8024.

TrainingAcademy v1 SEE — read-only learning & capability analytics over
training.mple_module_event (21,356 rows) + TrainingAcademy.course_config.
13 endpoints; computed-at-read-time ladder (lld §2).
Per specs/068-TrainingAcademy-training-module/lld.md.

Run:
    uvicorn src.services.academy_api.main:app --host 0.0.0.0 --port 8024
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from psycopg.errors import QueryCanceled

from src.lib.fastapi_db import _POOLS
from src.services.academy_api.routes import router as router_core
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("academy-api")
SERVICE_NAME = "academy-api"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator:
    yield
    for pool in _POOLS.values():
        try:
            pool.close()
        except Exception:
            pass


app = create_service_app(SERVICE_NAME, router_core, lifespan=lifespan)
app.description = (
    "TrainingAcademy v1 SEE — read-only learning & capability analytics over "
    "training.mple_module_event (21,356 rows, sub-second) + TrainingAcademy.course_config. "
    "13 endpoints; computed-at-read-time ladder (lld §2). "
    "Per specs/068-TrainingAcademy-training-module/lld.md."
)
app.version = "1.0.0"


@app.exception_handler(QueryCanceled)
async def query_canceled_handler(request: Request, exc: QueryCanceled) -> JSONResponse:
    """Map statement_timeout cancellation to 503 instead of an unhandled 500.

    deps.pg_conn caps every statement (default 25s) below the nginx 30s
    proxy_read_timeout; when the cap fires, psycopg raises QueryCanceled.
    A 503 tells the caller the service is alive but the query was too heavy —
    retry after the next sync or narrow the filters — rather than surfacing
    a proxy 504 that leaves the server-side query running.
    """
    logger.warning("TrainingAcademy query canceled by statement_timeout path=%s", request.url.path)
    return JSONResponse(
        status_code=503,
        content={
            "detail": "Query timed out — retry after the next sync or narrow the filters",
        },
    )


@app.get("/readyz", tags=["ops"], summary="Readiness probe — TrainingAcademy schema check")
async def readyz() -> dict:
    from src.services.academy_api.cache import redis_alive
    from src.services.academy_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM pg_namespace WHERE nspname = 'trainingacademy'")
            if cur.fetchone() is None:
                raise HTTPException(
                    status_code=503,
                    detail="TrainingAcademy schema missing (C10 migration not applied?)",
                )
            cur.execute("SELECT 1 FROM training.mple_module_event LIMIT 1")
            cur.fetchone()
        return {
            "status": "ready",
            "db": "ok",
            "schema_present": True,
            # Informational only — the service stays ready on the in-memory fallback.
            "cache": "redis" if redis_alive() else "degraded (in-memory fallback)",
        }
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        logger.exception("TrainingAcademy healthz db probe failed")
        raise HTTPException(status_code=503, detail=f"db unreachable: {type(e).__name__}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
