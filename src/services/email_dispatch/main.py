"""
email-dispatch FastAPI application entry point.

Hot process — single uvicorn worker, 100 MiB RAM budget.
Per LLD §3, §Conventions.

Run:
    uvicorn src.services.email_dispatch.main:app --host 0.0.0.0 --port 8003
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel

from src.services.email_dispatch import pool as _svc_pool
from src.services.email_dispatch.config import settings
from src.services.email_dispatch.metrics import DB_POOL_SIZE
from src.services.email_dispatch.routes import router
from src.shared.fastapi_base import create_service_app
from src.shared.logging_setup import get_logger

logger = get_logger("email-dispatch")

SERVICE_NAME = "email-dispatch"


# --------------------------------------------------------------------------- #
# Lifespan: startup / shutdown hooks                                            #
# --------------------------------------------------------------------------- #


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator:
    try:
        await _svc_pool.init(
            settings.pg_dsn,
            min_size=2,
            max_size=5,
        )
        logger.info("email-dispatch DB pool ready")
    except Exception as exc:
        logger.warning(
            "email-dispatch DB pool init failed (non-fatal — /readyz will return 503): %s",
            exc,
        )
    # TODO Phase 1: pre-load email_routing.yaml via rules_engine
    yield
    await _svc_pool.close()


# --------------------------------------------------------------------------- #
# Application                                                                   #
# --------------------------------------------------------------------------- #

app = create_service_app(SERVICE_NAME, router, lifespan=lifespan)
app.description = (
    "Single hot process for dispatching VoC emails. "
    "Wraps gws-gmail-send behind idempotency-keyed REST. "
    "Stage-1 kill-switch: only operator@ops.example.org and staff1@ops.example.org."
)
app.version = "0.1.0"


# --------------------------------------------------------------------------- #
# Health / readiness / metrics                                                  #
# --------------------------------------------------------------------------- #


@app.get("/readyz", tags=["ops"], summary="Readiness probe")
async def readyz() -> dict:
    """
    Returns 200 if Postgres pool is alive (connection acquired successfully).
    503 if pool not initialised or DB unreachable.
    """
    from fastapi.responses import JSONResponse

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


# --------------------------------------------------------------------------- #
# Stage-1 dispatch endpoint                                                    #
# --------------------------------------------------------------------------- #


class Stage1DispatchRequest(BaseModel):
    queue_id: int
    dry_run: bool = False


class Stage1DispatchResponse(BaseModel):
    queue_id: int
    to: list[str]
    subject: Optional[str]
    sent: bool
    dry_run: bool = False
    error: Optional[str] = None


@app.post(
    "/v1/dispatch/stage1",
    tags=["dispatch"],
    summary="Stage-1 email dispatch for a single queue_id",
    response_model=Stage1DispatchResponse,
)
async def dispatch_stage1(req: Stage1DispatchRequest) -> Stage1DispatchResponse:
    """
    Dispatch the Stage-1 VoC email for the given queue_id.

    Hardcoded recipients: operator@ops.example.org + staff1@ops.example.org.
    No rule-matching — bypasses routes.py entirely (QualityLead-gated).

    Returns JSON summary: queue_id, to, subject, sent, error.
    """
    import asyncio

    from scripts.send_stage1_email import _dispatch_one

    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(
        None,
        lambda: _dispatch_one(queue_id=req.queue_id, dry_run=req.dry_run),
    )

    return Stage1DispatchResponse(
        queue_id=result["queue_id"],
        to=result.get("to", []),
        subject=result.get("subject"),
        sent=result.get("sent", False),
        dry_run=result.get("dry_run", False),
        error=result.get("error"),
    )


# --------------------------------------------------------------------------- #
# CAPA breach notification endpoint                                             #
# --------------------------------------------------------------------------- #

_ALLOWED_DOMAINS = ("@ops.example.org", "@priority_pass.in")


class CapaBreachDispatchRequest(BaseModel):
    capa_id: int
    queue_id: int
    to: list[str]  # recipient emails (must be in allowed domains)
    subject: str
    body: str
    dry_run: bool = False


class CapaBreachDispatchResponse(BaseModel):
    capa_id: int
    queue_id: int
    to: list[str]
    sent: bool
    dry_run: bool = False
    error: Optional[str] = None


def _validate_recipients(to: list[str]) -> tuple[bool, str]:
    """Return (ok, error). Each recipient must end with an allowed domain."""
    if not to:
        return False, "at least one recipient required"
    if len(to) > 10:
        return False, "max 10 recipients per breach mail"
    for r in to:
        if not any(r.lower().endswith(d) for d in _ALLOWED_DOMAINS):
            return False, f"recipient '{r}' not in allowed domains {_ALLOWED_DOMAINS}"
    return True, ""


@app.post(
    "/v1/dispatch/capa-breach",
    tags=["dispatch"],
    summary="Send a CAPA SLA-breach notification email (called by capa-sla-breach worker)",
    response_model=CapaBreachDispatchResponse,
)
async def dispatch_capa_breach(req: CapaBreachDispatchRequest) -> CapaBreachDispatchResponse:
    """
    Send a CAPA breach notification email to one or more ops.example.org / priority_pass.in
    addresses. Subject + body are composed by the worker (capa_sla_breach.py).

    Gate: caller is expected to have already checked the EXECUTE_EMAIL_DISPATCH=1
    feature flag. This endpoint does NOT re-gate — if it's called, it sends
    (or dry-runs). Allowed-domain validation prevents spamming outside the org.
    """
    ok, err = _validate_recipients(req.to)
    if not ok:
        raise HTTPException(status_code=422, detail=err)
    if not req.subject.startswith("[SLA breach]"):
        raise HTTPException(status_code=422, detail="subject must start with '[SLA breach]'")
    if len(req.body) > 8000:
        raise HTTPException(status_code=422, detail="body > 8000 chars")

    # Stage-1 hard kill-switch (defense-in-depth; the worker side has its own
    # test-mode override). Rejects any recipient outside STAGE_1_ALLOWLIST
    # while settings.stage == 1. Flip stage in email-dispatch config to lift.
    from src.services.email_dispatch.config import settings as _cfg
    from src.services.email_dispatch.guard import (
        STAGE_1_ALLOWLIST,
        StageRecipientBlocked,
        enforce_stage_allowlist,
    )

    try:
        enforce_stage_allowlist(_cfg.stage, set(req.to))
    except StageRecipientBlocked as exc:
        raise HTTPException(
            status_code=403,
            detail={
                "detail": "stage1_recipient_blocked",
                "blocked": sorted(exc.blocked),
                "allowlist": sorted(STAGE_1_ALLOWLIST),
            },
        )

    import asyncio

    from scripts.send_stage1_email import _send_via_gws_to

    loop = asyncio.get_event_loop()
    sent, error = await loop.run_in_executor(
        None,
        lambda: _send_via_gws_to(req.to, req.subject, req.body, dry_run=req.dry_run),
    )

    return CapaBreachDispatchResponse(
        capa_id=req.capa_id,
        queue_id=req.queue_id,
        to=req.to,
        sent=sent,
        dry_run=req.dry_run,
        error=error or None,
    )


@app.get(
    "/metrics",
    tags=["ops"],
    summary="Prometheus metrics",
    response_class=PlainTextResponse,
)
async def metrics() -> PlainTextResponse:
    """
    Prometheus exposition format — real counters and gauges.

    Counters:
      voc_email_dispatch_emails_sent_total{stage}
      voc_email_dispatch_recipients_resolved_total
      voc_email_dispatch_dry_run_blocked_total
      voc_email_dispatch_routing_failures_total

    Gauges:
      voc_email_dispatch_db_pool_size

    Phase 0: counters start at 0; incremented as routes go live in Phase 1.
    """
    # Pool size: Phase 0 has no pool — gauge stays 0.
    # Phase 1: read from shared pool singleton.
    DB_POOL_SIZE.set(0)

    return PlainTextResponse(
        content=generate_latest().decode("utf-8"),
        media_type=CONTENT_TYPE_LATEST,
    )
