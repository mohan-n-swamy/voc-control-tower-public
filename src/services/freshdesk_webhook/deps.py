"""
FastAPI dependencies for freshdesk-webhook.

1. verify_freshdesk_signature — HMAC-SHA256 validation (Phase 1, 2026-05-09).
   Header: X-Freshdesk-Webhook-Signature (matches same-home-sweeper reference impl).
   Encoding: base64-encoded HMAC-SHA256(body, FRESHDESK_WEBHOOK_SECRET).
   Returns 400 on missing / malformed / mismatched signature.

2. get_db — asyncpg connection from service-scoped pool (yields None → 503 if pool down).

G-1.1 requirement: every handler MUST call verify_freshdesk_signature() before
writing to DB. The lint rule enforces this at pre-commit.

Timestamp window (LLD §1.7) is deferred — Freshdesk does not natively send a
timestamp header; the only reliable replay defence on the network path today
is the HMAC plus body-content uniqueness (event_id idempotency UNIQUE
constraint in webhook.event). Revisit when real Freshdesk payload samples
include a timestamp field.
"""

import base64
import hashlib
import hmac
from typing import Annotated, Any, AsyncGenerator

from fastapi import Header, HTTPException, Request

from src.services.freshdesk_webhook import pool as _svc_pool
from src.services.freshdesk_webhook.config import settings
from src.services.freshdesk_webhook.metrics import SIGNATURE_FAILURES_TOTAL

# Sha256 base64 length is 44 chars (32 bytes → 4*ceil(32/3) with '=' padding).
_SIG_LENGTH_BASE64 = 44
_SIG_VALID_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=")


# --------------------------------------------------------------------------- #
# Signature verifier                                                            #
# --------------------------------------------------------------------------- #


def _compute_expected_signature(body: bytes, secret: str) -> str:
    """Compute base64 HMAC-SHA256 of body using secret. Pure function for testing."""
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode("ascii")


async def verify_freshdesk_signature(
    request: Request,
    x_freshdesk_signature: Annotated[str | None, Header(alias="X-Freshdesk-Webhook-Signature")] = None,
) -> bytes:
    """
    Validates the Freshdesk HMAC-SHA256 webhook signature.

    Phase 1 (2026-05-09):
    - 400 if X-Freshdesk-Webhook-Signature header is absent.
    - 400 if header malformed (not 44-char base64).
    - 400 if HMAC mismatch (constant-time compare).
    - 500 if FRESHDESK_WEBHOOK_SECRET is the placeholder/empty (fail-closed).

    Returns raw body bytes so the route handler can read the payload.

    Reference impl: /opt/same-home-sweeper/src/index.ts:verifySignature
    (live in production receiving Freshdesk webhooks).
    """
    if x_freshdesk_signature is None:
        SIGNATURE_FAILURES_TOTAL.inc()
        raise HTTPException(
            status_code=400,
            detail="Missing X-Freshdesk-Webhook-Signature header.",
        )

    # Basic base64 format check (44 chars, valid base64 alphabet).
    if len(x_freshdesk_signature) != _SIG_LENGTH_BASE64 or not all(
        c in _SIG_VALID_CHARS for c in x_freshdesk_signature
    ):
        SIGNATURE_FAILURES_TOTAL.inc()
        raise HTTPException(
            status_code=400,
            detail="Malformed X-Freshdesk-Webhook-Signature (expected 44-char base64).",
        )

    secret = settings.freshdesk_webhook_secret
    # Fail closed if the secret was never set / left as placeholder.
    if not secret or secret.startswith("placeholder-"):
        SIGNATURE_FAILURES_TOTAL.inc()
        raise HTTPException(
            status_code=500,
            detail=(
                "FRESHDESK_WEBHOOK_SECRET unset or placeholder — refusing to " "validate signatures with a fake key."
            ),
        )

    body = await request.body()
    expected = _compute_expected_signature(body, secret)

    if not hmac.compare_digest(expected, x_freshdesk_signature):
        SIGNATURE_FAILURES_TOTAL.inc()
        raise HTTPException(status_code=400, detail="Signature mismatch.")

    return body


# --------------------------------------------------------------------------- #
# DB session from service-scoped asyncpg pool                                   #
# --------------------------------------------------------------------------- #


async def get_db() -> AsyncGenerator[Any, None]:
    """
    Yields an asyncpg connection from the freshdesk-webhook pool.

    503 if pool is not initialised (startup failed or asyncpg not installed).
    Tests inject a mock via app.dependency_overrides[get_db].
    """
    p = _svc_pool.get()
    if p is None:
        raise HTTPException(
            status_code=503,
            detail="DB pool not ready — freshdesk-webhook starting up or DB unreachable.",
        )
    async with p.acquire() as conn:
        yield conn
