"""
voc-orchestrator FastAPI application entry point.

Hot process — single uvicorn worker, 220 MiB RAM budget.
Per LLD §2, §Conventions.

Run:
    uvicorn src.services.voc_orchestrator.main:app --host 0.0.0.0 --port 8002
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI

from src.services.voc_orchestrator import pool as _svc_pool
from src.services.voc_orchestrator.config import settings
from src.services.voc_orchestrator.routes.analytics import router as analytics_router
from src.services.voc_orchestrator.routes.capa import router as capa_router
from src.services.voc_orchestrator.routes.case import router as case_router
from src.services.voc_orchestrator.routes.case_sections import router as case_sections_router
from src.services.voc_orchestrator.routes.meta import (
    db_pool_size,
    # Re-export counters so other modules in this service can import from main.
    pipeline_runs_total,
    state_transitions_total,
    subprocess_dispatches_total,
)
from src.services.voc_orchestrator.routes.meta import (
    router as meta_router,
)
from src.services.voc_orchestrator.routes.pipelines import router as pipelines_router
from src.services.voc_orchestrator.routes.queue import router as queue_router
from src.services.voc_orchestrator.routes.recording import router as recording_router
from src.services.voc_orchestrator.routes.reveal_pii import router as reveal_pii_router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

__all__ = [
    "app",
    "pipeline_runs_total",
    "state_transitions_total",
    "subprocess_dispatches_total",
    "db_pool_size",
]

logger = get_logger("voc-orchestrator")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator:
    """Startup/shutdown: initialize DB pool."""
    try:
        await _svc_pool.init(
            settings.pg_dsn,
            min_size=5,
            max_size=10,
        )
        logger.info("voc-orchestrator DB pool ready")
    except Exception as exc:  # asyncpg not installed or DB unreachable at startup
        logger.warning(
            "voc-orchestrator DB pool init failed (non-fatal in Phase 1 — /readyz will return 503): %s",
            exc,
        )

    yield

    await _svc_pool.close()


from fastapi import APIRouter

# Combine all routers (meta_router provides custom /readyz + /metrics
# — /healthz is factory-owned (GIT_SHA stamp, spec 059 T-1.4).
_combined_router = APIRouter()
_combined_router.routes.extend(meta_router.routes)
_combined_router.routes.extend(pipelines_router.routes)
_combined_router.routes.extend(queue_router.routes)
_combined_router.routes.extend(analytics_router.routes)
_combined_router.routes.extend(capa_router.routes)
_combined_router.routes.extend(case_router.routes)
_combined_router.routes.extend(case_sections_router.routes)
_combined_router.routes.extend(recording_router.routes)
_combined_router.routes.extend(reveal_pii_router.routes)

app = create_service_app("voc-orchestrator", _combined_router, lifespan=lifespan)
app.description = "Pipeline trigger + state machine for the VoC control tower."
app.version = "0.1.0"
