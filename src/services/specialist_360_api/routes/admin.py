"""
Admin routes for specialist-360-api.

Endpoints:
  POST /v1/admin/mple-token  — inject (or rotate) the Mple AI JWT
  GET  /v1/admin/mple-token  — check token status (no value returned)

Auth gate: require_pii_role() singleton — allowed roles: quality_lead, hr.
Audit: writes an audit.pii_access row on every successful POST (field='mple_token_inject').
Accessor is extracted from the X-Auth-Email header if present, otherwise falls
back to the 'email' claim in the Bearer JWT payload (no-signature decode, same
approach as mple_token_store._decode_jwt_exp), and finally to
'unknown@ops.example.org' as a safe stub while real JWT decode is pending.

Per the Mple JWT injection design (2026-05-12):
  - Token file path: MPLE_TOKEN_FILE env (default /opt/voc-control-tower/secrets/mple-token.json)
  - 400 if token body is empty or unparseable.
  - 200 on success; body is the status dict from mple_token_store.status().
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse

from src.services.specialist_360_api.auth import require_pii_role
from src.services.specialist_360_api.deps import get_db
from src.services.specialist_360_api.mple_token_store import status, write_token

router = APIRouter(tags=["admin"])

_ADMIN_PII_ROLES = {"quality_lead", "hr"}


# --------------------------------------------------------------------------- #
# Accessor extraction (best-effort — no signature verification)                #
# --------------------------------------------------------------------------- #


def _extract_accessor(
    x_auth_email: Optional[str],
    authorization: Optional[str],
) -> str:
    """
    Derive the accessor email for the audit row.

    PII-guard pass-2 fix 2026-05-14: no longer accepts no-signature JWT decode
    as a fallback (spoofable forensic accessor — an attacker can craft any
    JWT with email=ceo@ops.example.org, base64-encode the payload, append ".."
    and have the audit log record the spoofed accessor).

    Priority:
      1. X-Auth-Email header (set by the auth-gate nginx /auth/check proxy,
         which validates the upstream Google session cookie).
      2. NO fallback to Bearer JWT (signature verification belongs in
         auth-gate, not here — we trust the proxy gate).
      3. Final fallback: 'unknown@ops.example.org' (will surface in audit
         rows as a flag that auth-gate isn't fronting this call path).
    """
    if x_auth_email and x_auth_email.strip():
        return x_auth_email.strip()

    # NB: authorization param kept in signature for backwards compat with
    # callers that pass it. We deliberately ignore it post-pass-2 because
    # decoding without verification = spoofable accessor.
    _ = authorization  # silence unused-param warnings
    return "unknown@ops.example.org"


# --------------------------------------------------------------------------- #
# POST /v1/admin/mple-token                                                     #
# --------------------------------------------------------------------------- #


@router.post(
    "/v1/admin/mple-token",
    summary="Inject or rotate Mple AI JWT (quality_lead / hr only)",
    status_code=200,
)
async def inject_mple_token(
    body: dict,
    role: str = Depends(require_pii_role()),
    conn: Any = Depends(get_db),
    x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> JSONResponse:
    """
    Persist a fresh Mple JWT to the token store file.

    Body: {"token": "<jwt>"}

    Auth: require_pii_role() (quality_lead or hr).
    400: token missing, empty, or not a parseable JWT.
    Writes audit.pii_access(field='mple_token_inject') before returning.
    Returns: status dict from mple_token_store.status() (no token value).
    """
    if role not in _ADMIN_PII_ROLES:
        raise HTTPException(
            status_code=403,
            detail=(f"Role '{role}' not permitted for Mple token injection. " f"Required: {sorted(_ADMIN_PII_ROLES)}"),
        )

    token_str = body.get("token", "") if isinstance(body, dict) else ""
    if not token_str or not str(token_str).strip():
        raise HTTPException(
            status_code=400,
            detail="'token' field is required and must not be empty.",
        )

    accessor = _extract_accessor(x_auth_email, authorization)

    try:
        write_token(str(token_str).strip(), saved_by=accessor)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Token parse error: {exc}",
        ) from exc

    # Audit row: field='mple_token_inject' — reuses the audit.pii_access table.
    # specialist_id=0 is a sentinel meaning "system-level token, not per-specialist".
    #
    # Post-mig 062 (M18 audit): write via the single-writer helper
    # audit.log_reveal(...) (SECURITY DEFINER, owner voc_audit) instead of
    # inline INSERT. Per docs/plans/audit-spec.md §5.
    try:
        await conn.execute(
            """
            SELECT audit.log_reveal(
                p_field              => $1,
                p_accessor           => $2,
                p_accessor_role      => $3,
                p_specialist_id          => $4,
                p_request_id_context => $5,
                p_reason             => $6
            )
            """,
            "mple_token_inject",
            accessor,
            role,
            0,  # sentinel: system token, not per-specialist
            None,  # no request_id_context for admin ops
            # PII-guard pass-2 fix: pass p_reason — surfaces this is an admin
            # token-inject, not a PII-reveal. Distinguishes in audit query.
            "admin: mple JWT rotated",
        )
    except Exception:
        # Audit failure must NOT silently swallow — raise so the caller knows
        # the audit row was not written (they can retry).
        raise HTTPException(
            status_code=500,
            detail="Token written but audit row failed. Token is usable; re-POST to re-audit.",
        )

    return JSONResponse(status_code=200, content=status())


# --------------------------------------------------------------------------- #
# GET /v1/admin/mple-token                                                      #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/admin/mple-token",
    summary="Check Mple JWT token status (quality_lead / hr only)",
    status_code=200,
)
async def get_mple_token_status(
    role: str = Depends(require_pii_role()),
) -> JSONResponse:
    """
    Return token metadata: has_token, saved_at, expires_at, hours_remaining, expired.

    The token value is NEVER returned.
    Auth: require_pii_role() (quality_lead or hr).
    """
    if role not in _ADMIN_PII_ROLES:
        raise HTTPException(
            status_code=403,
            detail=(f"Role '{role}' not permitted for Mple token status. " f"Required: {sorted(_ADMIN_PII_ROLES)}"),
        )

    return JSONResponse(status_code=200, content=status())
