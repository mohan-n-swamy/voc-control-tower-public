"""
case-summary-api FastAPI app entry point.

Hot process — single uvicorn worker on :8004.
Per docs/plans/case-summary-synthesis.md (Decision A1: separate service).

Run:
    uvicorn src.services.case_summary_api.main:app --host 0.0.0.0 --port 8004
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.lib.fastapi_db import _POOLS
from src.services.case_summary_api.routes import router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("case-summary-api")
SERVICE_NAME = "case-summary-api"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator:
    yield
    for pool in _POOLS.values():
        try:
            pool.close()
        except Exception:
            pass


app = create_service_app(SERVICE_NAME, router, lifespan=lifespan)
# Override description and version
app.description = (
    "Synthesizes VoC case summaries via Sonnet 4.6 + extended thinking + "
    "prompt caching. Drives Screen 02/05 top card, CAPA storyline, FieldSpecialist "
    "email body. Per docs/plans/case-summary-synthesis.md."
)
app.version = "0.1.0"


# ---------------------------------------------------------------------------
# Ops endpoints
# ---------------------------------------------------------------------------


@app.get("/readyz", tags=["ops"], summary="Readiness probe")
async def readyz() -> dict:
    """Returns 200 if Postgres is reachable. 503 otherwise."""
    from src.services.case_summary_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
        return {"status": "ready", "db": "ok"}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"db unreachable: {str(e)[:200]}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
