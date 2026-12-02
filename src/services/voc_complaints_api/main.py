"""voc_complaints_api FastAPI app entry. Port :8019.

M16 Phase 1a — read-only API over `voc_complaints.case` +
`voc_complaints.case_action`. Connects as `voc_orchestrator`
(spec §3.2: SELECT all voc_complaints.* + Phase 1b PATCH allowlist).

Phase 1a scope: 4 read routes + ops trio (/healthz, /readyz, /metrics).
Phase 1b adds /full + kanban + assign/PATCH + transitions.
Phase 1c adds reflector ingest + sheet flush + CAPA webhook.

Spec: docs/plans/m16-voc-complaints-stage1.md §7.

Run:
    uvicorn src.services.voc_complaints_api.main:app \\
        --host 0.0.0.0 --port 8019
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.lib.fastapi_db import _POOLS
from src.services.voc_complaints_api.routes import router
from src.services.voc_complaints_api.routes_auth import router as router_auth
from src.services.voc_complaints_api.routes_call_attempts import router as router_call_attempts
from src.services.voc_complaints_api.routes_capa_bridge import router as router_capa_bridge
from src.services.voc_complaints_api.routes_complaint_source import router as router_complaint_source
from src.services.voc_complaints_api.routes_customer_history import router as router_customer_history
from src.services.voc_complaints_api.routes_dossier_synthesis import router as router_dossier_synthesis
from src.services.voc_complaints_api.routes_dpmo import router as router_s9_dpmo
from src.services.voc_complaints_api.routes_draw import router as router_draw
from src.services.voc_complaints_api.routes_specialist_violations import router as router_specialist_violations
from src.services.voc_complaints_api.routes_fetch_calls import router as router_fetch_calls
from src.services.voc_complaints_api.routes_full import router as router_full
from src.services.voc_complaints_api.routes_golden_flow import router as router_golden_flow
from src.services.voc_complaints_api.routes_intel import router as router_intel
from src.services.voc_complaints_api.routes_lookup import router as router_lookup
from src.services.voc_complaints_api.routes_mbr import router as router_s9_mbr
from src.services.voc_complaints_api.routes_metrics import router as router_metrics
from src.services.voc_complaints_api.routes_mutations import router as router_mutations
from src.services.voc_complaints_api.routes_queue import router as router_queue
from src.services.voc_complaints_api.routes_rca import router as router_rca
from src.services.voc_complaints_api.routes_root_cause_trends import router as router_root_cause_trends

# RBAC v1.1 (2026-05-19) — Search-landing card grid.
from src.services.voc_complaints_api.routes_recent import router as router_recent
from src.services.voc_complaints_api.routes_routing import router as router_routing
from src.services.voc_complaints_api.routes_search import router as router_search
from src.services.voc_complaints_api.routes_tat import router as router_s9_tat
from src.services.voc_complaints_api.routes_tests import router as router_tests

# S9 fresh-SQL endpoints (Task #13 — 12 routes across 4 files):
from src.services.voc_complaints_api.routes_wbr import router as router_s9_wbr
from src.services.voc_complaints_api.routes_wbr_grid import router as router_s9_wbr_grid
from src.services.voc_complaints_api.routes_webhooks import router as router_webhooks
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("voc-complaints-api")
SERVICE_NAME = "voc-complaints-api"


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
    "M16 Phase 1a read-only API over voc_complaints.case + case_action. "
    "Single-writer voc_aggregator (canon). Reads via voc_orchestrator "
    "(spec §3.2). 5 endpoints in this phase — bare case · by-source · "
    "by-request · list filter · ops trio. /full + kanban + mutations "
    "land in Phase 1b. Per docs/plans/m16-voc-complaints-stage1.md."
)
app.version = "1.0.0"

app.include_router(router_queue)
app.include_router(router_lookup)
app.include_router(router_full)
app.include_router(router_capa_bridge)
app.include_router(router_mutations)
app.include_router(router_webhooks)
app.include_router(router_auth)
app.include_router(router_search)
app.include_router(router_intel)
app.include_router(router_metrics)
app.include_router(router_routing)
# S9 fresh-SQL endpoints (Task #13 + wbr-grid):
app.include_router(router_s9_wbr)
app.include_router(router_s9_mbr)
app.include_router(router_s9_dpmo)
app.include_router(router_root_cause_trends)
app.include_router(router_s9_tat)
app.include_router(router_s9_wbr_grid)
app.include_router(router_tests)
app.include_router(router_call_attempts)
app.include_router(router_rca)
app.include_router(router_draw)
app.include_router(router_recent)
app.include_router(router_golden_flow)
app.include_router(router_specialist_violations)
app.include_router(router_customer_history)
app.include_router(router_dossier_synthesis)
app.include_router(router_fetch_calls)
# Spec 217 V2-COMPLAINT (W14) — panel read + CSV twin; reads only.
app.include_router(router_complaint_source)


@app.get("/readyz", tags=["ops"], summary="Readiness probe — DB schema check")
async def readyz() -> dict:
    from src.services.voc_complaints_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM pg_namespace WHERE nspname = 'voc_complaints'")
            schema_present = cur.fetchone() is not None
            if not schema_present:
                raise HTTPException(
                    status_code=503,
                    detail="voc_complaints schema missing (mig 076 not applied?)",
                )
            # Connection + table existence — does NOT count rows (spec: just
            # checks the SELECT works against case).
            cur.execute("SELECT 1 FROM voc_complaints.case LIMIT 1")
            cur.fetchone()
        return {
            "status": "ready",
            "db": "ok",
            "schema_present": True,
        }
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"db unreachable: {str(e)[:200]}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
