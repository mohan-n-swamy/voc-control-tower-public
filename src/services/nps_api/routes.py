"""nps_api /v1/* read endpoints. X-Internal-Key gated + M24 RBAC tier-masked.

2026-05-15 Pass-3 Axis 7 P0 — feedback_comments was LIVE-confirmed
leaking customer-typed email + phone to org_viewer. Pattern
adopted from voc_complaints_api/routes_full.py gold-standard:

  1. ctx: AccessContext = Depends(get_ctx) on every handler
  2. mask_pii_for_tier(payload, ctx.tier) on every return
  3. log_access(...) on every handler for audit-trail completeness
     (pass-1 carryover wire-up)

Aggregate-only handlers (/stats/by-specialist, /stats/by-date) carry the
`# pii-mask: not-applicable — aggregate counts only` exemption
comment so Agent A's PII-mask G-guard lint can spot them. They still
call log_access with pii_revealed=False so the audit-trail is
complete.

feedback_comments is in _FREETEXT_FIELDS in auth_gate so the mask
walker regex-scrubs phone + email out of the prose for org_viewer
while voc_agent / stakeholder see the raw narrative.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from src.services.nps_api.deps import get_ctx, pg_conn, require_internal_key
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

router = APIRouter(prefix="/v1", tags=["nps"])

# Service identifier passed to log_access — matches the rbac.access_log
# service column shape used by sibling services.
_SERVICE = "nps-api"


def _row_to_dict(cur, row) -> dict[str, Any]:
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


COLS = """
    feedback_uuid, response_id, survey_id, source_status,
    request_id, specialist_id, emp_id, specialist_name, specialist_photo,
    hub_name, city_code, scheduled_at,
    nps, navigation, experience, prick, appearance, prick_count,
    single_needle_prick, needle_prick_experience, feedback_comments,
    is_bad_nps, is_painful, is_grooming_fail, has_comment,
    source_created_at, completed_at, synced_at
"""


@router.get(
    "/response/{feedback_uuid}",
    summary="Single response by feedback_uuid",
    dependencies=[Depends(require_internal_key)],
)
async def get_response(
    feedback_uuid: str,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {COLS} FROM nps.response_live WHERE feedback_uuid = %s",
                (feedback_uuid,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"feedback_uuid {feedback_uuid} not found")
            payload = _row_to_dict(cur, row)
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint=f"/v1/response/{feedback_uuid}",
                method="GET",
                status_code=200,
                pii_revealed=(ctx.tier != "org_viewer"),
                notes=f"nps.response.read:{feedback_uuid}",
            )
        conn.commit()
    return mask_pii_for_tier(payload, ctx.tier)


@router.get(
    "/by-request/{request_id}",
    summary="All responses for a request_id",
    dependencies=[Depends(require_internal_key)],
)
async def by_request(
    request_id: str,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {COLS} FROM nps.response_live WHERE request_id = %s ORDER BY completed_at DESC",
                (request_id,),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint=f"/v1/by-request/{request_id}",
                method="GET",
                status_code=200,
                pii_revealed=(ctx.tier != "org_viewer"),
                notes=f"nps.by_request.read:{request_id}",
            )
        conn.commit()
    payload = {"request_id": request_id, "count": len(rows), "responses": rows}
    return mask_pii_for_tier(payload, ctx.tier)


@router.get(
    "/by-specialist/{specialist_id}",
    summary="Response feed for an FieldSpecialist",
    dependencies=[Depends(require_internal_key)],
)
async def by_specialist(
    specialist_id: int,
    days: int = Query(30, ge=1, le=365),
    limit: int = Query(200, ge=1, le=2000),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {COLS} FROM nps.response_live
                 WHERE specialist_id = %s
                   AND completed_at >= NOW() - %s::interval
                 ORDER BY completed_at DESC
                 LIMIT %s
                """,
                (specialist_id, f"{days} days", limit),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint=f"/v1/by-specialist/{specialist_id}",
                method="GET",
                status_code=200,
                pii_revealed=(ctx.tier != "org_viewer"),
                notes=f"nps.by_specialist.read:{specialist_id}",
            )
        conn.commit()
    payload = {"specialist_id": specialist_id, "days": days, "count": len(rows), "responses": rows}
    return mask_pii_for_tier(payload, ctx.tier)


