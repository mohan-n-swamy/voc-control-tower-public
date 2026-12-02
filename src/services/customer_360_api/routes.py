"""customer_360_api /v1/* endpoints. X-Internal-Key gated.

Safe reads vs reveal pattern:
  GET  /v1/customer/{id}                    → Tier-1 only (no audit log)
  GET  /v1/order-patient/{request_id}       → Tier-1 only
  POST /v1/customer/{id}/reveal             → Tier-2 (audit row written first)
  POST /v1/order-patient/{request_id}/reveal → Tier-2 (audit row written first)

Per docs/plans/customer_360-spec.md §8.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

from src.services.customer_360_api.deps import get_ctx, pg_conn, require_internal_key
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

# Service id stamped into rbac.access_log.service for every audit row.
_SERVICE = "customer-360-api"

router = APIRouter(prefix="/v1", tags=["customer_360"])


def _row_to_dict(cur, row) -> dict[str, Any]:
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


# ============================================================================
# Safe reads (no audit log)
# ============================================================================


@router.get(
    "/customer/{customer_id}",
    summary="Customer Tier-1 (name + mobile_last4 + counters)",
    dependencies=[Depends(require_internal_key)],
)
async def get_customer(
    customer_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT customer_id, mobile_hash, customer_name, mobile_last4,
                       is_shared_mobile_flag, total_orders_seen,
                       first_seen_at, last_seen_at, snowflake_synced_at
                  FROM customer_360.customer_safe
                 WHERE customer_id = %s
                """,
                (customer_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"customer_id {customer_id} not found")
            payload = _row_to_dict(cur, row)
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint=f"/v1/customer/{customer_id}",
                method="GET",
                status_code=200,
                pii_revealed=(ctx.tier != "org_viewer"),
                notes=f"customer_360.customer.read:{customer_id}",
            )
        conn.commit()
    return mask_pii_for_tier(payload, ctx.tier)


@router.get(
    "/customer/by-mobile-hash/{mobile_hash}",
    summary="Dedup lookup by mobile_hash (SHA-256 of E.164)",
    dependencies=[Depends(require_internal_key)],
)
async def by_mobile_hash(
    mobile_hash: str,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT customer_id, mobile_hash, customer_name, mobile_last4,
                       is_shared_mobile_flag, total_orders_seen,
                       first_seen_at, last_seen_at, snowflake_synced_at
                  FROM customer_360.customer_safe
                 WHERE mobile_hash = %s
                """,
                (mobile_hash,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="mobile_hash not found")
            payload = _row_to_dict(cur, row)
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint=f"/v1/customer/by-mobile-hash/{mobile_hash[:8]}",
                method="GET",
                status_code=200,
                pii_revealed=(ctx.tier != "org_viewer"),
                notes=f"customer_360.customer.by_mobile:{mobile_hash[-4:]}",
            )
        conn.commit()
    return mask_pii_for_tier(payload, ctx.tier)


@router.get(
    "/customer/{customer_id}/patients",
    summary="All order_patient rows for this customer (Tier-1)",
    dependencies=[Depends(require_internal_key)],
)
async def customer_patients(
    customer_id: int,
    limit: int = Query(200, ge=1, le=2000),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT request_id, patient_name, age_bucket, patient_mobile_last4,
                       order_completed_at
                  FROM customer_360.order_patient_safe
                 WHERE customer_id = %s
                 ORDER BY order_completed_at DESC NULLS LAST
                 LIMIT %s
                """,
                (customer_id, limit),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint=f"/v1/customer/{customer_id}/patients",
                method="GET",
                status_code=200,
                pii_revealed=(ctx.tier != "org_viewer"),
                notes=f"customer_360.patients.list:{customer_id}",
            )
        conn.commit()
    payload = {"customer_id": customer_id, "count": len(rows), "patients": rows}
    return mask_pii_for_tier(payload, ctx.tier)


@router.get(
    "/customer/{customer_id}/orders",
    summary="List of order request_ids for this customer (Tier-1)",
    dependencies=[Depends(require_internal_key)],
)
async def customer_orders(
    customer_id: int,
    limit: int = Query(200, ge=1, le=2000),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT request_id, specialist_id_at_completion, order_amount_inr,
                       city_code, pincode_prefix, payment_mode,
                       test_count, test_category_summary,
                       order_created_at, order_completed_at
                  FROM customer_360.order_patient_safe
                 WHERE customer_id = %s
                 ORDER BY order_completed_at DESC NULLS LAST
                 LIMIT %s
                """,
                (customer_id, limit),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint=f"/v1/customer/{customer_id}/orders",
                method="GET",
                status_code=200,
                pii_revealed=(ctx.tier != "org_viewer"),
                notes=f"customer_360.orders.list:{customer_id}",
            )
        conn.commit()
    payload = {"customer_id": customer_id, "count": len(rows), "orders": rows}
    return mask_pii_for_tier(payload, ctx.tier)


@router.get(
    "/order-patient/{request_id}",
    summary="Order-patient Tier-1 (name + age_bucket + safe order facts)",
    dependencies=[Depends(require_internal_key)],
)
async def get_order_patient(
    request_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT request_id, customer_id,
                       patient_name, age_bucket, patient_mobile_last4,
                       specialist_id_at_completion, order_amount_inr,
                       city_code, pincode_prefix, payment_mode,
                       test_count, test_category_summary,
                       order_created_at, order_completed_at, snowflake_synced_at
                  FROM customer_360.order_patient_safe
                 WHERE request_id = %s
                """,
                (request_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"request_id {request_id} not found")
            payload = _row_to_dict(cur, row)
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint=f"/v1/order-patient/{request_id}",
                method="GET",
                status_code=200,
                pii_revealed=(ctx.tier != "org_viewer"),
                notes=f"customer_360.order_patient.read:{request_id}",
            )
        conn.commit()
    return mask_pii_for_tier(payload, ctx.tier)


