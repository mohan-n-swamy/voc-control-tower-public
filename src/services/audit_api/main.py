"""audit_api FastAPI app entry. Port :8015.

Read-only API over audit.pii_access (M18). Per docs/plans/audit-spec.md §6.

Run:
    uvicorn src.services.audit_api.main:app --host 0.0.0.0 --port 8015
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.lib.fastapi_db import _POOLS
from src.services.audit_api.routes import router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("audit-api")
SERVICE_NAME = "audit-api"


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
    "Read-only audit log over audit.pii_access (M18). "
    "Single-writer voc_audit (canon). Writes happen via the SECURITY "
    "DEFINER helper audit.log_reveal(...) invoked by audit-emitting "
    "modules (customer_360 reveal fns, voc-orchestrator reveal_pii, "
    "specialist-360-api reveal_pii/admin). "
    "Per docs/plans/audit-spec.md."
)


@app.get("/readyz", tags=["ops"], summary="Readiness probe")
async def readyz() -> dict:
    from src.services.audit_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM audit.pii_access")
            n = cur.fetchone()[0]
            cur.execute(
                "SELECT 1 FROM pg_proc "
                "WHERE proname='log_reveal' "
                "AND pronamespace='audit'::regnamespace "
                "AND prosecdef=true"
            )
            helper_present = cur.fetchone() is not None
        return {
            "status": "ready",
            "db": "ok",
            "audit_row_count": n,
            "log_reveal_helper": helper_present,
        }
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"db unreachable: {str(e)[:200]}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
