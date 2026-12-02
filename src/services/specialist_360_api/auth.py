"""
Auth dependencies for specialist-360-api.

Two mechanisms:
  1. verify_internal_key  — X-Internal-Key header for machine-to-machine calls.
  2. verify_jwt_role      — Bearer JWT + role claim for human UI calls.

Per plan §10: role hierarchy
  voc_agent    → basic 360, NO PII reveal.
  quality_lead → full PII reveal (phone, address, aadhaar) + audit.
  hr           → full reveal + exit-fields visibility.
  training     → full reveal + course visibility.

──────────────────────────────────────────────────────────────────────────────
AUTHENTICATION DESIGN — auth-gate proxy pattern (not local JWT decode)
──────────────────────────────────────────────────────────────────────────────

voc-ct-auth-gate signs session cookies with HMAC-SHA256 (no JWT issuance, no
JWKS endpoint, no shared signing-secret exposed to downstream services).
Its only verification oracle is GET /auth/check, which returns:
  200  →  X-Auth-Email: <email>     (optionally X-Auth-Role: <role>)
  401  →  session missing/expired/tampered

Decision: do NOT decode locally (no secret to share, no JWKS to poll).
Instead, proxy verification requests to auth-gate and trust its headers.

Two supported paths:

  PATH A — nginx-gated (dashboard / browser flows):
    nginx calls /auth/check before forwarding to specialist-360-api.
    On 200, nginx echoes:
      X-Auth-Email: <email>
      X-Auth-Role: <role>   (optional — set if role info is available)
    specialist-360-api reads these headers directly; no outbound call needed.

  PATH B — direct API calls with Bearer token (service-to-service, Postman):
    Caller sends:  Authorization: Bearer <hmac-session-cookie-value>
    specialist-360-api proxies this to auth-gate as the voc_ct_session cookie.
    Auth-gate's /auth/check validates and returns X-Auth-Email on 200.
    Role defaults to 'voc_agent' unless X-Auth-Role present in response.

  PATH C (fallback):
    Neither header nor Bearer → 401.

AUTH_GATE_VERIFY_URL env var points to auth-gate's /auth/check endpoint
(default: http://voc-ct-auth-gate:8005/auth/check).
If unset or empty, PATH B is disabled and only nginx-forwarded headers work.

pyjwt: NOT required. httpx (already in requirements.txt) handles PATH B.
"""

from __future__ import annotations

import logging
import os
from typing import Callable

import httpx
from fastapi import Header, HTTPException, Request

log = logging.getLogger("specialist_360_api.auth")

# ── Config ───────────────────────────────────────────────────────────────────

_AUTH_GATE_VERIFY_URL = os.getenv(
    "AUTH_GATE_VERIFY_URL",
    "http://voc-ct-auth-gate:8005/auth/check",
)

_COOKIE_NAME = "voc_ct_session"

# --------------------------------------------------------------------------- #
# Internal key dependency                                                       #
# --------------------------------------------------------------------------- #


def verify_internal_key(
    x_internal_key: str | None = Header(default=None, alias="X-Internal-Key"),
) -> None:
    """
    Validate X-Internal-Key header against VOC_CT_INTERNAL_API_KEY env var.

    401 if missing or incorrect.  Per plan §10 + LLD §Cross-cutting contract.
    """
    import hmac

    expected = os.getenv("VOC_CT_INTERNAL_API_KEY", "")
    if not expected:
        raise HTTPException(
            status_code=401,
            detail="Internal API key not configured on server.",
        )
    # Constant-time compare (post-pass-2 audit fix).
    provided = (x_internal_key or "").encode("utf-8")
    expected_b = expected.encode("utf-8")
    if len(provided) != len(expected_b) or not hmac.compare_digest(provided, expected_b):
        raise HTTPException(
            status_code=401,
            detail="Missing or invalid X-Internal-Key.",
        )


# --------------------------------------------------------------------------- #
# Role + email extraction                                                       #
# --------------------------------------------------------------------------- #

_ROLE_MAP = {
    "quality_lead": "quality_lead",
    "hr": "hr",
    "training": "training",
    "voc_agent": "voc_agent",
}
_DEFAULT_ROLE = "voc_agent"


async def extract_accessor_email(request: Request) -> str:
    """
    FastAPI dependency that returns the accessor's email for audit logging.

    Uses _extract_role_and_email() under the hood (PATH A nginx headers OR
    PATH B Bearer→/auth/check proxy). Returns the email string only.

    Audit-row writers should depend on this to ensure audit.pii_access.accessor
    is populated with the real authenticated user, not a stub.
    """
    _role, email = _extract_role_and_email(request)
    return email