@router.get(
    "/quotes/by-specialist/{specialist_id}",
    summary="Top-3 best + worst customer quotes for an FieldSpecialist (3+3)",
    dependencies=[Depends(require_internal_key)],
)
async def quotes_by_specialist(
    specialist_id: int,
    days: int = Query(180, ge=1, le=365),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    """Ranks by NPS asc/desc within comment-bearing rows."""
    with pg_conn() as conn:
        with conn.cursor() as cur:
            # WORST: NPS<=3 only (true bad feedback)
            cur.execute(
                """
                SELECT feedback_uuid, nps, needle_prick_experience, appearance,
                       feedback_comments, completed_at, request_id
                  FROM nps.response_live
                 WHERE specialist_id = %s
                   AND has_comment = TRUE
                   AND nps IS NOT NULL AND nps <= 3
                   AND completed_at >= NOW() - %s::interval
                 ORDER BY nps ASC, completed_at DESC
                 LIMIT 3
                """,
                (specialist_id, f"{days} days"),
            )
            worst = [_row_to_dict(cur, r) for r in cur.fetchall()]
            # BEST: NPS>=4 only (true good feedback)
            cur.execute(
                """
                SELECT feedback_uuid, nps, needle_prick_experience, appearance,
                       feedback_comments, completed_at, request_id
                  FROM nps.response_live
                 WHERE specialist_id = %s
                   AND has_comment = TRUE
                   AND nps IS NOT NULL AND nps >= 4
                   AND completed_at >= NOW() - %s::interval
                 ORDER BY nps DESC, completed_at DESC
                 LIMIT 3
                """,
                (specialist_id, f"{days} days"),
            )
            best = [_row_to_dict(cur, r) for r in cur.fetchall()]
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint=f"/v1/quotes/by-specialist/{specialist_id}",
                method="GET",
                status_code=200,
                pii_revealed=(ctx.tier != "org_viewer"),
                notes=f"nps.quotes_by_specialist.read:{specialist_id}",
            )
        conn.commit()
    payload = {
        "specialist_id": specialist_id,
        "window_days": days,
        "best_3": best,
        "worst_3": worst,
    }
    return mask_pii_for_tier(payload, ctx.tier)


@router.get(
    "/quotes/search",
    summary="Full-text search over freeform comments",
    dependencies=[Depends(require_internal_key)],
)
async def search_quotes(
    q: str = Query(..., min_length=2),
    days: int = Query(90, ge=1, le=365),
    limit: int = Query(50, ge=1, le=500),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT feedback_uuid, specialist_id, specialist_name, request_id,
                       nps, needle_prick_experience, appearance,
                       feedback_comments, completed_at
                  FROM nps.response_live
                 WHERE has_comment = TRUE
                   AND completed_at >= NOW() - %s::interval
                   AND to_tsvector('english', feedback_comments) @@ plainto_tsquery('english', %s)
                 ORDER BY completed_at DESC
                 LIMIT %s
                """,
                (f"{days} days", q, limit),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint="/v1/quotes/search",
                method="GET",
                status_code=200,
                pii_revealed=(ctx.tier != "org_viewer"),
                notes=f"nps.quotes_search.read:q={q[:60]}",
            )
        conn.commit()
    payload = {"query": q, "days": days, "count": len(rows), "results": rows}
    return mask_pii_for_tier(payload, ctx.tier)


# pii-mask: not-applicable — aggregate counts only
@router.get(
    "/stats/by-date",
    summary="Daily counts + bad/painful/grooming/comment rates",
    dependencies=[Depends(require_internal_key)],
)
async def stats_by_date(
    days: int = Query(30, ge=1, le=180),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                  DATE(COALESCE(completed_at, source_created_at)) AS date,
                  COUNT(*) FILTER (
                    WHERE nps IS NOT NULL
                      AND completed_at >= NOW() - %s::interval
                  ) AS total,
                  COUNT(*) FILTER (
                    WHERE is_bad_nps AND nps IS NOT NULL
                      AND completed_at >= NOW() - %s::interval
                  ) AS bad_nps,
                  COUNT(*) FILTER (
                    WHERE is_painful
                      AND source_created_at >= NOW() - %s::interval
                  ) AS painful,
                  COUNT(*) FILTER (
                    WHERE is_grooming_fail
                      AND source_created_at >= NOW() - %s::interval
                  ) AS grooming_fail,
                  COUNT(*) FILTER (
                    WHERE has_comment
                      AND completed_at >= NOW() - %s::interval
                  ) AS with_comment,
                  ROUND(AVG(nps) FILTER (
                    WHERE nps IS NOT NULL
                      AND completed_at >= NOW() - %s::interval
                  )::numeric, 2) AS avg_nps
                FROM nps.response_live
                WHERE completed_at >= NOW() - %s::interval
                   OR source_created_at >= NOW() - %s::interval
                GROUP BY DATE(COALESCE(completed_at, source_created_at))
                ORDER BY date DESC
                """,
                (f"{days} days",) * 8,
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint="/v1/stats/by-date",
                method="GET",
                status_code=200,
                pii_revealed=False,  # aggregate-only — no per-row customer text
                notes=f"nps.stats_by_date.read:days={days}",
            )
        conn.commit()
    return {"days": days, "count": len(rows), "by_date": rows}


