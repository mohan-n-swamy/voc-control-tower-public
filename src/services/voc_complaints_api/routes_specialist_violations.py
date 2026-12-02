"""GET /v1/voc/case/{id}/specialist-violations — FieldSpecialist violation buckets, last 90d IST.

Resolves the specialist_id carried on a VOC case row and returns five 90-day
violation buckets for that FieldSpecialist, each SAVEPOINT-wrapped so one bucket's
permission-miss degrades to {"count": None, "error": "unavailable"} rather
than 500-ing the whole response (degraded-panel pattern from M26).

Probe (db/schema-snapshot.txt, 2026-07-13 build):
  nps.response            — is_painful, is_grooming_fail, specialist_id, completed_at  ✓
  voc_complaints.case     — specialist_id, received_at, voc_category, voc_subcategory  ✓
  workbench.case_violation — queue_id (join key)                                    ✓
  workbench.capa_ticket    — queue_id, specialist_id, issued_at                         ✓
  penalty.event           — specialist_id ✓, created_at ✗ (canonical time col is
                            penalty_date / inserted_at). Per CR8 STOP: missing bucket
                            source column → HALT that bucket to degraded-with-error,
                            never invent a column. 1 bucket unsourcable (<2), so the
                            component proceeds; the `penalties` bucket is wired to
                            always emit the degraded-with-error shape and never
                            executes a `created_at` query.

Bucket labels carry the proxy caveat verbatim where required.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, Path

from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.shared.auth_gate import AccessContext, log_access

router = APIRouter(prefix="/v1/voc", tags=["voc_complaints_specialist_violations"])
logger = logging.getLogger("voc-complaints-api.specialist-violations")

_SERVICE = "voc-complaints-api"

_WINDOW_DAYS = 90

# Probe-verified column notes (see module docstring). The penalties bucket's
# spec-named column `penalty.event.created_at` does NOT exist in the live
# schema (canonical time axis is penalty_date). Per CR8 STOP we never invent a
# column; this bucket is HALTed to degraded-with-error.
_PENALTIES_BUCKET_UNSOURCABLE = True

# Verbatim proxy caveat required by CR8 CODE block.
_VPP_PAINFUL_LABEL = "Painful collections (VPP proxy — no hematoma column exists)"


def _emit_access_log(
    *,
    ctx: AccessContext,
    endpoint: str,
    notes: str,
    voc_case_id: int,
    status_code: int = 200,
) -> None:
    """Sync helper — write to BOTH audit sinks, then commit once.

    Mirrors routes_call_attempts._emit_access_log. Sink 1: rbac.access_log
    (M24 via log_access). Sink 2: audit.pii_access (M18 via audit.log_reveal
    SECURITY DEFINER). Both sinks get a row regardless of tier. Failure is
    best-effort: log + swallow so the audit insert never blocks the response.
    """
    pii_revealed = ctx.tier != "org_viewer"
    reason = f"specialist-violations read: case={voc_case_id} tier={ctx.tier}" + (
        " (pii_masked)" if not pii_revealed else ""
    )
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Sink 1 — rbac.access_log (M24)
                log_access(
                    cur,
                    ctx=ctx,
                    service=_SERVICE,
                    endpoint=endpoint,
                    method="GET",
                    status_code=status_code,
                    pii_revealed=pii_revealed,
                    notes=notes,
                )
                # Sink 2 — audit.pii_access (M18, canonical PII audit).
                cur.execute(
                    """
                    SELECT audit.log_reveal(
                        %s, %s, %s,
                        NULL, NULL, NULL,
                        %s, NULL, %s
                    )
                    """,
                    (
                        "specialist_id",  # p_field
                        ctx.email,  # p_accessor
                        ctx.tier,  # p_accessor_role
                        f"voc_case_id:{voc_case_id}",  # p_request_id_context
                        reason,  # p_reason
                    ),
                )
            conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "access_log_insert_failed",
            extra={"endpoint": endpoint, "error": str(e)[:200]},
        )


def _iso(value: Any) -> Any:
    """Normalise date/datetime to ISO 8601 for JSON; pass through everything else."""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _degraded(reason: str = "unavailable") -> dict[str, Any]:
    """Degraded-panel bucket shape (M26). count=None signals the panel to grey out."""
    return {"count": None, "items": [], "error": reason}


def _bucket_result(
    cur,
    *,
    date_column: str,
    label: str | None = None,
    label_column: str | None = None,
    fallback_label: str | None = None,
    ref_column: str,
) -> dict[str, Any]:
    """Convert a bucket query into total count + at most ten newest items."""
    cols = [d.name for d in cur.description]
    rows = [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]
    total = int(rows[0]["total_count"]) if rows else 0
    return {
        "count": total,
        "items": [
            {
                "date": _iso(row.get(date_column)),
                "label": label or row.get(label_column or "") or fallback_label,
                "ref": row.get(ref_column),
            }
            for row in rows
        ],
    }


def _window_clause() -> str:
    """90-day IST window cutoff as SQL. IST = Asia/Kolkata (spec CR8 CODE step 2)."""
    return "(NOW() AT TIME ZONE 'Asia/Kolkata')::date - INTERVAL '90 days'"


def _resolve_specialist_id(voc_case_id: int, conn) -> Optional[int]:
    """Step 1 — resolve specialist_id from the case row. Returns None when NULL."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT specialist_id FROM voc_complaints.case WHERE voc_case_id = %s",
            (voc_case_id,),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return row[0]