def _extract_role_and_email(request: Request) -> tuple[str, str]:
    """
    Extract (role, email) from the incoming request using PATH A or PATH B.

    PATH A — nginx forwarded X-Auth-Email header:
        Nginx called /auth/check before routing here.  Trust the forwarded
        X-Auth-Email (and optional X-Auth-Role) headers unconditionally.

    PATH B — Authorization: Bearer <session-cookie-value>:
        Proxy the token to auth-gate's /auth/check as the voc_ct_session
        cookie.  Read X-Auth-Email from the 200 response.
        Falls back to role='voc_agent' unless X-Auth-Role present.

    Returns (role, email).  Raises HTTPException(401) if neither path works.
    """
    # PATH A: nginx-forwarded headers (most common in production).
    x_auth_email = request.headers.get("X-Auth-Email")
    if x_auth_email:
        raw_role = request.headers.get("X-Auth-Role", "")
        role = _ROLE_MAP.get(raw_role.lower(), _DEFAULT_ROLE)
        log.debug("auth_path_a email=%s role=%s", x_auth_email, role)
        return role, x_auth_email.lower()

    # PATH B: Bearer token → proxy to auth-gate.
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[len("Bearer ") :]
        if not token:
            raise HTTPException(status_code=401, detail="Empty Bearer token.")

        verify_url = _AUTH_GATE_VERIFY_URL
        if not verify_url:
            raise HTTPException(
                status_code=401,
                detail="Bearer auth not available: AUTH_GATE_VERIFY_URL not configured.",
            )

        try:
            resp = httpx.get(
                verify_url,
                cookies={_COOKIE_NAME: token},
                timeout=5.0,
            )
        except httpx.RequestError as exc:
            log.warning("auth_gate_proxy_error: %s", exc)
            raise HTTPException(
                status_code=401,
                detail="Auth verification unavailable.",
            ) from None

        if resp.status_code != 200:
            raise HTTPException(status_code=401, detail="Invalid or expired session.")

        email = resp.headers.get("X-Auth-Email", "").lower()
        if not email:
            raise HTTPException(status_code=401, detail="Auth-gate returned no email.")

        raw_role = resp.headers.get("X-Auth-Role", "")
        role = _ROLE_MAP.get(raw_role.lower(), _DEFAULT_ROLE)
        log.debug("auth_path_b email=%s role=%s", email, role)
        return role, email

    raise HTTPException(
        status_code=401,
        detail="Missing or malformed Authorization header.",
    )


# --------------------------------------------------------------------------- #
# JWT role dependency factory                                                   #
# --------------------------------------------------------------------------- #

# F-005 2026-05-19: extended to include the M24 RBAC v1.1 tiers that the
# UI surfaces actually use. Pre-fix only legacy quality_lead/hr/training
# could call /reveal-pii — making the endpoint dead code from any live
# user surface. voc_agent + rbac_admin now route through the same audit-
# logged reveal flow as customer PII on the S2 case page.
_PII_ROLES = {"quality_lead", "hr", "training", "voc_agent", "rbac_admin"}


def verify_jwt_role(allowed_roles: set[str]) -> Callable:
    """
    Return a FastAPI Depends factory that checks the caller's role.

    Supports both nginx-forwarded X-Auth-Email headers (PATH A) and
    direct Bearer session tokens proxied to auth-gate (PATH B).
    See module docstring for the full decision tree.

    Public interface is unchanged from the stub — callers use:
        Depends(verify_jwt_role({...}))
    """

    def _dependency(request: Request) -> str:
        role, _email = _extract_role_and_email(request)
        if role not in allowed_roles:
            raise HTTPException(
                status_code=403,
                detail=f"Role '{role}' not permitted for this endpoint. " f"Required: {sorted(allowed_roles)}",
            )
        return role

    return _dependency


# Module-level singleton so tests can override via app.dependency_overrides
# using the exact same callable object that the route registered.
# Calling require_pii_role() always returns this same object.
_pii_role_dep: Callable = verify_jwt_role(_PII_ROLES)


def require_pii_role() -> Callable:
    """
    Return the stable singleton PII-role dependency callable.

    Returns the same object on every call so FastAPI's dependency_overrides
    dict lookup (identity-based) works in tests.
    """
    return _pii_role_dep