# pii-mask: not-applicable — aggregate counts only
@router.get(
    "/stats/by-specialist",
    summary="Per-FieldSpecialist NPS aggregates",
    dependencies=[Depends(require_internal_key)],
)
async def stats_by_specialist(
    days: int = Query(90, ge=1, le=365),
    limit: int = Query(50, ge=1, le=2000),
    order: str = Query("avg_nps_asc", description="avg_nps_asc | avg_nps_desc | count_desc"),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    order_by = {
        "avg_nps_asc": "avg_nps ASC NULLS LAST",
        "avg_nps_desc": "avg_nps DESC NULLS LAST",
        "count_desc": "total DESC",
    }.get(order, "avg_nps ASC NULLS LAST")
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT specialist_id, MAX(specialist_name) AS specialist_name,
                       COUNT(*) FILTER (
                         WHERE nps IS NOT NULL
                           AND completed_at >= NOW() - %s::interval
                       ) AS total,
                       COUNT(*) FILTER (
                         WHERE is_bad_nps AND nps IS NOT NULL
                           AND completed_at >= NOW() - %s::interval
                       ) AS bad_nps,
                       COUNT(*) FILTER (
                         WHERE is_painful
                           AND source_created_at >= NOW() - %s::interval
                       ) AS painful,
                       COUNT(*) FILTER (
                         WHERE has_comment
                           AND completed_at >= NOW() - %s::interval
                       ) AS with_comment,
                       ROUND(AVG(nps) FILTER (
                         WHERE nps IS NOT NULL
                           AND completed_at >= NOW() - %s::interval
                       )::numeric, 2) AS avg_nps
                FROM nps.response_live
                WHERE specialist_id IS NOT NULL
                  AND (
                    completed_at >= NOW() - %s::interval
                    OR source_created_at >= NOW() - %s::interval
                  )
                GROUP BY specialist_id
                HAVING COUNT(*) FILTER (
                         WHERE nps IS NOT NULL
                           AND completed_at >= NOW() - %s::interval
                       ) >= 5
                ORDER BY {order_by}
                LIMIT %s
                """,
                (f"{days} days",) * 8 + (limit,),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint="/v1/stats/by-specialist",
                method="GET",
                status_code=200,
                pii_revealed=False,  # aggregate-only — no per-row customer text
                notes=f"nps.stats_by_specialist.read:days={days}",
            )
        conn.commit()
    return {"days": days, "order": order, "count": len(rows), "by_specialist": rows}


@router.get(
    "/recent-bad",
    summary="Recent bad-NPS responses with comments",
    dependencies=[Depends(require_internal_key)],
)
async def recent_bad(
    days: int = Query(7, ge=1, le=90),
    limit: int = Query(50, ge=1, le=500),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {COLS} FROM nps.response_live
                 WHERE is_bad_nps = TRUE
                   AND has_comment = TRUE
                   AND completed_at >= NOW() - %s::interval
                 ORDER BY completed_at DESC
                 LIMIT %s
                """,
                (f"{days} days", limit),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            log_access(
                cur,
                ctx=ctx,
                service=_SERVICE,
                endpoint="/v1/recent-bad",
                method="GET",
                status_code=200,
                pii_revealed=(ctx.tier != "org_viewer"),
                notes=f"nps.recent_bad.read:days={days}",
            )
        conn.commit()
    payload = {"days": days, "count": len(rows), "responses": rows}
    return mask_pii_for_tier(payload, ctx.tier)
