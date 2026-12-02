"""
reveal_pii.py — POST /v1/case/{queue_id}/reveal-pii

Records a PII access audit row in audit.pii_access every time an investigator
clicks "Reveal all" on Section 8 of the case page.

Design decisions (2026-05-12):
  - field defaults to "all_pii" when the client sends no body (current frontend
    behaviour: bare POST, no JSON). When body.field is present it is validated
    against _PII_FIELD_ALLOWLIST. Each revealed field gets its own audit row.
  - accessor comes from X-Auth-Email header, which nginx forwards from auth_gate's
    /auth/check response. If absent (direct API call / future service-to-service),
    falls back to "voc-orchestrator-internal".
    NOTE: nginx app.example.org.conf must add:
      auth_request_set $auth_email $upstream_http_x_auth_email;
      proxy_set_header X-Auth-Email $auth_email;
    to the /api/orch/ block for the header to reach this service from browsers.
    Until that nginx patch is deployed, accessor = "voc-orchestrator-internal".
  - accessor_role = "voc_investigator" (all workbench users who can reach the
    case page are VOC investigators — role not stored separately in this service).
  - request_id_context: populated from nps.callback_queue.request_id so the audit
    row is traceable back to the order.
  - Returns 200 with { field, value, audited_at }. value is the actual PII from
    the DB (currently customer_phone; other fields return null until sourced).
  - 400 if field is not in allowlist (allowlist defined in _PII_FIELD_ALLOWLIST).
  - 404 if queue_id not found.
  - 401 via require_internal_key dependency (shared with all /v1/* routes).

No new migration — audit.pii_access was created by migration 029.

Auth: X-Internal-Key (shared with all /v1/* routes).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from src.services.voc_orchestrator.deps import get_db
from src.shared.logging_setup import get_logger
from src.shared.middleware import request_id_var, require_internal_key

router = APIRouter(tags=["case-pii"], dependencies=[Depends(require_internal_key)])
logger = get_logger("voc-orchestrator")

# --------------------------------------------------------------------------- #
# Allowlist — customer PII fields that may be revealed from this endpoint      #
# --------------------------------------------------------------------------- #
# Extend when new PII columns land in nps.callback_queue or joined tables.
# These values are persisted verbatim in audit.pii_access.field — don't rename.
_PII_FIELD_ALLOWLIST: frozenset[str] = frozenset(
    {
        "customer_phone",
        "customer_email",
        "customer_name",
        "customer_address",
    }
)

# Sentinel used when the client sends a bare POST (no body / no field).
# Inserting one row per actual allowlist field would be noisy; a single
# "all_pii" row per reveal click is the right audit granularity here.
_BULK_REVEAL_SENTINEL = "all_pii"

# Role tag for all workbench investigator reveals.
_ACCESSOR_ROLE = "voc_investigator"

# Fallback accessor when X-Auth-Email header is absent.
# Remove this fallback once the nginx auth_request_set patch is deployed.
_ACCESSOR_FALLBACK = "voc-orchestrator-internal"


# --------------------------------------------------------------------------- #
# Request / Response schemas                                                    #
# --------------------------------------------------------------------------- #


class RevealPiiRequest(BaseModel):
    """Optional body for POST /v1/case/{queue_id}/reveal-pii.

    field: which PII field to reveal. Must be in _PII_FIELD_ALLOWLIST.
    If omitted (bare POST), "all_pii" is recorded as the field sentinel,
    meaning all standard PII fields were revealed in a single click.
    """

    field: str | None = None


class RevealPiiResponse(BaseModel):
    """Returned by POST /v1/case/{queue_id}/reveal-pii."""

    queue_id: int
    field: str  # field audited ("all_pii" for bulk reveal)
    value: str | None  # PII value revealed (customer_phone from DB; None if not sourced)
    audited_at: datetime
    accessor: str  # who accessed (for debug / confirmation)


# --------------------------------------------------------------------------- #
# POST /v1/case/{queue_id}/reveal-pii                                           #
# --------------------------------------------------------------------------- #


@router.post(
    "/v1/case/{queue_id}/reveal-pii",
    response_model=RevealPiiResponse,
    summary="Section 8 — reveal PII + write audit.pii_access row",
    description=(
        "Writes an audit.pii_access row per reveal click (specialist_id + field + "
        "accessor + accessor_role + request_id_context). Returns the PII value "
        "for the requested field (currently customer_phone; others → null). "
        "body.field must be in the PII allowlist or absent (bulk-reveal sentinel). "
        "400 on invalid field. 404 on unknown queue_id. "
        "accessor from X-Auth-Email header (nginx auth_request_set required); "
        "falls back to 'voc-orchestrator-internal' if header absent. "
        "Per plan C13 / memory project_case_page_layout_pdf.md §8."
    ),
)
async def post_reveal_pii(
    queue_id: int,
    body: RevealPiiRequest | None = None,
    db: Annotated[Any, Depends(get_db)] = None,
    x_auth_email: str | None = Header(default=None, alias="X-Auth-Email"),
) -> RevealPiiResponse:
    """Section 8 PII reveal — insert audit row, return PII value."""
    rid = request_id_var.get()

    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    # ── M24 RBAC tier gate (RBAC v1.1, 2026-05-19) ────────────────────────────
    # Bare auth_gate + X-Internal-Key admits everyone past the SSO. PII reveal
    # MUST additionally require voc_agent / stakeholder / rbac_admin. Anyone
    # on the org_viewer floor (the new domain-admit cohort for the whole
    # of NorthstarOps) must NOT be able to unmask customer PII even with
    # a valid session cookie.
    #
    # We resolve tier inline via the same rbac.user_role table the M24 lib
    # uses. voc_orchestrator has SELECT grant on rbac.user_role (mig 084).
    # No row → org_viewer floor (deny). Expired or inactive → deny.
    #
    # Internal callers (service-to-service with X-Internal-Key but no
    # X-Auth-Email) are treated as voc_agent and pass — the require_internal_key
    # dependency above already proved service identity.
    if x_auth_email and x_auth_email.strip():
        accessor_email_norm = x_auth_email.strip().lower()
        # Pick highest-ranked VOC tier, ignoring Netra-only rows (reviewer/
        # adjudicator, mig 138) a user may also hold. "ORDER BY granted_at" let
        # a later Netra grant bury an rbac_admin and wrongly 403 the reveal.
        tier_row = await db.fetchrow(
            """
            SELECT tier
              FROM rbac.user_role
             WHERE email = $1
               AND active = TRUE
               AND (expires_at IS NULL OR expires_at > NOW())
               AND tier IN ('voc_agent', 'stakeholder', 'rbac_admin')
             ORDER BY CASE tier
                        WHEN 'rbac_admin' THEN 20
                        WHEN 'stakeholder' THEN 10
                        WHEN 'voc_agent' THEN 10
                        ELSE 0 END DESC,
                      granted_at DESC
             LIMIT 1
            """,
            accessor_email_norm,
        )
        caller_tier = tier_row["tier"] if tier_row else "org_viewer"
        if caller_tier not in ("voc_agent", "stakeholder", "rbac_admin"):
            logger.warning(
                "pii_reveal_denied_tier",
                extra={"rid": rid, "queue_id": queue_id, "accessor": accessor_email_norm, "tier": caller_tier},
            )
            raise HTTPException(
                status_code=403,
                detail=(
                    f"PII reveal requires voc_agent tier or above; " f"caller tier={caller_tier!r} is insufficient."
                ),
            )

    # ── Resolve field ─────────────────────────────────────────────────────────
    requested_field: str | None = body.field if body else None

    if requested_field is not None:
        if requested_field not in _PII_FIELD_ALLOWLIST:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"field {requested_field!r} is not in the PII reveal allowlist. "
                    f"Allowed fields: {sorted(_PII_FIELD_ALLOWLIST)}"
                ),
            )
        audit_field = requested_field
    else:
        # Bare POST (no body or body with field=null) → bulk reveal sentinel.
        audit_field = _BULK_REVEAL_SENTINEL

    # ── Resolve accessor ──────────────────────────────────────────────────────
    # X-Auth-Email is set by nginx auth_request_set from auth_gate's /auth/check
    # response header. If absent, fall back to the internal sentinel.
    accessor: str = (x_auth_email or "").strip().lower() or _ACCESSOR_FALLBACK

    # ── Fetch queue row ───────────────────────────────────────────────────────
    queue_row = await db.fetchrow(
        """
        SELECT queue_id, specialist_id, request_id, customer_phone
          FROM nps.callback_queue
         WHERE queue_id = $1
        """,
        queue_id,
    )
    if queue_row is None:
        raise HTTPException(status_code=404, detail=f"queue_id {queue_id} not found.")

    specialist_id: int = queue_row["specialist_id"]
    request_id_ctx: str | None = queue_row["request_id"]

    # ── Resolve PII value to return ───────────────────────────────────────────
    # Only customer_phone is available in callback_queue right now.
    # Other fields (email, name, address) will come from future OMS / Snowflake joins.
    revealed_value: str | None = None
    if audit_field == "customer_phone" or audit_field == _BULK_REVEAL_SENTINEL:
        revealed_value = queue_row["customer_phone"]

    # ── Insert audit row via single-writer helper (M18) ──────────────────────
    # Post-mig 062: voc_orchestrator no longer has INSERT on audit.pii_access.
    # All audit writes go through audit.log_reveal(...) — a SECURITY DEFINER
    # function owned by voc_audit. Per docs/plans/audit-spec.md §5.
    audited_at = datetime.now(tz=timezone.utc)
    try:
        # PII-guard pass-2 fix: pass p_reason so audit rows are non-NULL on
        # business-purpose. Synthesized per call from the request context.
        synthesized_reason = f"orchestrator reveal: field={audit_field} · queue={queue_id}" + (
            f" · req={request_id_ctx}" if request_id_ctx else ""
        )
        await db.execute(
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
            audit_field,
            accessor,
            _ACCESSOR_ROLE,
            specialist_id,
            request_id_ctx,
            synthesized_reason,
        )
    except Exception as exc:
        logger.error(
            "post_reveal_pii: audit insert failed",
            extra={
                "request_id": rid,
                "queue_id": queue_id,
                "specialist_id": specialist_id,
                "field": audit_field,
                "error": str(exc),
            },
        )
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    logger.info(
        "post_reveal_pii: ok",
        extra={
            "request_id": rid,
            "queue_id": queue_id,
            "specialist_id": specialist_id,
            "field": audit_field,
            "accessor": accessor,
        },
    )

    return RevealPiiResponse(
        queue_id=queue_id,
        field=audit_field,
        value=revealed_value,
        audited_at=audited_at,
        accessor=accessor,
    )
