"""TelephonyProvider_api FastAPI app. Port :8014. Per docs/plans/TelephonyProvider-spec.md.

M11 W1 — TelephonyProvider_stt_summary. Read-only API over:
- TelephonyProvider.call_recording (audio metadata + sha256 hashes)
- TelephonyProvider.transcript     (Whisper/Groq STT output; UNIQUE(file_hash) cache key)
- TelephonyProvider.call_summary   (Claude-generated narrative summary per call)

Single writer: voc_telephony (+ documented voc_orchestrator transitional
exception on call_recording + transcript only; see mig 061).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from src.lib.fastapi_db import _POOLS
from src.services.ozonetel_api.routes import router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("telephony-provider-api")
SERVICE_NAME = "telephony-provider-api"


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
    "M11 W1 — TelephonyProvider STT + LLM call-summary read API. "
    "Owns TelephonyProvider.{call_recording, transcript, call_summary}. "
    "Single-writer voc_telephony (canon §3 invariant #1). "
    "Per docs/plans/TelephonyProvider-spec.md."
)
app.version = "1.0.0"


@app.get("/readyz", tags=["ops"], summary="Readiness probe")
async def readyz() -> dict:
    from src.services.ozonetel_api.deps import pg_conn

    try:
        with pg_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM TelephonyProvider.transcript")
            n_tx = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM TelephonyProvider.call_recording")
            n_rec = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM TelephonyProvider.call_summary")
            n_sum = cur.fetchone()[0]
        return {
            "status": "ready",
            "db": "ok",
            "transcript_count": n_tx,
            "call_recording_count": n_rec,
            "call_summary_count": n_sum,
        }
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"db unreachable: {str(e)[:200]}")


@app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