def _bucket_sop(cur, specialist_id: int) -> dict[str, Any]:
    """SOP violations: workbench.case_violation JOIN workbench.capa_ticket USING (queue_id).

    Probe verified queue_id exists on both tables; capa_ticket carries the
    specialist_id filter + issued_at window. Spec CR8 primary path (fallback to
    penalty.event not needed — primary is sourceable).
    """
    win = _window_clause()
    cur.execute(
        f"""
        SELECT cv.created_at, cv.coc_violation_id, ct.capa_id,
               COUNT(*) OVER() AS total_count
        FROM workbench.case_violation cv
        JOIN workbench.capa_ticket ct USING (queue_id)
        WHERE ct.specialist_id = %s
          AND cv.created_at >= {win}
        ORDER BY cv.created_at DESC NULLS LAST
        LIMIT 10
        """,
        (specialist_id,),
    )
    return _bucket_result(
        cur,
        date_column="created_at",
        label_column="coc_violation_id",
        ref_column="capa_id",
    )


def _bucket_vpp_painful_proxy(cur, specialist_id: int) -> dict[str, Any]:
    """Painful collections — nps.response WHERE is_painful (VPP proxy caveat).

    Window + order on source_created_at (survey CREATED_AT); no nps gate —
    autosaved prick answers are real pain data (canonical WBR doctrine).
    """
    win = _window_clause()
    cur.execute(
        f"""
        SELECT source_created_at, request_id, COUNT(*) OVER() AS total_count
        FROM nps.response_live
        WHERE specialist_id = %s
          AND is_painful
          AND source_created_at >= {win}
        ORDER BY source_created_at DESC NULLS LAST
        LIMIT 10
        """,
        (specialist_id,),
    )
    return _bucket_result(
        cur,
        date_column="source_created_at",
        label=_VPP_PAINFUL_LABEL,
        ref_column="request_id",
    )


def _bucket_mpp_grooming(cur, specialist_id: int) -> dict[str, Any]:
    """Grooming fails — nps.response WHERE is_grooming_fail."""
    win = _window_clause()
    cur.execute(
        f"""
        SELECT completed_at, request_id, COUNT(*) OVER() AS total_count
        FROM nps.response_live
        WHERE specialist_id = %s
          AND is_grooming_fail
          AND completed_at >= {win}
        ORDER BY completed_at DESC NULLS LAST
        LIMIT 10
        """,
        (specialist_id,),
    )
    return _bucket_result(
        cur,
        date_column="completed_at",
        label="Grooming fail",
        ref_column="request_id",
    )


def _bucket_bad_behaviour(cur, specialist_id: int) -> dict[str, Any]:
    """Bad-behaviour complaints — voc_complaints.case category/subcategory ILIKE match."""
    win = _window_clause()
    cur.execute(
        f"""
        SELECT received_at, voc_case_id, voc_subcategory,
               COUNT(*) OVER() AS total_count
        FROM voc_complaints.case
        WHERE specialist_id = %s
          AND received_at >= {win}
          AND (
              voc_category ILIKE '%behav%'
              OR voc_subcategory ILIKE '%rude%'
              OR voc_subcategory ILIKE '%behav%'
          )
        ORDER BY received_at DESC NULLS LAST
        LIMIT 10
        """,
        (specialist_id,),
    )
    return _bucket_result(
        cur,
        date_column="received_at",
        label_column="voc_subcategory",
        fallback_label="Bad behaviour",
        ref_column="voc_case_id",
    )