# ============================================================================
# Stats
# ============================================================================


# pii-mask: not-applicable — aggregate age-bucket counts only, no customer data
@router.get(
    "/stats/age-bucket",
    summary="Counts by age_bucket (M9 pediatric/geriatric denominator)",
    dependencies=[Depends(require_internal_key)],
)
async def stats_age_bucket(
    window: str = Query("90d", regex="^(7d|30d|90d|lifetime)$"),
) -> dict[str, Any]:
    where = ""
    days = {"7d": 7, "30d": 30, "90d": 90}.get(window)
    if days is not None:
        where = f"WHERE order_completed_at >= NOW() - INTERVAL '{days} days'"
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT age_bucket, COUNT(*) AS n
                  FROM customer_360.order_patient_safe
                  {where}
                 GROUP BY age_bucket
                 ORDER BY n DESC
                """
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"window": window, "buckets": rows}


# ============================================================================
# Reveal — audit-gated PII unmask (writes voc.pii_access_audit row first)
# ============================================================================


class RevealBody(BaseModel):
    reason: str = Field(..., min_length=3, max_length=500)
    batch_request_id: Optional[str] = Field(None, max_length=80)


# pii-mask: not-applicable — deliberate tier-2 PII reveal - internal-key-gated, audit row written first; masking defeats reveal
@router.post(
    "/customer/{customer_id}/reveal",
    summary="Reveal customer Tier-2 PII (writes audit.pii_access row first)",
    dependencies=[Depends(require_internal_key)],
)
async def reveal_customer(
    customer_id: int,
    body: RevealBody,
    x_user_email: str = Header(..., description="Caller's email — logged into audit"),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT * FROM customer_360.reveal_customer_pii(%s, %s, %s, %s)
                """,
                (customer_id, x_user_email, body.reason, body.batch_request_id),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"customer_id {customer_id} not found")
            result = _row_to_dict(cur, row)
        conn.commit()
    return result


# pii-mask: not-applicable — deliberate tier-2 PII reveal - internal-key-gated, audit row written first; masking defeats reveal
@router.post(
    "/order-patient/{request_id}/reveal",
    summary="Reveal order-patient Tier-2 PII (writes audit.pii_access row first)",
    dependencies=[Depends(require_internal_key)],
)
async def reveal_order_patient(
    request_id: int,
    body: RevealBody,
    x_user_email: str = Header(..., description="Caller's email — logged into audit"),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT * FROM customer_360.reveal_order_patient_pii(%s, %s, %s, %s)
                """,
                (request_id, x_user_email, body.reason, body.batch_request_id),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"request_id {request_id} not found")
            result = _row_to_dict(cur, row)
        conn.commit()
    return result


# ============================================================================
# Composite timeline (M3 request_journey.event + M16/W1/M13 future joins)
# ============================================================================


@router.get(
    "/timeline/{request_id}",
    summary="Composite timeline: journey events + (future) call summary + FD tickets",
    dependencies=[Depends(require_internal_key)],
)
async def timeline(
    request_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    # Phase 1.0 — return order_patient + journey events from M3 (events live in
    # a partitioned table; surface what we own; remote calls deferred to Phase 1.1).
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT request_id, customer_id, patient_name, age_bucket,
                       specialist_id_at_completion, order_amount_inr,
                       city_code, pincode_prefix,
                       order_created_at, order_completed_at
                  FROM customer_360.order_patient_safe
                 WHERE request_id = %s
                """,
                (request_id,),
            )
            order_row = cur.fetchone()
            if not order_row:
                raise HTTPException(status_code=404, detail=f"request_id {request_id} not found")
            order = _row_to_dict(cur, order_row)
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint=f"/v1/timeline/{request_id}",
                method="GET",
                status_code=200,
                pii_revealed=(ctx.tier != "org_viewer"),
                notes=f"customer_360.timeline:{request_id}",
            )
        conn.commit()
    payload = {
        "request_id": request_id,
        "order_patient": order,
        "events": [],  # Phase 1.1: pull from request_journey.event via journey-api
        "call_summary": None,  # Phase 2: W1 TelephonyProvider
        "freshdesk_tickets": [],  # Phase 2: M13
    }
    return mask_pii_for_tier(payload, ctx.tier)
