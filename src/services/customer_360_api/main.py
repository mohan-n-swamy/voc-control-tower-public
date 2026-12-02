"""customer_360_api FastAPI app. Port :8013. Per docs/plans/customer_360-spec.md."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.lib.fastapi_db import _POOLS
from src.services.customer_360_api.routes import router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("customer-360-api")
SERVICE_NAME = "customer-360-api"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator:
    yield
    for pool in _POOLS.values():
        try:
            pool.close()
        except Exception:
            pass


app = create_service_app(
    SERVICE_NAME,
    router,
    lifespan=lifespan,
)
# Override description and version via direct attribute assignment
app.description = (
    "Customer + per-order-patient composite (M10). "
    "Single-writer voc_customer_360. Safe views expose name + age_bucket "
    "+ mobile_last4; full PII reachable only via audit-gated reveal "
    "endpoints (audit row written before unmask). "
    "Per docs/plans/customer_360-spec.md."
)
app.version = "1.0.0"


@app.get("/readyz", tags=["ops"], summary="Readiness probe")
async def readyz() -> dict:
    from src.services.customer_360_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT EXISTS (SELECT 1 FROM customer_360.customer_safe LIMIT 1)")
            has_customer_rows = bool(cur.fetchone()[0])
            cur.execute("SELECT EXISTS (SELECT 1 FROM customer_360.order_patient_safe LIMIT 1)")
            has_order_patient_rows = bool(cur.fetchone()[0])
        return {
            "status": "ready",
            "db": "ok",
            "has_customer_rows": has_customer_rows,
            "has_order_patient_rows": has_order_patient_rows,
        }
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"db unreachable: {str(e)[:200]}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
