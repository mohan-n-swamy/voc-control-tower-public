"""
specialist-360-api FastAPI application entry point.

Read-only FieldSpecialist 360-profile service.  Port :8006 (configurable via
SPECIALIST_360_PORT env var; plan originally said :8004 but that port is
taken by case-summary-api in docker-compose.yml).

RAM budget: 200 MiB (stateless read path; no Anthropic SDK loaded).

Run:
    uvicorn src.services.specialist_360_api.main:app --host 0.0.0.0 --port 8006

Per docs/plans/specialist-360-service.md §3 (architecture) + §5 (API surface)
+ §10 (auth) + §14 build phase E5.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

import uvicorn
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.services.specialist_360_api import pool as _svc_pool
from src.services.specialist_360_api.config import settings
from src.services.specialist_360_api.metrics import DB_POOL_SIZE
from src.services.specialist_360_api.routes.admin import router as admin_router
from src.services.specialist_360_api.routes.case_page_consumers import router as case_page_router
from src.services.specialist_360_api.routes.definitions import router as definitions_router
from src.services.specialist_360_api.routes.draw import router as draw_router
from src.services.specialist_360_api.routes.specialist import router as specialist_router
from src.services.specialist_360_api.routes.specialist_record import router as specialist_record_router
from src.services.specialist_360_api.routes.exit_evidence import router as exit_evidence_router
from src.services.specialist_360_api.routes.export import router as export_router
from src.services.specialist_360_api.routes.fleet import router as fleet_router
from src.services.specialist_360_api.routes.leaderboard import router as leaderboard_router
from src.services.specialist_360_api.routes.lookups import router as lookups_router
from src.services.specialist_360_api.routes.reveal_pii import router as pii_router
from src.services.specialist_360_api.routes.rows import router as rows_router
from src.services.specialist_360_api.routes.scorecard import router as scorecard_router
from src.services.specialist_360_api.routes.search import router as search_router
from src.services.specialist_360_api.routes.training_log import router as training_log_router
from src.services.specialist_360_api.routes.visit import router as visit_router
from src.services.specialist_360_api.routes.waves import router as waves_router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

__all__ = ["app"]

logger = get_logger("specialist-360-api")

SERVICE_NAME = "specialist-360-api"


# --------------------------------------------------------------------------- #
# Lifespan                                                                      #
# --------------------------------------------------------------------------- #


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator:
    try:
        await _svc_pool.init(
            settings.pg_dsn,
            min_size=8,
            max_size=32,
        )
        # M26 iter-2: max_size=32 lets 4 concurrent /full-detail callers run
        # without panel-degrade. Earlier max_size=8 had ZERO headroom for the
        # 8-panel fan-out. See ops audit m26-stress-test-iter1 §F1.
        logger.info(
            "specialist-360-api DB pool ready (min=%s, max=%s)",
            _svc_pool.get().get_min_size() if _svc_pool.get() else "?",
            _svc_pool.get().get_max_size() if _svc_pool.get() else "?",
        )
    except Exception as exc:
        logger.warning(
            "specialist-360-api DB pool init failed (non-fatal — /readyz will return 503): %s",
            exc,
        )

    yield

    await _svc_pool.close()


# --------------------------------------------------------------------------- #
# Application                                                                   #
# --------------------------------------------------------------------------- #

# Create base app with create_service_app factory
app = create_service_app(SERVICE_NAME, admin_router, lifespan=lifespan)
# Override description and version
app.description = (
    "Read-only FieldSpecialist 360-profile service. "
    "Search-driven landing (/specialist) + per-FieldSpecialist detail (/specialist/{id}). "
    "Backed by mat views + specialist.master / specialist.scorecard / penalty.event / "
    "training.event / specialist.feedback_pick. "
    "Per docs/plans/specialist-360-service.md."
)
app.version = "0.1.0"

# Include additional routers
# (note: admin_router already included by create_service_app via the routes param)
app.include_router(search_router)  # GET /v1/specialist/_search
app.include_router(leaderboard_router)  # GET /v1/specialist/_leaderboard (V2 E1)
app.include_router(export_router)  # GET /v1/specialist/_export.csv (Mohan 2026-05-20)
app.include_router(lookups_router)  # GET /v1/lookups/cities, /v1/lookups/hubs
app.include_router(fleet_router)  # GET /v1/fleet/* (spec 217 V2-FLEET, W9)
app.include_router(specialist_router)  # GET /v1/specialist/{id} and sub-resources
app.include_router(specialist_record_router)  # spec 217 V2-specialist: /v1/specialist/{id}/record … + supersede/Acquire writes
app.include_router(pii_router)  # POST /v1/specialist/{id}/reveal-pii
# V2-EXIT (spec 217, W11). Registered but 423 on every route until
# EXIT_EVIDENCE_HR_SIGNED_OFF=1 (R49 LOCKED, decisions-G9-R6-R49-LOCKED.md).
app.include_router(exit_evidence_router)  # /v1/specialist/{id}/exit-evidence/*
app.include_router(draw_router)  # GET /v1/draw/{request_id}
app.include_router(rows_router)  # GET /v1/rows · /v1/rows/export.csv · POST /v1/rows/export-log (217 V2-RAW)
app.include_router(
    definitions_router
)  # V2-DEFS: GET /v1/definitions · /reconciliation · /export.csv · /{id}; POST issues (spec 217)
app.include_router(case_page_router)  # GET /v1/specialist/{id}/peer-percentile|prior-capas|hub-context
app.include_router(visit_router)  # GET/POST /v1/visit/*
app.include_router(scorecard_router)  # GET /v1/scorecard/*
app.include_router(waves_router)  # /v1/waves — spec 217 V2-WAVES (C2a–C11)

# V2-GOV (spec 217, C15) — governance reads + append-only review / rebuild writes.
# Scope grant/revoke live in auth_gate (/admin/rbac/grant-scope), the sole rbac.* writer.
from src.services.specialist_360_api.routes.governance import router as governance_router

app.include_router(governance_router)  # /v1/governance/* — rank >= 20
app.include_router(training_log_router)  # V2-LOG: GET/POST /v1/log/*

# M4 (Phase 1 identity layer) — reads from specialist_360.identity schema
from src.services.specialist_360_api.routes.identity_v2 import router as identity_v2_router
from src.services.specialist_360_api.routes.photo import router as photo_router

app.include_router(photo_router)  # GET /v2/identity/photo/file/{storage_key}
app.include_router(identity_v2_router)  # GET /v2/identity/* — specialist_360.identity backed

# M9 composition layer — composite reads across M1-M8 atomics
from src.services.specialist_360_api.routes.composition_v2 import router as composition_v2_router

app.include_router(composition_v2_router)  # GET /v2/specialist/{id}/{profile,stats,role_type,leaderboard}

# M26 search_specialist — full-detail composer fanning out across 7 owning modules
from src.services.specialist_360_api.routes.full_detail import router as full_detail_router

app.include_router(full_detail_router)  # GET /v2/specialist/{specialist_id}/full-detail

# VPP Concentration analysis — distribution + cohorts + geography (live mat-view).
from src.services.specialist_360_api.routes.concentration import router as concentration_router

app.include_router(concentration_router)  # GET /v2/vpp/concentration

# FieldSpecialist 360 v2 Hotspots — reads specialist_wbr.order_fact only.
from src.services.specialist_360_api.routes.heatmap import router as heatmap_router

app.include_router(heatmap_router)  # GET /v1/heatmap/*

# V2-EFFECT (spec 217) — is training working: three-population verdict, induction grid,
# DV automation tab, HMO ranked duties, CSV twin. Read + export only.
from src.services.specialist_360_api.routes.effect import router as effect_router

app.include_router(effect_router)  # GET /v1/effect/*
# Spec 217 V2-REPORT — weekly and monthly report over specialist_wbr.order_fact (R7 one table).
from src.services.specialist_360_api.routes.report import router as report_router

app.include_router(report_router)  # GET /v1/report/series|values|summary|export.csv|dv-reschedules

# Spec 221 — external FieldSpecialist profile API. Per-client bearer keys, no PII; the only
# router nginx exposes at /ext/v1/ (no SSO, no X-Internal-Key).
from src.services.specialist_360_api.routes.ext import router as ext_router

app.include_router(ext_router)  # POST /ext/v1/specialist/lookup


# --------------------------------------------------------------------------- #
# Health / readiness / metrics                                                  #
# --------------------------------------------------------------------------- #


@app.get("/readyz", tags=["ops"], summary="Readiness probe")
async def readyz() -> dict:
    """
    Returns 200 if Postgres pool is alive.
    503 if pool not initialised or DB unreachable.
    Redis status is informational: 'redis' (healthy) or 'degraded (in-memory fallback)'.
    """
    from fastapi.responses import JSONResponse

    from src.services.specialist_360_api.cache import redis_alive

    p = _svc_pool.get()
    if p is None:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unavailable",
                "service": SERVICE_NAME,
                "db": "pool not initialised",
                "cache": "unknown",
            },
        )
    try:
        async with _svc_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        cache_ok = await redis_alive()
        return {
            "status": "ok",
            "service": SERVICE_NAME,
            "db": "reachable",
            "cache": "redis" if cache_ok else "degraded (in-memory fallback)",
        }
    except Exception as exc:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unavailable",
                "service": SERVICE_NAME,
                "db": str(exc),
                "cache": "unknown",
            },
        )


@app.get(
    "/metrics",
    tags=["ops"],
    summary="Prometheus metrics",
    response_class=PlainTextResponse,
)
async def metrics() -> PlainTextResponse:
    """
    Prometheus exposition format.

    Counters:
      specialist_360_requests_total{route,status}
      specialist_360_pii_reveals_total{field}

    Histograms:
      specialist_360_request_seconds{route}

    Gauges:
      specialist_360_db_pool_size
    """
    p = _svc_pool.get()
    if p is not None:
        try:
            DB_POOL_SIZE.set(p.get_size())
        except Exception:
            pass
    else:
        DB_POOL_SIZE.set(0)

    return PlainTextResponse(
        content=generate_latest().decode("utf-8"),
        media_type=CONTENT_TYPE_LATEST,
    )


# --------------------------------------------------------------------------- #
# Local dev entry point                                                         #
# --------------------------------------------------------------------------- #

if __name__ == "__main__":
    uvicorn.run(
        "src.services.specialist_360_api.main:app",
        host="0.0.0.0",  # noqa: S104 — container service binds all interfaces by design
        port=settings.specialist_360_port,
        reload=False,
    )
