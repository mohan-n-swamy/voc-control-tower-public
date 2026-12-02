"""adhoc_api FastAPI app entry. Port :8018.

M15 paste-and-extract API over adhoc.complaint + extractor_log + history.
Two DSNs: voc_orchestrator (read/PATCH-override) + voc_adhoc (INSERT+llm_*).
Async LLM extractor via FastAPI BackgroundTasks (R1).

Spec: docs/plans/m15-adhoc-voc-stage1.md
Mig:  db/migrations/071_adhoc_init.sql
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.lib.fastapi_db import _POOLS
from src.services.adhoc_api.llm_extractor import init_enums, probe_anthropic
from src.services.adhoc_api.routes import router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("adhoc-api")
SERVICE_NAME = "adhoc-api"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator:
    """Startup/shutdown: initialize enums, close DB pools."""
    try:
        init_enums()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"init_enums failed at boot, using fallback: {e}")
    yield
    for pool in _POOLS.values():
        try:
            pool.close()
        except Exception:
            pass


app = create_service_app(SERVICE_NAME, router, lifespan=lifespan, include_default_healthz=False)
app.description = (
    "M15 paste-and-extract manual VOC API. Associate pastes raw "
    "email/WhatsApp/screenshot + request_id; async multimodal Claude "
    "Sonnet 4.6 extractor populates llm_* cols. Associate overrides "
    "via override_* cols (PATCH). Reads complaint_effective view. Per "
    "docs/plans/m15-adhoc-voc-stage1.md."
)


@app.get("/healthz", tags=["ops"], summary="Liveness + DB + Anthropic probe")
async def healthz() -> dict:
    # Anthropic probe (cached 60s). Fail-closed on auth; degrade on transient.
    ok, detail = probe_anthropic()
    if not ok:
        raise HTTPException(status_code=503, detail=detail)
    return {
        "status": "ok",
        "service": SERVICE_NAME,
        "anthropic": detail,
        "commit": os.getenv("GIT_SHA", "unknown"),
    }


@app.get("/readyz", tags=["ops"], summary="Readiness — DB schema check")
async def readyz() -> dict:
    from src.services.adhoc_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM pg_namespace WHERE nspname = 'adhoc'")
            schema_present = cur.fetchone() is not None
            if not schema_present:
                raise HTTPException(
                    status_code=503,
                    detail="adhoc schema missing (mig 071 not applied?)",
                )
            cur.execute("SELECT COUNT(*) FROM adhoc.complaint")
            n = cur.fetchone()[0]
        return {
            "status": "ready",
            "db": "ok",
            "schema_present": True,
            "complaint_row_count": int(n),
        }
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"db unreachable: {str(e)[:200]}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
