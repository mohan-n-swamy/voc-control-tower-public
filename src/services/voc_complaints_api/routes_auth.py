"""voc_complaints_api auth route — M24 RBAC.

Single endpoint:

  GET /v1/auth/me — returns the calling user's resolved AccessContext.

Useful for the workbench UI to render tier-conditional affordances
(hide mutation buttons for org_viewer, etc.) and for QA / debugging.

No `require_tier` — org_viewer is the floor; any authenticated user
can read their own tier. X-Internal-Key is still required (service-to-
service auth) so the endpoint is not directly reachable from a browser
without the workbench API proxy.

Spec: docs/plans/m24-rbac-stage1.md §API surface.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from src.services.voc_complaints_api.deps import get_strict_ctx, require_internal_key
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/v1/auth", tags=["voc_complaints_auth"])


class AuthMeResponse(BaseModel):
    email: str
    tier: str
    granted_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    scope: dict = {}


# pii-mask: not-applicable — internal ORG user grant metadata only, no customer data
@router.get(
    "/me",
    summary="Resolve the calling user's tier + scope (M24 RBAC)",
    response_model=AuthMeResponse,
    dependencies=[Depends(require_internal_key)],
)
async def auth_me(ctx: AccessContext = Depends(get_strict_ctx)) -> AuthMeResponse:
    return AuthMeResponse(
        email=ctx.email,
        tier=ctx.tier,
        granted_at=ctx.granted_at,
        expires_at=ctx.expires_at,
        scope=ctx.scope or {},
    )


__all__ = ["router"]
