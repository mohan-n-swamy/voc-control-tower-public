"""coc_catalog_api FastAPI app entry point.

Read-only CoC violation catalog service (M1 Stage 6). Port :8007.
Per docs/plans/coc_catalog-spec.md.

Run:
    uvicorn src.services.coc_catalog_api.main:app --host 0.0.0.0 --port 8007
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.lib.fastapi_db import _POOLS
from src.services.coc_catalog_api.routes import router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("coc-catalog-api")
SERVICE_NAME = "coc-catalog-api"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator:
    """Startup/shutdown: close DB pools."""
    yield
    for pool in _POOLS.values():
        try:
            pool.close()
        except Exception:
            pass


app = create_service_app(SERVICE_NAME, router, lifespan=lifespan)
app.description = (
    "Canonical CoC (Code of Conduct) violation catalog + penalty rules. "
    "Two contexts (at_home_specialist + occ_specialist), versioned via "
    "coc_catalog.version_ledger. Read-only v1; admin/write endpoints "
    "deferred to Phase 2. Per docs/plans/coc_catalog-spec.md."
)


@app.get("/readyz", tags=["ops"], summary="Readiness probe (Postgres reachable)")
async def readyz() -> dict:
    from src.services.coc_catalog_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM coc_catalog.violation_rule")
            n = cur.fetchone()[0]
        return {"status": "ready", "db": "ok", "rule_count": n}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"db unreachable: {str(e)[:200]}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
