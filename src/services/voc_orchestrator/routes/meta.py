"""
voc-orchestrator health / readiness / metrics routes.
These live at root (no /v1 prefix).  Per LLD §Conventions.
"""

from fastapi import APIRouter
from fastapi.responses import JSONResponse, PlainTextResponse
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    generate_latest,
)

from src.services.voc_orchestrator import pool as _svc_pool

router = APIRouter(tags=["ops"])

SERVICE_NAME = "voc-orchestrator"

# --------------------------------------------------------------------------- #
# Prometheus registry + metrics                                                 #
# Using a custom registry (not the global default) so test imports don't       #
# collide when the module is reloaded multiple times.                           #
# --------------------------------------------------------------------------- #

REGISTRY = CollectorRegistry()

# Pipeline run counter: pipeline × result
pipeline_runs_total = Counter(
    "voc_orchestrator_pipeline_runs_total",
    "Total pipeline executions",
    labelnames=["pipeline", "result"],
    registry=REGISTRY,
)
# Pre-declare label combinations so they appear in /metrics from first scrape.
for _pipeline in ("nps_callback", "reconcile"):
    for _result in ("success", "partial", "error"):
        pipeline_runs_total.labels(pipeline=_pipeline, result=_result)

# State transition counter
state_transitions_total = Counter(
    "voc_orchestrator_state_transitions_total",
    "Callback queue state transitions",
    labelnames=["from_state", "to_state"],
    registry=REGISTRY,
)

# Subprocess dispatch counter (worker × result)
subprocess_dispatches_total = Counter(
    "voc_orchestrator_subprocess_dispatches_total",
    "Subprocess worker dispatches",
    labelnames=["worker", "result"],
    registry=REGISTRY,
)
for _worker in ("stt", "llm_extract", "email_dispatch"):
    for _result in ("success", "error"):
        subprocess_dispatches_total.labels(worker=_worker, result=_result)

# DB pool size gauge
db_pool_size = Gauge(
    "voc_orchestrator_db_pool_size",
    "asyncpg pool size (max connections configured)",
    registry=REGISTRY,
)


# /healthz moved to the create_service_app factory default (spec 018 + 059
# T-1.4 GIT_SHA stamp) — readyz/metrics below remain service-specific.


@router.get("/readyz", summary="Readiness probe")
async def readyz():
    """Returns 200 if Postgres pool is alive (connection acquired successfully).
    503 if pool not initialised or DB unreachable.
    """
    p = _svc_pool.get()
    if p is None:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unavailable",
                "service": SERVICE_NAME,
                "db": "pool not initialised",
            },
        )
    try:
        async with _svc_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return {"status": "ok", "service": SERVICE_NAME, "db": "reachable"}
    except Exception as exc:
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable", "service": SERVICE_NAME, "db": str(exc)},
        )


@router.get(
    "/metrics",
    summary="Prometheus metrics",
    response_class=PlainTextResponse,
    responses={200: {"content": {CONTENT_TYPE_LATEST: {}}}},
)
async def metrics() -> str:
    """Return Prometheus exposition format metrics for this service."""
    # Refresh pool size gauge from the live pool (if initialised)
    from src.services.voc_orchestrator import pool as _pool_module

    _pool = _pool_module.get()
    if _pool is not None:
        try:
            db_pool_size.set(_pool.get_size())
        except Exception:
            pass  # pool attribute may differ across asyncpg versions
    return PlainTextResponse(
        generate_latest(REGISTRY),
        media_type=CONTENT_TYPE_LATEST,
    )
