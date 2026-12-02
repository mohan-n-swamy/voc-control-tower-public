"""
CSV export route for specialist-360-api.

GET /v1/specialist/_export.csv — Export explicit selected or displayed-page IDs.
At most 50 IDs; geography and gates must still match. Never export the entire
matching directory. Rows retain the supplied ID order and text cells are
protected from spreadsheet formula interpretation.

Metrics surfaced per row:
  - collections (= completed scorecard draws in window)
  - VPP painful count + per/1000  (from specialist.vpp_painful_per_1000_* tables)
  - MP (multi-prick) count + per/1000  (from nps.response.is_multi_prick, mig 058)
  - NPS surveys count + AVG
  - voc_complaints count (linked via voc_complaints.case.specialist_id)

Window: 90d | lifetime (custom range covered by /v2/specialist/{id}/profile_range).
Sort key for kind=best|worst: vpp_per_1000 | nps_avg | mp_per_1000.

PII policy mirrors /_leaderboard: no mobile / dob / aadhaar / address. doj
is operator metadata (per memory/feedback_hmo_email_not_pii.md).

Auth: X-Internal-Key header (same as sibling routes).
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.deps import get_db
from src.services.specialist_360_api.routes.leaderboard import (
    SPARSE_DRAW_THRESHOLD_LEADERBOARD,
    SPARSE_SURVEY_THRESHOLD_LEADERBOARD,
    _order_direction,
    tenure_human_readable,
)
from src.services.specialist_360_api.routes.rows import _csv_cell

router = APIRouter(tags=["specialist"])

# Hard caps to prevent runaway exports
_MAX_LIMIT_ALL = 2000  # Legacy query limit; explicit IDs cap actual output at 50.
_MAX_LIMIT_RANKED = 200  # Legacy query limit; explicit IDs cap actual output at 50.


# ---------------------------------------------------------------------------
# SQL — single query, all metrics per medic via correlated subqueries
# ---------------------------------------------------------------------------


def _build_export_query(
    window: Literal["90d", "lifetime"],
    kind: Literal["best", "worst", "all"],
    sort_metric: Literal["vpp_per_1000", "nps_avg", "mp_per_1000"],
) -> str:
    """Build parametrized SQL for the export.

    Params: $1=include_inactive, $2=exclude_runners, $3=limit,
            $4=city_code (nullable), $5=hub_id (nullable),
            $6=apply_sparse_floor (bool — TRUE for best/worst, FALSE for all).

    All string substitutions are code-known constants (validated upstream).
    """
    # Window predicates — per-metric (canonical WBR):
    #   NPS metrics  → completed_at (+ nps IS NOT NULL at the metric site)
    #   multi-prick  → source_created_at, no nps gate (autosaved prick answers count)
    if window == "90d":
        window_pred_nps = "r.completed_at >= NOW() - INTERVAL '90 days'"
        window_pred_mpp = "r.source_created_at >= NOW() - INTERVAL '90 days'"
        window_pred_voc = "vc.received_at >= NOW() - INTERVAL '90 days'"
        vpp_table = "specialist.vpp_painful_per_1000_90d"
        vpp_col = "vpp_painful_per_1000_90d"
        vpp_painful_count_col = "painful_count_90d"
        vpp_orders_col = "orders_completed_90d"
        dist_table = "specialist.distribution_90d"
        draws_col = "total_draws_90d"
    else:  # lifetime
        # Lifetime: no time gate on scorecard (still task_status=3, not deleted)
        window_pred_nps = "r.completed_at IS NOT NULL"
        window_pred_mpp = "r.source_created_at IS NOT NULL"
        window_pred_voc = "TRUE"
        vpp_table = "specialist.vpp_painful_per_1000_lifetime"
        vpp_col = "vpp_painful_per_1000_lifetime"
        vpp_painful_count_col = "painful_count_lifetime"
        vpp_orders_col = "orders_completed_lifetime"
        dist_table = "specialist.distribution_lifetime"
        draws_col = "total_draws_lifetime"

    # MP per/1000 = COUNT(is_multi_prick=TRUE) / total_draws * 1000.
    # Denominator = orders_completed_{window} from vpp table (same as VPP
    # denominator → internally consistent VPP-vs-MP comparison).
    # Window on source_created_at (survey CREATED_AT) — no nps gate.
    mp_sql = (
        f"(SELECT COUNT(*) FROM nps.response_live r "
        f"  WHERE r.specialist_id = m.specialist_id "
        f"    AND r.is_multi_prick IS TRUE "
        f"    AND {window_pred_mpp})"
    )

    # NPS — AVG over completed, scored responses in window
    nps_avg_sql = (
        f"(SELECT AVG(nps)::numeric(10,2) FROM nps.response_live r "
        f"  WHERE r.specialist_id = m.specialist_id "
        f"    AND r.nps IS NOT NULL "
        f"    AND {window_pred_nps})"
    )
    nps_count_sql = (
        f"(SELECT COUNT(*) FROM nps.response_live r "
        f"  WHERE r.specialist_id = m.specialist_id "
        f"    AND r.nps IS NOT NULL "
        f"    AND {window_pred_nps})"
    )

    # voc_complaints count — specialist_id is a direct column on voc_complaints.case
    voc_count_sql = (
        f"(SELECT COUNT(*) FROM voc_complaints.case vc   WHERE vc.specialist_id = m.specialist_id     AND {window_pred_voc})"
    )

    # ORDER BY direction (for best/worst). For 'all' kind we order by name.
    if kind == "all":
        order_clause = "ORDER BY m.city_code ASC, m.name_canonical ASC"
    else:
        if sort_metric == "vpp_per_1000":
            direction = _order_direction("vpp_per_1000", kind)
            order_clause = f"ORDER BY v.{vpp_col} {direction} NULLS LAST, d.{draws_col} DESC, m.specialist_id ASC"
        elif sort_metric == "mp_per_1000":
            # MP is a quality regress (more multi-prick = worse), same direction
            # semantics as VPP.
            direction = _order_direction("vpp_per_1000", kind)
            order_clause = (
                f"ORDER BY (CASE WHEN v.{vpp_orders_col} > 0 "
                f"  THEN ({mp_sql})::numeric / v.{vpp_orders_col} * 1000 "
                f"  ELSE NULL END) {direction} NULLS LAST, "
                f"d.{draws_col} DESC, m.specialist_id ASC"
            )
        else:  # nps_avg — higher is better
            direction = _order_direction("nps_p50", kind)
            order_clause = f"ORDER BY ({nps_avg_sql}) {direction} NULLS LAST, ({nps_count_sql}) DESC, m.specialist_id ASC"

    # Sparse-floor: applied to best/worst (statistical-significance gate).
    # For kind=all, $6 is FALSE so the gate is bypassed (download "everyone").
    sparse_clause = (
        f"AND ( $6::bool = FALSE "
        f"      OR (d.{draws_col} >= {SPARSE_DRAW_THRESHOLD_LEADERBOARD} "
        f"          AND {nps_count_sql} >= {SPARSE_SURVEY_THRESHOLD_LEADERBOARD}) )"
    )

    return f"""
        SELECT m.specialist_id,
               m.emp_id,
               m.name_canonical AS name,
               m.hub_name,
               m.city_code,
               m.doj,
               m.status,
               COALESCE(d.{draws_col}, 0) AS collections,
               COALESCE(v.{vpp_painful_count_col}, 0) AS vpp_painful_count,
               v.{vpp_col} AS vpp_per_1000,
               {mp_sql} AS mp_count,
               CASE WHEN v.{vpp_orders_col} > 0
                    THEN ROUND(({mp_sql})::numeric / v.{vpp_orders_col} * 1000, 1)
                    ELSE NULL
               END AS mp_per_1000,
               {nps_count_sql} AS nps_surveys,
               {nps_avg_sql} AS nps_avg,
               {voc_count_sql} AS voc_complaints_count
        FROM specialist.master m
        LEFT JOIN {vpp_table}  v ON v.specialist_id = m.specialist_id
        LEFT JOIN {dist_table} d ON d.specialist_id = m.specialist_id
        WHERE m.is_deleted = FALSE
          AND ( $1::bool = TRUE OR m.status = 'active' )
          AND ( $2::bool = FALSE
                OR m.hub_name IS NULL
                OR m.hub_name NOT ILIKE '%runner%' )
          AND ( $7::bool OR m.hub_name IS NULL
                OR (m.hub_name NOT ILIKE '%test%'
                    AND m.hub_name NOT ILIKE '%sandbox_hub%') )
          AND m.name_canonical NOT ILIKE '%test%'
          AND m.name_canonical NOT ILIKE '%testing%'
          AND m.name_canonical NOT ILIKE '%(test)%'
          AND ( cardinality($4::text[]) = 0 OR UPPER(m.city_code) = ANY($4::text[]) )
          AND ( cardinality($5::bigint[]) = 0 OR m.hub_id = ANY($5::bigint[]) )
          AND m.specialist_id = ANY($8::bigint[])
          {sparse_clause}
        {order_clause}
        LIMIT $3
    """  # noqa: S608


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------

_CSV_HEADER = [
    "specialist_id",
    "emp_id",
    "name",
    "hub_name",
    "city_code",
    "doj",
    "tenure_label",
    "status",
    "collections",
    "vpp_painful_count",
    "vpp_per_1000",
    "mp_count",
    "mp_per_1000",
    "nps_surveys",
    "nps_avg",
    "voc_complaints_count",
]


@router.get(
    "/v1/specialist/_export.csv",
    summary="CSV export of explicit displayed or selected FieldSpecialist IDs",
    dependencies=[Depends(verify_internal_key)],
)
async def export_medic_details_csv(
    kind: Literal["best", "worst", "all"] = Query(
        default="all",
        description=(
            "best = top performers (ascending VPP / descending NPS — quality-good); "
            "worst = bottom performers; "
            "all = supplied IDs matching filters, without the ranking sparse floor."
        ),
    ),
    metric: Literal["vpp_per_1000", "nps_avg", "mp_per_1000"] = Query(
        default="vpp_per_1000",
        description="Sort key when kind=best|worst. Ignored when kind=all (orders by city, name).",
    ),
    window: Literal["90d", "lifetime"] = Query(default="90d"),
    limit: int = Query(
        default=50,
        ge=1,
        description="Legacy query cap; mandatory specialist_ids always bounds output to at most 50 rows.",
    ),
    city_code: Optional[str] = Query(
        default=None,
        description="Filter to one city (case-insensitive). Use /v1/lookups/cities to populate.",
    ),
    hub_id: Optional[int] = Query(
        default=None,
        description="Filter to one hub. Use /v1/lookups/hubs?city=X for cascading dropdown.",
    ),
    include_inactive: bool = Query(default=False),
    exclude_runners: bool = Query(default=True),
    specialist_ids: list[int] = Query(..., min_length=1, max_length=50),
    city_codes: list[str] = Query(default=[]),
    hub_ids: list[int] = Query(default=[]),
    include_test_hubs: bool = Query(default=False),
    conn: Any = Depends(get_db),
) -> StreamingResponse:
    """
    Stream a CSV of medic details. Single request, server-built — opens in
    Excel / Numbers / Google Sheets directly.

    Filename hint: `specialist_<city>_<kind>_<YYYY-MM-DD>.csv` set via
    Content-Disposition. Browser save-as picks it up.

    Sparse-floor (100 draws + 20 surveys) applied for best/worst so the
    leaderboard is not dominated by low-volume medics. For kind=all the
    floor is bypassed for supplied IDs, permitting current-page search exports.
    """
    # Explicit IDs are mandatory and capped at 50; legacy kind limits cannot expand that set.
    # Cap limit by kind. best/worst → ≤200; all → ≤2000.
    max_for_kind = _MAX_LIMIT_ALL if kind == "all" else _MAX_LIMIT_RANKED
    if limit > max_for_kind:
        raise HTTPException(
            status_code=422,
            detail=f"limit={limit} too large for kind={kind} (max {max_for_kind}).",
        )

    apply_sparse_floor = kind != "all"

    sql = _build_export_query(window=window, kind=kind, sort_metric=metric)
    try:
        rows = await conn.fetch(
            sql,
            include_inactive,
            exclude_runners,
            int(limit),
            [c.upper() for c in city_codes] or ([city_code.upper()] if city_code else []),
            hub_ids or ([hub_id] if hub_id else []),
            apply_sparse_floor,
            include_test_hubs,
            specialist_ids,
        )
    except Exception as exc:
        msg = str(exc)
        if "permission denied" in msg.lower() or "does not exist" in msg.lower():
            raise HTTPException(
                status_code=503,
                detail=f"Export substrate unavailable: {msg}",
            ) from exc
        raise

    if set(specialist_ids) != {r["specialist_id"] for r in rows}:
        raise HTTPException(422, "Selected rows no longer match these filters; refresh before exporting.")
    order = {eid: i for i, eid in enumerate(specialist_ids)}
    rows = sorted(rows, key=lambda r: order[r["specialist_id"]])

    # Build CSV in memory for at most 50 explicit IDs.
    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_MINIMAL)
    writer.writerow(_CSV_HEADER)

    for r in rows:
        d = dict(r)
        doj_val: Optional[date] = d.get("doj")
        writer.writerow(
            [
                _csv_cell(cell)
                for cell in [
                    d.get("specialist_id"),
                    d.get("emp_id") or "",
                    d.get("name") or "",
                    d.get("hub_name") or "",
                    d.get("city_code") or "",
                    doj_val.isoformat() if doj_val else "",
                    tenure_human_readable(doj_val) or "",
                    d.get("status") or "",
                    d.get("collections") or 0,
                    d.get("vpp_painful_count") or 0,
                    _num_or_blank(d.get("vpp_per_1000")),
                    d.get("mp_count") or 0,
                    _num_or_blank(d.get("mp_per_1000")),
                    d.get("nps_surveys") or 0,
                    _num_or_blank(d.get("nps_avg")),
                    d.get("voc_complaints_count") or 0,
                ]
            ]
        )

    csv_text = buf.getvalue()
    buf.close()

    # Filename: specialist_<city>_<kind>_<YYYY-MM-DD>.csv (or _all_ if no city)
    city_tag = (city_code or "all").lower()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    filename = f"specialist_{city_tag}_{kind}_{window}_{today}.csv"

    return StreamingResponse(
        iter([csv_text]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Row-Count": str(len(rows)),
            "Cache-Control": "no-store",
        },
    )


def _num_or_blank(v: Any) -> str:
    """Format Decimal/float as plain string; blank for None."""
    if v is None:
        return ""
    try:
        return str(float(v))
    except (TypeError, ValueError):
        return ""
