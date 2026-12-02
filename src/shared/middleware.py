"""
Cross-cutting middleware and dependencies — per LLD §Conventions.

1. X-Request-Id middleware:
   - If request carries the header, stores it in a ContextVar and echoes back.
   - If absent, generates a UUID4 and injects it.

2. require_internal_key dependency:
   - Validates X-Internal-Key against VOC_CT_INTERNAL_API_KEY env var.
   - Raises 401 if missing or wrong (per LLD §Cross-cutting Internal API key contract).
"""

import os
import uuid
from contextvars import ContextVar

from fastapi import Header, HTTPException, Request, Response
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.types import ASGIApp

# --------------------------------------------------------------------------- #
# Context variable — readable by every log line during a request              #
# --------------------------------------------------------------------------- #

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")


# --------------------------------------------------------------------------- #
# Request-Id middleware                                                         #
# --------------------------------------------------------------------------- #


class RequestIdMiddleware(BaseHTTPMiddleware):
    """
    Propagates X-Request-Id:
    - Inbound: read from header or generate a UUID4.
    - Store in request_id_var so structured log calls can access it.
    - Outbound: echo the value in the response header.
    """

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        rid = request.headers.get("X-Request-Id") or str(uuid.uuid4())
        token = request_id_var.set(rid)
        try:
            response: Response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-Id"] = rid
        return response


# --------------------------------------------------------------------------- #
# Internal API key dependency                                                   #
# --------------------------------------------------------------------------- #


def require_internal_key(
    x_internal_key: str | None = Header(default=None, alias="X-Internal-Key"),
) -> None:
    """
    FastAPI dependency. Validates X-Internal-Key against VOC_CT_INTERNAL_API_KEY.
    401 if missing or incorrect — per LLD §Cross-cutting Internal API key contract.
    Inject via:  Depends(require_internal_key)
    """
    import hmac

    expected = os.getenv("VOC_CT_INTERNAL_API_KEY", "")
    if not expected:
        # Config error: key not set at all. Fail closed (401, not 500).
        raise HTTPException(status_code=401, detail="Internal API key not configured on server.")
    # Constant-time compare to close the timing-side-channel surface.
    # Encode both sides to bytes; compare_digest requires equal-length operands
    # to short-circuit safely, so wrap in a length check first.
    provided = (x_internal_key or "").encode("utf-8")
    expected_b = expected.encode("utf-8")
    if len(provided) != len(expected_b) or not hmac.compare_digest(provided, expected_b):
        raise HTTPException(status_code=401, detail="Missing or invalid X-Internal-Key.")
