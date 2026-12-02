"""
PII reveal route for specialist-360-api.

POST /v1/specialist/{id}/reveal-pii

Allowed fields: phone | aadhaar | address
Required JWT role: quality_lead | hr | training  (voc_agent → 403)

Per plan §10 + §15 OV1 (Aadhaar Option B):
  - Write audit.pii_access row BEFORE returning the value.
  - phone   → specialist.master.mobile_number
  - aadhaar → specialist.identity_documents WHERE document_type='aadhaar'
              → 404 with placeholder if row absent (not yet on file)
  - address → concatenated specialist.master.address_* fields
  - Bump specialist_360_pii_reveals_total{field} Prometheus counter.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from src.services.specialist_360_api.auth import extract_accessor_email
from src.services.specialist_360_api.deps import get_db
from src.services.specialist_360_api.metrics import PII_REVEALS_TOTAL
from src.services.specialist_360_api.models import PiiRevealRequest, PiiRevealResponse
from src.shared.logging_setup import get_logger

logger = get_logger("specialist-360-api.reveal_pii")

router = APIRouter(tags=["pii"])

# F-005 2026-05-19: hmo_email added — personal email (m.hmo_email or
# user_registry.email fallback) was previously shipped on every E2 profile
# read with no audit trail. Now reveal-gated like the others.
_ALLOWED_FIELDS = {"phone", "aadhaar", "address", "dob", "hmo_email"}

# F-005 HOTFIX 2026-05-20: M24 RBAC tier gate via rbac.user_role.
# Previously gated on X-Auth-Role header, but nginx never sets that header —
# only $auth_email. Role therefore defaulted to "voc_agent" (auth.py:111),
# which IS in _PII_ROLES, so ANY ops.example.net domain-admit user
# (org_viewer floor) could POST reveal-pii and get raw PII back.
# Live V-gate 2026-05-20: curl with X-Auth-Email + no X-Auth-Role → 200 +
# real mobile number returned. Mirror voc_orchestrator's reveal_pii pattern:
# resolve tier inline from rbac.user_role keyed on X-Auth-Email. Default to
# org_viewer (deny) when row absent/expired/inactive.
_ALLOWED_TIERS = ("voc_agent", "stakeholder", "rbac_admin")


@router.post(
    "/v1/specialist/{specialist_id}/reveal-pii",
    response_model=PiiRevealResponse,
    summary="Reveal a PII field for one FieldSpecialist (tier-gated via rbac.user_role + audited)",
)
async def reveal_pii(
    specialist_id: int,
    body: PiiRevealRequest,
    accessor: str = Depends(extract_accessor_email),
    conn: Any = Depends(get_db),
) -> PiiRevealResponse:
    """
    Return the full value of a PII field for one FieldSpecialist.

    Writes an audit row to audit.pii_access before returning.
    Caller must have an active grant in rbac.user_role with tier ∈
    {voc_agent, stakeholder, rbac_admin}. org_viewer floor → 403.

    Accessor email comes from extract_accessor_email — reads X-Auth-Email
    forwarded by nginx (PATH A) or proxies Bearer→/auth/check (PATH B).
    """
    # ── M24 RBAC tier gate (HOTFIX 2026-05-20) ────────────────────────────────
    # voc_specialist_360 role has SELECT on rbac.user_role (verified prod).
    # Mirror of voc_orchestrator/routes/reveal_pii.py:142-169 pattern.
    accessor_norm = (accessor or "").strip().lower()
    if not accessor_norm:
        raise HTTPException(
            status_code=401,
            detail="X-Auth-Email missing — request appears to have bypassed auth_gate.",
        )
    # Pick highest-ranked VOC tier, ignoring Netra-only rows (reviewer/
    # adjudicator, mig 138) a user may also hold. "ORDER BY granted_at" let a
    # later Netra grant bury an rbac_admin and wrongly 403 the reveal.
    tier_row = await conn.fetchrow(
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
        accessor_norm,
    )
    caller_tier = tier_row["tier"] if tier_row else "org_viewer"
    if caller_tier not in _ALLOWED_TIERS:
        logger.warning(
            "pii_reveal_denied_tier specialist_id=%s accessor=%s tier=%s",
            specialist_id,
            accessor_norm,
            caller_tier,
        )
        raise HTTPException(
            status_code=403,
            detail=(f"PII reveal requires voc_agent tier or above; " f"caller tier={caller_tier!r} is insufficient."),
        )
    # Use the resolved tier as the role string for audit row.
    role = caller_tier

    field = body.field.lower()
    if field not in _ALLOWED_FIELDS:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid field '{field}'. Must be one of: {sorted(_ALLOWED_FIELDS)}",
        )

    value: str

    if field == "phone":
        row = await conn.fetchrow(
            "SELECT mobile_number FROM specialist.master WHERE specialist_id = $1",
            specialist_id,
        )
        if not row or not row["mobile_number"]:
            raise HTTPException(
                status_code=404,
                detail=f"FieldSpecialist {specialist_id} not found or no phone on file.",
            )
        value = row["mobile_number"]

    elif field == "aadhaar":
        # Per plan §15 OV1 Option B: separate table; 404 when row absent.
        aadhaar_row = await conn.fetchrow(
            """
            SELECT document_full
            FROM specialist.identity_documents
            WHERE specialist_id = $1
              AND document_type = 'aadhaar'
            """,
            specialist_id,
        )
        if not aadhaar_row:
            raise HTTPException(
                status_code=404,
                detail="Aadhaar: not yet on file",
            )
        value = aadhaar_row["document_full"]

    elif field == "dob":
        # PII-A 2026-05-14: dob removed from default /v2/identity responses
        # (only dob_year remains). Full DOB now only available via this
        # audit-gated reveal route.
        row = await conn.fetchrow(
            "SELECT dob FROM specialist_360.identity WHERE specialist_id = $1",
            specialist_id,
        )
        if not row or not row["dob"]:
            raise HTTPException(
                status_code=404,
                detail=f"FieldSpecialist {specialist_id} not found or no DOB on file.",
            )
        value = row["dob"].isoformat()

    elif field == "hmo_email":
        # COALESCE the legacy hmo_email column with the live MPle directory
        # entry (training.user_registry.email keyed on hmo_emp_id). Mirrors the
        # 2026-05-17 B39 derivation that USED to happen at profile-read time
        # — moved here so the full value is now audit-gated.
        row = await conn.fetchrow(
            """
            SELECT COALESCE(NULLIF(m.hmo_email, ''), ur.email) AS hmo_email
              FROM specialist.master m
              LEFT JOIN training.user_registry ur ON ur.employee_code = m.hmo_emp_id
             WHERE m.specialist_id = $1
            """,
            specialist_id,
        )
        if not row or not row["hmo_email"]:
            raise HTTPException(
                status_code=404,
                detail=f"FieldSpecialist {specialist_id} not found or no HMO email on file.",
            )
        value = row["hmo_email"]

    elif field == "address":
        row = await conn.fetchrow(
            """
            SELECT address_line, address_city, address_state, address_pincode
            FROM specialist.master
            WHERE specialist_id = $1
            """,
            specialist_id,
        )
        if not row:
            raise HTTPException(
                status_code=404,
                detail=f"FieldSpecialist {specialist_id} not found.",
            )
        parts = [
            row["address_line"] or "",
            row["address_city"] or "",
            row["address_state"] or "",
            row["address_pincode"] or "",
        ]
        value = ", ".join(p for p in parts if p)
        if not value:
            value = "Address not on file"

    # Write audit row BEFORE returning value (defence-in-depth: if write fails
    # we raise rather than returning PII without audit trail).
    # `accessor` is injected by Depends(extract_accessor_email) — already real.
    #
    # Post-mig 062 (M18 audit): voc_specialist_360 no longer has INSERT on
    # audit.pii_access. The row is written via the single-writer helper
    # audit.log_reveal(...) (SECURITY DEFINER, owner voc_audit).
    # Per docs/plans/audit-spec.md §5.
    # PII-guard pass-2 fix 2026-05-14: pass p_reason so audit rows have a
    # non-NULL business-purpose. Until PiiRevealRequest grows a `reason`
    # field, use a synthesized per-route reason that records the field +
    # request_id_context. Closes pass-2 audit-reason asymmetry finding.
    synthesized_reason = f"specialist-360 reveal: field={field}" + (
        f" · req={body.request_id_context}" if body.request_id_context else ""
    )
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
        field,
        accessor,
        role,
        specialist_id,
        body.request_id_context,
        synthesized_reason,
    )

    PII_REVEALS_TOTAL.labels(field=field).inc()

    return PiiRevealResponse(field=field, value=value)