def _bucket_penalties(cur, specialist_id: int) -> dict[str, Any]:  # noqa: ARG001
    """Penalties — HALTed to degraded-with-error.

    Spec CR8 names `penalty.event.created_at`; the probe shows that column
    does NOT exist (canonical time axis is penalty_date / inserted_at). Per
    CR8 STOP: never invent a column → this bucket always degrades. The
    spec-named SQL is intentionally NOT executed.
    """
    return _degraded("unavailable")


# Each entry: (bucket key, resolver). Order matches CR8 CODE block.
_BUCKETS: tuple[tuple[str, Any], ...] = (
    ("sop", _bucket_sop),
    ("vpp_painful_proxy", _bucket_vpp_painful_proxy),
    ("mpp_grooming", _bucket_mpp_grooming),
    ("bad_behaviour", _bucket_bad_behaviour),
    ("penalties", _bucket_penalties),
)


def _fetch_specialist_violations(voc_case_id: int) -> dict[str, Any]:
    """Resolve specialist_id + run all five buckets. Each bucket is SAVEPOINT-wrapped
    so a permission-miss degrades just that bucket (M26 degraded-panel pattern).

    Returns the full response payload (minus access-log side effects).
    """
    with pg_conn() as conn:
        specialist_id = _resolve_specialist_id(voc_case_id, conn)
        if specialist_id is None:
            # Step 1: NULL specialist_id → 200 with null buckets.
            return {"specialist_id": None, "window_days": _WINDOW_DAYS, "buckets": None}

        buckets: dict[str, Any] = {}
        for key, resolver in _BUCKETS:
            # The penalties bucket is unsourcable (probe) → degrade without
            # touching the DB. Checked here so SAVEPOINT logic below stays
            # uniform for the sourceable buckets.
            if key == "penalties" and _PENALTIES_BUCKET_UNSOURCABLE:
                buckets[key] = resolver(None, None)  # type: ignore[arg-type]
                continue
            try:
                # SAVEPOINT-wrapped: a permission-miss (42501 etc.) rolls back
                # to the savepoint and degrades only this bucket.
                with conn.cursor() as cur:
                    cur.execute("SAVEPOINT bucket_" + key)
                    try:
                        buckets[key] = resolver(cur, specialist_id)
                        cur.execute("RELEASE SAVEPOINT bucket_" + key)
                    except Exception:
                        cur.execute("ROLLBACK TO SAVEPOINT bucket_" + key)
                        raise
            except Exception as e:  # noqa: BLE001
                logger.warning(
                    "specialist_violations_bucket_degraded",
                    extra={"bucket": key, "voc_case_id": voc_case_id, "error": str(e)[:200]},
                )
                buckets[key] = _degraded("unavailable")
    return {"specialist_id": specialist_id, "window_days": _WINDOW_DAYS, "buckets": buckets}


# pii-mask: not-applicable — aggregate counts and internal FieldSpecialist/reference identifiers only
@router.get(
    "/case/{voc_case_id}/specialist-violations",
    summary="FieldSpecialist violation buckets, last 90d IST",
    dependencies=[Depends(require_internal_key)],
)
def specialist_violations(
    voc_case_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    # _fetch_specialist_violations is synchronous (sync psycopg pool); run inline
    # — mirrors the sync def handlers in routes_golden_flow.
    payload = _fetch_specialist_violations(voc_case_id)
    logger.info(
        "specialist_violations_fetched",
        extra={
            "voc_case_id": voc_case_id,
            "specialist_id": payload.get("specialist_id"),
            "buckets_present": payload.get("buckets") is not None,
        },
    )
    _emit_access_log(
        ctx=ctx,
        endpoint=f"/v1/voc/case/{voc_case_id}/specialist-violations",
        notes=f"specialist.violations:{voc_case_id}",
        voc_case_id=voc_case_id,
    )
    return payload


__all__ = ["specialist_violations", "router"]
