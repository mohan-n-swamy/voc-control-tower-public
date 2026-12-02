"""
Standardized FastAPI app factory for voc-control-tower services.

Centralizes the boilerplate every service repeated: RequestIdMiddleware,
startup/shutdown logging around an optional service lifespan, and the
standard /healthz liveness endpoint (now carrying the image's GIT_SHA so
deploys can prove served == built, spec 059 T-1.4).

Deliberately NOT in the factory (kept per-service because they genuinely vary):
/readyz (DB/dependency probes differ), /metrics (registries differ), CORS
(no service had it on main — services sit behind the auth-gate/nginx layer;
a future need must pass explicit origins, never wildcard with credentials),
and exception handlers (no service defined any; adding them would change
error responses, which a boilerplate factory must not do).

Usage:
    from src.shared.fastapi_base import create_service_app
    from src.services.<service_name>.routes import router

    app = create_service_app("<service-name>", router, lifespan=lifespan)

Services with a non-standard liveness probe (e.g. adhoc_api's Anthropic
probe) pass include_default_healthz=False and register their own /healthz
after the factory call.
"""

from __future__ import annotations

import os
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, AsyncGenerator, Callable, Optional

from fastapi import FastAPI

from src.shared.logging_setup import get_logger
from src.shared.middleware import RequestIdMiddleware


def create_service_app(
    service_name: str,
    routes: Any,  # FastAPI Router
    lifespan: Optional[Callable[[FastAPI], AbstractAsyncContextManager[None]]] = None,
    include_default_healthz: bool = True,
) -> FastAPI:
    """Create a standardized FastAPI application for voc-control-tower services.

    Handles:
    - RequestIdMiddleware for request tracing
    - Startup/shutdown log lines around the service's own lifespan
    - Standard /healthz liveness endpoint with GIT_SHA commit stamp
      (skip with include_default_healthz=False and register a custom one)

    Args:
        service_name: Name of the service (e.g., "voc-orchestrator").
        routes: FastAPI Router object to include.
        lifespan: Optional @asynccontextmanager for startup/shutdown hooks.
                  Signature: async def lifespan(app: FastAPI) -> AsyncGenerator
        include_default_healthz: Register the standard /healthz. Set False for
                  services with a custom liveness probe.

    Returns:
        Configured FastAPI application (module-level `app` in each main.py).
    """

    logger = get_logger(service_name)

    @asynccontextmanager
    async def _combined_lifespan(app: FastAPI) -> AsyncGenerator:
        """Wrap the service's @asynccontextmanager lifespan with log lines."""
        logger.info(f"{service_name} starting up")
        try:
            if lifespan:
                async with lifespan(app):
                    yield
            else:
                yield
        finally:
            logger.info(f"{service_name} shutting down")

    app = FastAPI(
        title=service_name,
        version="1.0.0",
        lifespan=_combined_lifespan,
    )

    # Request-ID propagation (outermost so it wraps everything)
    app.add_middleware(RequestIdMiddleware)

    if include_default_healthz:

        @app.get("/healthz", tags=["ops"], summary="Liveness probe")
        async def healthz() -> dict:
            # commit = image build stamp (Dockerfile ARG/ENV GIT_SHA) —
            # lets deploy tooling read the served commit from inside the
            # container (spec 059 T-1.4 / claim-vgate gold proof).
            # build_id = full build metadata (spec 075 C7) — format:
            # <commit:8>-<branch>-<timestamp> — injected at docker-compose
            # expansion time by ops/ship-backend.sh, never runtime subprocess.
            return {
                "status": "ok",
                "service": service_name,
                "commit": os.getenv("GIT_SHA", "unknown"),
                "build_id": os.getenv("BUILD_ID", "unknown"),
            }

    app.include_router(routes)

    return app
