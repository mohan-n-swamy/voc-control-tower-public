"""request_journey_api routes — /v1/* read endpoints.

All /v1/* gated by X-Internal-Key. Read-only over request_journey.journey.
Phase 1A: state snapshot only. /v1/request/{id}/timeline lands in Phase 1B.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from src.services.request_journey_api.deps import get_ctx, pg_conn, require_internal_key
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

router = APIRouter(prefix="/v1", tags=["request_journey"])
logger = logging.getLogger("request-journey-api")
SERVICE_NAME = "request-journey-api"


def _audit(
    ctx: AccessContext,
    endpoint: str,
    method: str,
    *,
    status_code: int = 200,
    pii_revealed: Optional[bool] = None,
    notes: Optional[str] = None,
) -> None:
    """Best-effort log_access — failures don't 500 the request.

    pii_revealed defaults to (ctx.tier != "org_viewer") — voc_agent +
    stakeholder see raw PII (payload_text + actor_name); org_viewer
    sees masked output via mask_pii_for_tier.
    """
    if pii_revealed is None:
        pii_revealed = ctx.tier != "org_viewer"
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                log_access(
                    cur,
                    ctx=ctx,
                    service=SERVICE_NAME,
                    endpoint=endpoint,
                    method=method,
                    status_code=status_code,
                    pii_revealed=pii_revealed,
                    notes=notes,
                )
                conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"log_access failed for {method} {endpoint}: {e}")


VALID_STATUS = {"active", "assigned", "in_progress", "completed", "cancelled", "rejected"}
WINDOW_RE = re.compile(r"^(\d+)([dh])$")


def _row_to_dict(cur, row) -> dict[str, Any]:
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


def _parse_window(window: str) -> tuple[int, str]:
    """'30d' → (30, 'days'); '24h' → (24, 'hours'). Caps at 365d / 8760h."""
    m = WINDOW_RE.match(window)
    if not m:
        raise HTTPException(status_code=400, detail=f"window must match \\d+[dh] (e.g. 30d, 24h); got {window!r}")
    n = int(m.group(1))
    unit = "days" if m.group(2) == "d" else "hours"
    if unit == "days" and n > 365:
        raise HTTPException(status_code=400, detail="window capped at 365d")
    if unit == "hours" and n > 8760:
        raise HTTPException(status_code=400, detail="window capped at 8760h")
    return n, unit


def _validate_status(status: Optional[str]) -> None:
    if status is not None and status not in VALID_STATUS:
        raise HTTPException(status_code=400, detail=f"status must be one of {sorted(VALID_STATUS)}")


JOURNEY_COLS = """
    request_id, request_id_numeric, specialist_id, hub_id, lab_id, patient_id, order_id,
    original_slot_at, slot_at, final_slot_at,
    report_tat_promised_at, report_tat_promised_minutes,
    request_created_at, specialist_assigned_at, specialist_started_at, arrived_at,
    collection_started_at, collection_completed_at, sample_dropped_at,
    lab_received_at, first_report_generated_at, first_report_delivered_at,
    final_report_delivered_at, report_delivered_at,
    nps_opened_at, nps_completed_at, order_completed_at, cancelled_at,
    reschedule_count, last_rescheduled_at, specialist_change_count, report_count,
    arrival_delay_minutes, arrival_delay_vs_original, assignment_lead_minutes,
    task_duration_minutes, collection_to_drop_minutes,
    report_tat_actual_minutes, report_tat_breach_minutes,
    nps_response_minutes, order_to_completion_hours,
    service_type, draws_count, tests, status,
    city_code, channel,
    sf_created_at, sf_deleted_at,
    created_at, updated_at, synced_at
"""

# Compact list shape — drops the heavy denormalized fields. Used by list endpoints.
JOURNEY_LIST_COLS = """
    request_id, specialist_id, hub_id, patient_id, order_id,
    slot_at, final_slot_at, request_created_at, arrived_at,
    collection_completed_at, final_report_delivered_at, order_completed_at,
    status, service_type, city_code, channel,
    arrival_delay_minutes, report_tat_breach_minutes,
    reschedule_count, specialist_change_count,
    synced_at
