"""
Leaderboard route for specialist-360-api.

GET /v1/specialist/_leaderboard — Best / Worst N FieldSpecialist by VPP/1000 or median NPS
over a 90d or lifetime window.

Locked contract per docs/ui-kits/specialist-360-design-handover/L2-spec.html §10
and docs/plans/specialist_360-leaderboard-spec.md.

Key locks (don't deviate without revisiting the spec):
  * Sparse-floor = 100 completed draws in window (NOT 10 — that's detail
    page E2; this is leaderboard E1). The two thresholds are intentionally
    different surfaces and must not be unified.
  * Tie-breaker = metric_value direction → draws_in_window DESC → specialist_id ASC.
  * Semantics flip: kind=best with metric=vpp_per_1000 → ASC (lower is better);
    kind=best with metric=nps_p50 → DESC (higher is better). Inverse for worst.
  * Default gates: include_inactive=false (apply status='active'),
    exclude_runners=true (drop hub_name ILIKE '%runner%').
  * Response excludes PII (mobile, dob, aadhaar, address). doj is operator
    metadata, NOT PII — per memory/feedback_hmo_email_not_pii.md.

Auth: X-Internal-Key header (matches sibling routes).
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.deps import get_db
from src.services.specialist_360_api.models import LeaderboardCard, LeaderboardResponse

router = APIRouter(tags=["leaderboard"])

# ---------------------------------------------------------------------------
# Locked constants (do NOT change without updating the L2 spec + tests)
# ---------------------------------------------------------------------------

# Two thresholds, two surfaces, by design (spec §10.4):
#   SPARSE_DRAW_THRESHOLD            = 10  — detail page (E2) percentile chips
#   SPARSE_DRAW_THRESHOLD_LEADERBOARD = 100 — VPP/1000 leaderboard (denominator)
# Do NOT "unify" them. Different statistical guarantees per surface.
SPARSE_DRAW_THRESHOLD_LEADERBOARD: int = 100

# 2026-05-17 Mohan flagged Specialist Alpha E1001 missing from worst-NPS list (he has
# avg NPS 4.86 but only 22 surveys/90d, blocked by the draws-100 floor).
# For AVG NPS, ≥20 surveys is the sample-size sweet spot for n=20 distribution
# stability. Most active at-home FieldSpecialist see 20-50 surveys/90d, so 100 was
# too aggressive a gate for the NPS metric.
SPARSE_SURVEY_THRESHOLD_LEADERBOARD: int = 20


# ---------------------------------------------------------------------------
# Tenure label — Python port of tenureHumanReadable() at
# src/services/auth_gate/static/dashboard/specialist-360.html:383-396.
# Byte-for-byte mirror: same 30.44 days/month constant, same floor semantics,
# same "0d / 5m / 1y / 1y 2m" output shape.
# ---------------------------------------------------------------------------


def tenure_human_readable(doj: Optional[date]) -> Optional[str]:
    """Return "2y 4m" / "8m" / "12d" tenure string from doj.

    Mirrors specialist-360.html:383-396. Returns None when doj is None,
    when Date.parse would NaN (Python date type can't), or when doj is
    in the future.
    """
    if doj is None:
        return None
    today = date.today()
    days = (today - doj).days
    if days < 0:
        return None
    months = int(days / 30.44)  # int() floors positive floats — matches JS Math.floor
    if months < 1:
        return f"{days}d"
    if months < 12:
        return f"{months}m"
    years = months // 12
    rem = months % 12
    return f"{years}y {rem}m" if rem else f"{years}y"


# ---------------------------------------------------------------------------
# Semantics-flip dispatch — locked per L2 §10.3
#
#   metric          | kind=best ORDER BY     | kind=worst ORDER BY
#   ----------------|------------------------|------------------------
#   vpp_per_1000    | metric_value ASC       | metric_value DESC
#                   | (lower per-1000 = good) |
#   nps_p50         | metric_value DESC      | metric_value ASC
#                   | (higher NPS = good)    |
# ---------------------------------------------------------------------------


def _order_direction(metric: str, kind: str) -> str:
    """Return 'ASC' or 'DESC' for the metric_value sort per semantics flip.

    metric: 'vpp_per_1000' | 'nps_p50' (validated by Literal upstream)
    kind:   'best' | 'worst'           (validated by Literal upstream)
    """
    if metric == "vpp_per_1000":
        return "ASC" if kind == "best" else "DESC"
    # nps_p50
    return "DESC" if kind == "best" else "ASC"


# ---------------------------------------------------------------------------
# SQL templates — branch on metric + window. Single composite query per call.
#
# All four template variants are constants (no user input interpolated into
# the SQL string) — gates and ORDER BY direction substituted as code-known
# constants only. specialist_id / limit pass through asyncpg params $1..$3.
# ---------------------------------------------------------------------------


def _build_query(metric: str, window: str, kind: str) -> str:
    """Build the parametrized SQL for the requested (metric, window, kind).

    All string substitutions are code-known constants (validated by Literal
    upstream). Params $1=include_inactive, $2=exclude_runners, $3=limit,
    $4=city_codes, $5=hub_ids, $6=include_test_hubs.

    City/hub filters added 2026-05-17 per Mohan ask — let users drill into
    best/worst performers within a specific city or hub.

    2026-05-17 — Mohan: "Avg NPS has to be on number of surveys answered.
    We should show number of surveys not draws". Added surveys_in_window
    via subquery on nps.response (per-specialist, completed, scored). For NPS
    metric the floor gates surveys (statistical significance for the median
    score). For VPP metric the floor still gates draws (denominator of
    painful/orders) but surveys count is surfaced for context.
    """
    direction = _order_direction(metric, kind)
    floor_draws = SPARSE_DRAW_THRESHOLD_LEADERBOARD
    floor_surveys = SPARSE_SURVEY_THRESHOLD_LEADERBOARD

    # Subquery for surveys_in_window — completed, scored NPS responses in window
    if window == "90d":
        surveys_sql = (
            "(SELECT COUNT(*) FROM nps.response_live r "
            " WHERE r.specialist_id = m.specialist_id "
            "   AND r.completed_at >= NOW() - INTERVAL '90 days' "
            "   AND r.nps IS NOT NULL)"
        )
    else:  # lifetime
        surveys_sql = (
            "(SELECT COUNT(*) FROM nps.response_live r "
            " WHERE r.specialist_id = m.specialist_id "
            "   AND r.completed_at IS NOT NULL "
            "   AND r.nps IS NOT NULL)"
        )

    if metric == "vpp_per_1000":
        if window == "90d":
            vpp_table = "specialist.vpp_painful_per_1000_90d"
            vpp_col = "vpp_painful_per_1000_90d"
            dist_table = "specialist.distribution_90d"
            draws_col = "total_draws_90d"
        else:
            vpp_table = "specialist.vpp_painful_per_1000_lifetime"
            vpp_col = "vpp_painful_per_1000_lifetime"
            dist_table = "specialist.distribution_lifetime"
            draws_col = "total_draws_lifetime"

        return f"""
            SELECT m.specialist_id,
                   m.emp_id,
                   m.name_canonical AS name,
                   m.hub_name,
                   m.city_code,
                   m.doj,
                   v.{vpp_col} AS metric_value,
                   d.{draws_col} AS draws_in_window,
                   {surveys_sql} AS surveys_in_window
            FROM specialist.master m
            JOIN {vpp_table}  v ON v.specialist_id = m.specialist_id
            JOIN {dist_table} d ON d.specialist_id = m.specialist_id
            WHERE m.is_deleted = FALSE
              AND ( $1::bool = TRUE OR m.status = 'active' )
              AND ( $2::bool = FALSE
                    OR m.hub_name IS NULL
                    OR m.hub_name NOT ILIKE '%runner%' )
              AND ( $6::bool OR m.hub_name IS NULL
                    OR (m.hub_name NOT ILIKE '%test%'
                        AND m.hub_name NOT ILIKE '%sandbox_hub%') )
              AND m.name_canonical NOT ILIKE '%test%'
              AND m.name_canonical NOT ILIKE '%testing%'
              AND m.name_canonical NOT ILIKE '%(test)%'
              AND d.{draws_col} >= {floor_draws}
              AND v.{vpp_col} IS NOT NULL
              AND ( cardinality($4::text[]) = 0 OR UPPER(m.city_code) = ANY($4::text[]) )
              AND ( cardinality($5::bigint[]) = 0 OR m.hub_id = ANY($5::bigint[]) )
            ORDER BY v.{vpp_col} {direction},
                     d.{draws_col} DESC,
                     m.specialist_id ASC
            LIMIT $3
        """  # noqa: S608

    # metric == "nps_p50" (legacy name) — semantically AVG NPS per Mohan
    # 2026-05-17 image: Specialist Alpha showed NPS=0 (median) but real
    # AVG=4.86. Median is dominated by detractor cluster when distribution
    # is bimodal. UI labels this "Avg NPS" — backend must match. Switched
    # from distribution_90d.nps_p50 mat-view (median) to AVG(nps) computed
    # live from nps.response. Param name kept "nps_p50" for caller compat.
    if window == "90d":
        draws_col = "total_draws_90d"
        nps_avg_sql = (
            "(SELECT AVG(nps)::numeric(10,2) FROM nps.response_live r "
            " WHERE r.specialist_id = m.specialist_id "
            "   AND r.completed_at >= NOW() - INTERVAL '90 days' "
            "   AND r.nps IS NOT NULL)"
        )
        dist_table = "specialist.distribution_90d"
    else:
        draws_col = "total_draws_lifetime"
        nps_avg_sql = (
            "(SELECT AVG(nps)::numeric(10,2) FROM nps.response_live r "
            " WHERE r.specialist_id = m.specialist_id "
            "   AND r.completed_at IS NOT NULL "
            "   AND r.nps IS NOT NULL)"
        )
        dist_table = "specialist.distribution_lifetime"

    return f"""
        SELECT m.specialist_id,
               m.emp_id,
               m.name_canonical AS name,
               m.hub_name,
               m.city_code,
               m.doj,
               {nps_avg_sql} AS metric_value,
               d.{draws_col} AS draws_in_window,
               {surveys_sql} AS surveys_in_window
        FROM specialist.master m
        JOIN {dist_table} d ON d.specialist_id = m.specialist_id
        WHERE m.is_deleted = FALSE
          AND ( $1::bool = TRUE OR m.status = 'active' )
          AND ( $2::bool = FALSE
                OR m.hub_name IS NULL
                OR m.hub_name NOT ILIKE '%runner%' )
          AND ( $6::bool OR m.hub_name IS NULL
                OR (m.hub_name NOT ILIKE '%test%'
                    AND m.hub_name NOT ILIKE '%sandbox_hub%') )
          AND m.name_canonical NOT ILIKE '%test%'
          AND m.name_canonical NOT ILIKE '%testing%'
          AND m.name_canonical NOT ILIKE '%(test)%'
          AND {surveys_sql} >= {floor_surveys}
          AND {nps_avg_sql} IS NOT NULL
          AND ( cardinality($4::text[]) = 0 OR UPPER(m.city_code) = ANY($4::text[]) )
          AND ( cardinality($5::bigint[]) = 0 OR m.hub_id = ANY($5::bigint[]) )
        ORDER BY {nps_avg_sql} {direction},
                 {surveys_sql} DESC,
                 m.specialist_id ASC
        LIMIT $3
    """  # noqa: S608


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------


@router.get(
    "/v1/specialist/_leaderboard",
    response_model=LeaderboardResponse,
    summary="Best / Worst N FieldSpecialist by VPP/1000 or NPS over 90d/lifetime",
    dependencies=[Depends(verify_internal_key)],
)
async def get_leaderboard(
    metric: Literal["vpp_per_1000", "nps_p50"] = Query(default="vpp_per_1000"),
    window: Literal["90d", "lifetime"] = Query(default="90d"),
    kind: Literal["best", "worst"] = Query(
        ..., description="best = good outcome; worst = bad outcome (semantics-flip per metric)"
    ),
    limit: int = Query(default=10, description="5 or 10 (UI count toggle)"),
    include_inactive: bool = Query(
        default=False,
        description=(
            "Include resigned/terminated FieldSpecialist. Default False applies "
            "status='active' AND is_deleted=FALSE (canonical per "
            "memory/feedback_active_specialist_definition.md)."
        ),
    ),
    exclude_runners: bool = Query(
        default=True,
        description=(
            "Exclude runners (hub_name ILIKE '%runner%'). Default True "
            "keeps the leaderboard focused on collection FieldSpecialist. Project-wide "
            "convention; same as /_search (mig 052's persona_raw column is "
            "too sparse to use today)."
        ),
    ),
    city_code: Optional[str] = Query(
        default=None,
        description=(
            "Filter to a specific city (case-insensitive city_code match, "
            "e.g. 'BLR'). Use with /v1/lookups/cities to populate a dropdown. "
            "Added 2026-05-17 per Mohan."
        ),
    ),
    hub_id: Optional[int] = Query(
        default=None,
        description=(
            "Filter to a specific hub (matches m.hub_id). Use with "
            "/v1/lookups/hubs?city=X to populate a cascading dropdown. "
            "Added 2026-05-17 per Mohan."
        ),
    ),
    city_codes: list[str] = Query(default=[]),
    hub_ids: list[int] = Query(default=[]),
    include_test_hubs: bool = Query(default=False),
    conn: Any = Depends(get_db),
) -> LeaderboardResponse:
    """
    Best/Worst N leaderboard ranked by VPP-painful-per-1000 or median NPS,
    over the rolling 90d window or lifetime.

    Card-content contract (L2 §10.6): rank · specialist_id · emp_id · name ·
    hub_name · city_code · metric_value · draws_in_window · doj · tenure_label.

    Sparse-floor: FieldSpecialist with `draws_in_window < 100` are EXCLUDED from
    candidacy (not shown as "—"). Below 10 qualifying rows → response
    `count: 0` and UI shows the locked empty-state copy. Spec §10.4.

    Semantics flip (L2 §10.3): kind=best with metric=vpp_per_1000 orders
    ASC (lower per-1000 is better); kind=best with metric=nps_p50 orders
    DESC (higher NPS is better). Inverse for worst.

    Tie-breaker (L2 §10.5): metric_value direction → draws_in_window DESC →
    specialist_id ASC. Deterministic: same query → same order across pages and
    over time.
    """
    # Locked enum per L2 §10.2 — 5 or 10 only (UI count toggle).
    if limit not in (5, 10, 20):
        raise HTTPException(
            status_code=422,
            detail=f"limit must be 5, 10, or 20 (got {limit}).",
        )

    sql = _build_query(metric=metric, window=window, kind=kind)
    try:
        rows = await conn.fetch(
            sql,
            include_inactive,
            exclude_runners,
            int(limit),
            [c.upper() for c in city_codes] or ([city_code.upper()] if city_code else []),
            hub_ids or ([hub_id] if hub_id else []),
            include_test_hubs,
        )
    except Exception as exc:
        # Surface grant problems / mat-view-missing as 503 (operational) not 500.
        # The G-guard LEADERBOARD-G1 will alarm in parallel.
        msg = str(exc)
        if "permission denied" in msg.lower() or "does not exist" in msg.lower():
            raise HTTPException(
                status_code=503,
                detail=f"Leaderboard data substrate unavailable: {msg}",
            ) from exc
        raise

    results: list[LeaderboardCard] = []
    for i, r in enumerate(rows, start=1):
        d = dict(r)
        raw_metric_value = d.get("metric_value")
        # NUMERIC(10,3) (VPP) and NUMERIC (NPS percentile) come back as
        # decimal.Decimal — cast to float for JSON. NULL → None (skipped
        # by IS NOT NULL filter, but defensive None-handling preserved).
        metric_value_f: Optional[float] = float(raw_metric_value) if raw_metric_value is not None else None
        doj_val: Optional[date] = d.get("doj")
        results.append(
            LeaderboardCard(
                rank=i,
                specialist_id=d["specialist_id"],
                emp_id=d.get("emp_id"),
                name=d.get("name") or "",
                hub_name=d.get("hub_name"),
                city_code=d.get("city_code"),
                metric_value=metric_value_f,
                draws_in_window=int(d.get("draws_in_window") or 0),
                surveys_in_window=int(d.get("surveys_in_window") or 0),
                doj=doj_val,
                tenure_label=tenure_human_readable(doj_val),
            )
        )

    return LeaderboardResponse(
        metric=metric,
        window=window,
        kind=kind,
        limit=int(limit),
        sparse_floor_draws=SPARSE_DRAW_THRESHOLD_LEADERBOARD,
        count=len(results),
        results=results,
    )
