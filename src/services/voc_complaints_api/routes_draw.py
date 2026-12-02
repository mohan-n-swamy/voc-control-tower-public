"""voc_complaints_api — request draw-detail composer.

GET /v1/voc/request/{request_id}/draw-detail — single endpoint composing
journey + nps + specialist + patient + complaint-count for one request_id.

Backs the E3 "Draw detail" screen on the frontend. Read-only fan-out
across 5 tables; no mutations. All joins keyed off the TEXT request_id
(e.g. 'BLR1007556').

PII surface: returns patient_name + patient_mobile_last4 + specialist_name.
mask_pii_for_tier handles org_viewer.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Path
from prometheus_client import Counter, Histogram

from src.services.voc_complaints_api.deps import (
    get_ctx,
    pg_conn,
    require_internal_key,
)
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

router = APIRouter(prefix="/v1/voc", tags=["voc_complaints_draw"])
logger = logging.getLogger("voc-complaints-api.draw")

_SERVICE = "voc-complaints-api"

REQ_COUNTER = Counter(
    "voc_complaints_api_draw_requests_total",
    "voc_complaints_api draw-detail request count by status",
    ["status"],
)
REQ_LATENCY = Histogram(
    "voc_complaints_api_draw_request_latency_seconds",
    "voc_complaints_api draw-detail latency seconds",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


def _emit_access_log(*, ctx: AccessContext, request_id: str, status_code: int = 200) -> None:
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                log_access(
                    cur,
                    ctx=ctx,
                    service=_SERVICE,
                    endpoint=f"/v1/voc/request/{request_id}/draw-detail",
                    method="GET",
                    status_code=status_code,
                    pii_revealed=(ctx.tier != "org_viewer"),
                    notes=f"voc_complaints.draw_detail:{request_id}",
                )
            conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "access_log_insert_failed",
            extra={"endpoint": "draw-detail", "error": str(e)[:200]},
        )


def _iso(v: Any) -> Optional[str]:
    return v.isoformat() if v is not None and hasattr(v, "isoformat") else v


@router.get(
    "/request/{request_id}/draw-detail",
    summary="Composer: journey + nps + specialist + patient + complaint-count",
    dependencies=[Depends(require_internal_key)],
)
def draw_detail(
    request_id: str = Path(..., min_length=3, max_length=64),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    """Fan-out read for the E3 draw page.

    5 sub-queries (single connection, separate statements — keeps each
    optimizer-simple and lets a degraded panel fail without nuking the
    whole response):

      1. journey   — slot_at, arrived_at, arrival_delay_minutes, draws_count, status
      2. nps       — nps score, specialist_id, specialist_name, painful flag, prick_count
      3. specialist    — fallback name/hub when NPS row is absent (uncompleted survey)
      4. patient   — patient_name + mobile_last4 via order_patient_safe
      5. cases     — voc_complaint_count + earliest voc_case_id on this request_id

    Returns degraded={panel: reason} per-panel when a sub-query fails or
    returns no rows (vs 404 for the whole composite).
    """
    rid = request_id.strip()
    if not rid:
        REQ_COUNTER.labels(status="400").inc()
        raise HTTPException(status_code=400, detail="request_id required")

    degraded: dict[str, str] = {}
    journey: Optional[dict[str, Any]] = None
    nps: Optional[dict[str, Any]] = None
    specialist: Optional[dict[str, Any]] = None
    patient: Optional[dict[str, Any]] = None
    voc_complaint_count = 0
    voc_case_id: Optional[int] = None

    with REQ_LATENCY.time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # 1 — journey
                try:
                    cur.execute(
                        """
                        SELECT request_id, request_id_numeric, specialist_id, hub_id,
                               original_slot_at, slot_at, final_slot_at,
                               arrived_at, collection_started_at,
                               collection_completed_at,
                               arrival_delay_minutes, draws_count,
                               status, city_code, channel
                        FROM request_journey.journey
                        WHERE request_id = %s
                        LIMIT 1
                        """,
                        (rid,),
                    )
                    row = cur.fetchone()
                    if row is None:
                        degraded["journey"] = "request_id not found in journey"
                    else:
                        cols = [d.name for d in cur.description]
                        journey = {c: _iso(v) for c, v in zip(cols, row, strict=False)}
                except Exception as e:  # noqa: BLE001
                    logger.warning("draw_journey_failed", extra={"err": str(e)[:200]})
                    degraded["journey"] = "query failed"

                # 2 — nps response (most recent for this request_id)
                try:
                    cur.execute(
                        """
                        SELECT nps, specialist_id, specialist_name, specialist_photo,
                               hub_name, scheduled_at, completed_at,
                               needle_prick_experience, prick_count,
                               single_needle_prick, is_painful,
                               is_grooming_fail, feedback_comments
                        FROM nps.response_live
                        WHERE request_id = %s
                        ORDER BY COALESCE(completed_at, last_autosave_at, source_created_at) DESC NULLS LAST
                        LIMIT 1
                        """,
                        (rid,),
                    )
                    row = cur.fetchone()
                    if row is None:
                        degraded["nps"] = "no NPS survey for this request"
                    else:
                        cols = [d.name for d in cur.description]
                        nps = {c: _iso(v) for c, v in zip(cols, row, strict=False)}
                except Exception as e:  # noqa: BLE001
                    logger.warning("draw_nps_failed", extra={"err": str(e)[:200]})
                    degraded["nps"] = "query failed"

                # 3 — specialist (fallback identity if nps absent OR for hub override)
                specialist_id_to_lookup: Optional[int] = None
                if nps and nps.get("specialist_id"):
                    specialist_id_to_lookup = nps["specialist_id"]
                elif journey and journey.get("specialist_id"):
                    specialist_id_to_lookup = journey["specialist_id"]

                if specialist_id_to_lookup is not None:
                    try:
                        # JOIN person_link for rejoin awareness (mig 107).
                        cur.execute(
                            """
                            SELECT m.specialist_id, m.emp_id, m.name_canonical, m.status,
                                   m.hub_id, m.mobile_number, m.photo_url,
                                   pl.person_id,
                                   (SELECT COUNT(*) FROM specialist.person_link p2
                                     WHERE p2.person_id = pl.person_id) AS rejoin_count
                            FROM specialist.master m
                            LEFT JOIN specialist.person_link pl ON pl.specialist_id = m.specialist_id
                            WHERE m.specialist_id = %s
                            LIMIT 1
                            """,
                            (specialist_id_to_lookup,),
                        )
                        row = cur.fetchone()
                        if row is not None:
                            specialist = {
                                "specialist_id": row[0],
                                "emp_id": row[1],
                                "name_canonical": row[2],
                                "status": row[3],
                                "hub_id": row[4],
                                # mobile_number is masked by mask_pii_for_tier
                                # for org_viewer; voc_agent sees full.
                                "mobile_number": row[5],
                                "photo_url": row[6],
                                # Person-link surfacing (mig 107).
                                "person_id": row[7],
                                "rejoin_count": int(row[8]) if row[8] is not None else None,
                            }
                    except Exception as e:  # noqa: BLE001
                        logger.warning("draw_specialist_failed", extra={"err": str(e)[:200]})
                        degraded["specialist"] = "query failed"

                # 4 — patient (order_patient_safe; PII-safe by design)
                try:
                    # order_patient.request_id is BIGINT; journey.request_id_numeric
                    # carries the numeric part. Strip city prefix from rid as a
                    # fallback when journey row is absent.
                    request_id_numeric = journey.get("request_id_numeric") if journey else None
                    if request_id_numeric is None:
                        # Extract trailing digits from 'BLR1007556' style
                        digits = "".join(ch for ch in rid if ch.isdigit())
                        request_id_numeric = int(digits) if digits else None

                    if request_id_numeric is not None:
                        # Multi-patient family bookings: 1 request_id can have N
                        # ORDERS rows (per mig 108). Return ALL patient rows; the
                        # frontend renders one card per patient. ORDER BY
                        # order_patient_id keeps draw-order stable across requests.
                        cur.execute(
                            """
                            SELECT patient_name, patient_mobile_last4,
                                   age_bucket, city_code, order_amount_inr,
                                   test_count, test_category_summary,
                                   order_completed_at
                            FROM customer_360.order_patient_safe
                            WHERE request_id = %s
                            ORDER BY order_completed_at NULLS LAST,
                                     COALESCE(patient_name, '')
                            """,
                            (request_id_numeric,),
                        )
                        rows = cur.fetchall()
                        if not rows:
                            degraded["patient"] = "no order_patient row for request"
                        else:
                            cols = [d.name for d in cur.description]
                            patient = [{c: _iso(v) for c, v in zip(cols, r, strict=False)} for r in rows]
                    else:
                        degraded["patient"] = "request_id has no numeric suffix"
                except Exception as e:  # noqa: BLE001
                    logger.warning("draw_patient_failed", extra={"err": str(e)[:200]})
                    degraded["patient"] = "query failed"

                # 5 — scorecard (VPP scale + pain/hematoma flags + collection_type).
                # Per Mohan completed-only doctrine: task_status=3 + not-deleted.
                # Multi-specialist on same request: latest sync wins (sync_updated_at DESC).
                scorecard: Optional[dict[str, Any]] = None
                try:
                    cur.execute(
                        """
                        SELECT vpp_pain_flag, vpp_scale_value, vpp_scale_answered,
                               vpp_hematoma_flag, collection_type, scheduled_at,
                               arrived_time, latest_nps_comment_summary
                        FROM specialist.scorecard
                        WHERE request_id = %s
                          AND task_status = 3
                          AND deleted_at_sf IS NULL
                        ORDER BY sync_updated_at DESC NULLS LAST
                        LIMIT 1
                        """,
                        (rid,),
                    )
                    row = cur.fetchone()
                    if row is not None:
                        cols = [d.name for d in cur.description]
                        scorecard = {c: _iso(v) for c, v in zip(cols, row, strict=False)}
                    else:
                        degraded["scorecard"] = "no completed scorecard row"
                except Exception as e:  # noqa: BLE001
                    logger.warning("draw_scorecard_failed", extra={"err": str(e)[:200]})
                    degraded["scorecard"] = "query failed"

                # 6 — voc_complaint_count + earliest voc_case_id
                try:
                    cur.execute(
                        """
                        SELECT COUNT(*)::int,
                               MIN(voc_case_id)
                        FROM voc_complaints.case
                        WHERE request_id = %s
                        """,
                        (rid,),
                    )
                    row = cur.fetchone()
                    if row is not None:
                        voc_complaint_count = int(row[0] or 0)
                        voc_case_id = row[1]
                except Exception as e:  # noqa: BLE001
                    logger.warning("draw_cases_failed", extra={"err": str(e)[:200]})
                    degraded["cases"] = "query failed"

    # 404 only when the request truly doesn't exist anywhere
    if journey is None and nps is None and patient is None:
        REQ_COUNTER.labels(status="404").inc()
        raise HTTPException(
            status_code=404,
            detail=f"request_id {rid} not found in journey / nps / order_patient",
        )

    # Compute minutes_late convenience (negative = early)
    minutes_late: Optional[int] = None
    if journey is not None:
        minutes_late = journey.get("arrival_delay_minutes")

    payload = {
        "request_id": rid,
        "minutes_late": minutes_late,
        "journey": journey,
        "nps": nps,
        "specialist": specialist,
        "patient": patient,  # list[dict] post-mig-108 (was single dict)
        "scorecard": scorecard,  # new — VPP scale + flags + collection_type
        "voc_complaint_count": voc_complaint_count,
        "voc_case_id": voc_case_id,
        "meta": {
            "degraded_panels": degraded or None,
        },
    }

    REQ_COUNTER.labels(status="200").inc()
    _emit_access_log(ctx=ctx, request_id=rid)
    return mask_pii_for_tier(payload, ctx.tier)