"""


# pii-mask: not-applicable — journey rows are numeric ids + timestamps + metrics, no customer fields
@router.get(
    "/request/{request_id}",
    summary="State snapshot for one request_id",
    dependencies=[Depends(require_internal_key)],
)
async def get_request(request_id: str) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {JOURNEY_COLS} FROM request_journey.journey WHERE request_id = %s",
                (request_id,),
            )
            r = cur.fetchone()
            if not r:
                raise HTTPException(status_code=404, detail=f"request_id {request_id} not found")
            return _row_to_dict(cur, r)


@router.get(
    "/by-specialist/{specialist_id}",
    summary="List requests for an FieldSpecialist",
    dependencies=[Depends(require_internal_key)],
)
async def by_specialist(
    specialist_id: int,
    date_from: Optional[datetime] = Query(None, alias="from"),
    date_to: Optional[datetime] = Query(None, alias="to"),
    status: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=5000),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    _validate_status(status)
    sql = f"SELECT {JOURNEY_LIST_COLS} FROM request_journey.journey WHERE specialist_id = %s"
    params: list[Any] = [specialist_id]
    if date_from is not None:
        sql += " AND slot_at >= %s"
        params.append(date_from)
    if date_to is not None:
        sql += " AND slot_at < %s"
        params.append(date_to)
    if status is not None:
        sql += " AND status = %s"
        params.append(status)
    sql += " ORDER BY slot_at DESC NULLS LAST LIMIT %s"
    params.append(limit)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    payload = {"specialist_id": specialist_id, "count": len(rows), "requests": rows}
    # Pass-3 Axis 7 P1 forward-proof — JOURNEY_LIST_COLS today is all
    # numeric IDs + timestamps + city_code, no PII keys. mask_pii_for_tier
    # is a no-op for this shape; wired now so future column additions
    # auto-route through the mask without re-wiring.
    masked = mask_pii_for_tier(payload, ctx.tier)
    _audit(ctx, f"/v1/by-specialist/{specialist_id}", "GET")
    return masked


# pii-mask: not-applicable — journey rows are numeric ids + timestamps + metrics, no customer fields
@router.get(
    "/by-hub/{hub_id}",
    summary="List requests for a hub",
    dependencies=[Depends(require_internal_key)],
)
async def by_hub(
    hub_id: int,
    date_from: Optional[datetime] = Query(None, alias="from"),
    date_to: Optional[datetime] = Query(None, alias="to"),
    status: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=5000),
) -> dict[str, Any]:
    _validate_status(status)
    sql = f"SELECT {JOURNEY_LIST_COLS} FROM request_journey.journey WHERE hub_id = %s"
    params: list[Any] = [hub_id]
    if date_from is not None:
        sql += " AND slot_at >= %s"
        params.append(date_from)
    if date_to is not None:
        sql += " AND slot_at < %s"
        params.append(date_to)
    if status is not None:
        sql += " AND status = %s"
        params.append(status)
    sql += " ORDER BY slot_at DESC NULLS LAST LIMIT %s"
    params.append(limit)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"hub_id": hub_id, "count": len(rows), "requests": rows}


@router.get(
    "/by-patient/{patient_id}",
    summary="List requests for a patient (empty until M10 customer_360)",
    dependencies=[Depends(require_internal_key)],
)
async def by_patient(
    patient_id: int,
    limit: int = Query(500, ge=1, le=5000),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    # patient_id is reserved; populated post-M10 customer_360 backfill.
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {JOURNEY_LIST_COLS}
                  FROM request_journey.journey
                 WHERE patient_id = %s
                 ORDER BY slot_at DESC NULLS LAST
                 LIMIT %s
                """,
                (patient_id, limit),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    payload = {
        "patient_id": patient_id,
        "count": len(rows),
        "requests": rows,
        "note": "patient_id backfill lands in M10 customer_360; expect empty pre-M10",
    }
    # Pass-3 Axis 7 P1 forward-proof — same as by-specialist; no PII keys today.
    masked = mask_pii_for_tier(payload, ctx.tier)
    _audit(ctx, f"/v1/by-patient/{patient_id}", "GET")
    return masked


# pii-mask: not-applicable — journey rows are numeric ids + timestamps + metrics, no customer fields
@router.get(
    "/completed-count",
    summary="Completed request count (DPMO denominator for M19)",
    dependencies=[Depends(require_internal_key)],
)
async def completed_count(
    window: str = Query("30d", description="window like 30d, 7d, 90d, 24h"),
    hub: Optional[int] = Query(None, description="filter by hub_id"),
    city: Optional[str] = Query(None, description="filter by city_code"),
) -> dict[str, Any]:
    n, unit = _parse_window(window)
    interval = f"{n} {unit}"
    sql = """
        SELECT COUNT(*) AS completed_count
          FROM request_journey.journey
         WHERE order_completed_at IS NOT NULL
           AND order_completed_at >= NOW() - %s::interval
    """
    params: list[Any] = [interval]
    if hub is not None:
        sql += " AND hub_id = %s"
        params.append(hub)
    if city:
        sql += " AND city_code = %s"
        params.append(city.upper())
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            (count,) = cur.fetchone()
    return {
        "window": window,
        "hub_id": hub,
        "city_code": city.upper() if city else None,
        "completed_count": count,
    }


@router.get(
    "/request/{request_id}/timeline",
    summary="Full ordered event log for one request (M3 Phase 1B)",
    dependencies=[Depends(require_internal_key)],
)
async def get_request_timeline(
    request_id: str,
    limit: int = Query(500, ge=1, le=2000),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            # Verify the request exists in journey (returns 404 if not)
            cur.execute(
                "SELECT 1 FROM request_journey.journey WHERE request_id = %s",
                (request_id,),
            )
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail=f"request_id {request_id} not found in journey")
            cur.execute(
                """
                SELECT event_id, request_id, event_at, event_type,
                       specialist_id, hub_id, city_code, is_anchor,
                       source, source_row_id, actor_name,
                       from_value, to_value, payload_text
                  FROM request_journey.event
                 WHERE request_id = %s
                 ORDER BY event_at ASC, event_id ASC
                 LIMIT %s
                """,
                (request_id, limit),
            )
            events = [_row_to_dict(cur, r) for r in cur.fetchall()]
    anchors = [e for e in events if e["is_anchor"]]
    payload = {
        "request_id": request_id,
        "count": len(events),
        "anchors": anchors,
        "events": events,
    }
    # Pass-3 Axis 7 P1 — request_journey.event has 510,974 rows with
    # payload_text non-null. 0 rows have phone/email shape today (events
    # are system-generated) but actor_name is spec'd to carry customer-
    # staff identifier. _FREETEXT_FIELDS includes payload_text;
    # _NAME_FIELDS includes actor_name (extended via Agent F's commit on
    # auth_gate.py). Forward-proof; mask scrubs nested fields.
    masked = mask_pii_for_tier(payload, ctx.tier)
    _audit(ctx, f"/v1/request/{request_id}/timeline", "GET")
    return masked


# pii-mask: not-applicable — journey rows are numeric ids + timestamps + metrics, no customer fields
@router.get(
    "/stats/by-status",
    summary="Row counts grouped by status (optionally windowed)",
    dependencies=[Depends(require_internal_key)],
)
async def stats_by_status(
    date_from: Optional[datetime] = Query(None, alias="from"),
    date_to: Optional[datetime] = Query(None, alias="to"),
) -> dict[str, Any]:
    sql = """
        SELECT status, COUNT(*) AS n
          FROM request_journey.journey
         WHERE 1=1
    """
    params: list[Any] = []
    if date_from is not None:
        sql += " AND request_created_at >= %s"
        params.append(date_from)
    if date_to is not None:
        sql += " AND request_created_at < %s"
        params.append(date_to)
    sql += " GROUP BY status ORDER BY n DESC"
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    total = sum(r["n"] for r in rows)
    return {
        "from": date_from.isoformat() if date_from else None,
        "to": date_to.isoformat() if date_to else None,
        "total": total,
        "by_status": rows,
    }
