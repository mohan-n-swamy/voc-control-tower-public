"""hub_org_api routes — /v1/* read endpoints.

All /v1/* gated by X-Internal-Key.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from src.services.hub_org_api.deps import pg_conn, require_internal_key

router = APIRouter(prefix="/v1", tags=["hub_org"])


VALID_CHANNELS = {"at_home", "occ"}


def _row_to_dict(cur, row) -> dict[str, Any]:
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


# pii-mask: not-applicable — hub/org + FieldSpecialist reference data - employee/hub fields, not customer PII
@router.get("/hub/{hub_id}", summary="Get hub by id", dependencies=[Depends(require_internal_key)])
async def get_hub(hub_id: int) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT hub_id, hub_name, city_code, channel, occ_id, address, lat, lng,
                       hmo_specialist_id, is_active, created_at, updated_at, synced_at
                  FROM hub_org.hub WHERE hub_id = %s
                """,
                (hub_id,),
            )
            r = cur.fetchone()
            if not r:
                raise HTTPException(status_code=404, detail=f"hub_id {hub_id} not found")
            return _row_to_dict(cur, r)


# pii-mask: not-applicable — hub/org + FieldSpecialist reference data - employee/hub fields, not customer PII
@router.get(
    "/hub/{hub_id}/specialist", summary="Active specialist membership for hub", dependencies=[Depends(require_internal_key)]
)
async def hub_specialists(hub_id: int) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT hub_id, specialist_id, emp_id, name, status, is_rostered, is_hmo
                  FROM hub_org.hub_specialists WHERE hub_id = %s
                """,
                (hub_id,),
            )
            members = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"hub_id": hub_id, "count": len(members), "specialist": members}


# pii-mask: not-applicable — hub/org + FieldSpecialist reference data - employee/hub fields, not customer PII
@router.get("/hubs", summary="List hubs with filters", dependencies=[Depends(require_internal_key)])
async def list_hubs(
    city: Optional[str] = Query(None, description="city_code filter"),
    channel: Optional[str] = Query(None, description="at_home or occ"),
    active: bool = Query(True, description="filter is_active"),
    limit: int = Query(500, ge=1, le=2000),
) -> dict[str, Any]:
    if channel is not None and channel not in VALID_CHANNELS:
        raise HTTPException(status_code=400, detail=f"channel must be one of {sorted(VALID_CHANNELS)}")
    sql = """
        SELECT hub_id, hub_name, city_code, channel, occ_id, hmo_specialist_id, is_active, synced_at
          FROM hub_org.hub
         WHERE 1=1
    """
    params: list[Any] = []
    if city:
        sql += " AND city_code = %s"
        params.append(city.upper())
    if channel:
        sql += " AND channel = %s"
        params.append(channel)
    if active:
        sql += " AND is_active = TRUE"
    sql += " ORDER BY city_code, hub_id LIMIT %s"
    params.append(limit)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"count": len(rows), "hubs": rows}


# pii-mask: not-applicable — hub/org + FieldSpecialist reference data - employee/hub fields, not customer PII
@router.get(
    "/hubs/ranked", summary="Rank all hubs by aggregated quality metrics", dependencies=[Depends(require_internal_key)]
)
async def hubs_ranked(
    window: str = Query("90d", description="Time window: 30d | 90d | lifetime"),
    city: Optional[str] = Query(None, description="Optional city_code filter (e.g. BLR)"),
    min_specialists: int = Query(
        3, ge=0, description="Sparse-floor: hubs with fewer active FieldSpecialist are flagged is_sparse=true (still returned)"
    ),
    exclude_test: bool = Query(
        True,
        description="Drop hubs whose name matches test/demo/dummy/sandbox/trial patterns (17 such hubs as of 2026-05-19)",
    ),
    channel: Optional[str] = Query(
        "at_home", description="Channel filter: 'at_home' (default; excludes ServiceHub) | 'occ' | 'all'"
    ),
) -> dict[str, Any]:
    """All active hubs aggregated from atomic FieldSpecialist data, ranked.

    Metrics (each computed at hub level from atomic sources):
      - vpp_per_1k     · 1000 × FILTER(is_painful) / nps_count                          · lower=better, PRIMARY rank
      - nps_avg        · AVG(nps) over the window                                       · higher=better, secondary tiebreaker
      - mpp_per_1k     · 1000 × FILTER(is_multi_prick) / nps_count                      · lower=better
      - ontime_pct     · 100 × FILTER(arrival_delay_minutes <= 15) / arrivals_with_delay  · higher=better (% arrivals on time, 15-min grace)
      - grooming_total      · COUNT FILTER(is_grooming_fail) for members in hub in period   · lower=better (raw count)
      - grooming_per_member · grooming_total / active_specialist_count                          · lower=better (avg per member)
      - penalties_pmpm · penalty_count / active_specialist_count / months_in_window          · lower=better

    Default sort: vpp_per_1k ASC NULLS LAST, nps_avg DESC NULLS LAST, hub_name ASC.
    Sparse-floor: hubs with active_specialist_count < min_specialists are tagged is_sparse=true
    but still returned (frontend renders muted).

    Source-of-truth tables (canonical, atomic): nps.response · request_journey.journey
    · penalty.event · specialist.master · hub_org.hub. Mirrors composition_v2._nps_stats /
    _journey_stats patterns at hub-aggregation granularity (Mohan 2026-05-19).
    """
    # Resolve window → interval string + months_in_window denominator for PMPM.
    if window == "30d":
        interval_sql, months = "30 days", 1.0
    elif window == "90d":
        interval_sql, months = "90 days", 3.0
    elif window == "lifetime":
        # Use a wide enough interval to capture full history; PMPM normalised
        # by months_in_data computed live below.
        interval_sql, months = "20 years", None
    else:
        raise HTTPException(status_code=400, detail="window must be 30d | 90d | lifetime")

    params: list[Any] = []
    city_filter = ""
    if city:
        city_filter = "AND h.city_code = %s"
        params.append(city.upper())

    # Channel filter — at_home is the default "hubs only" view per Mohan
    # 2026-05-19. 'all' disables filtering. Any other unknown value falls
    # back to at_home (safest default).
    channel_filter = ""
    channel_resolved = (channel or "at_home").lower()
    if channel_resolved == "occ":
        channel_filter = "AND h.channel = 'occ'"
    elif channel_resolved == "all":
        channel_filter = ""
    else:
        channel_filter = "AND h.channel = 'at_home'"
        channel_resolved = "at_home"

    # Drop obvious test/demo hubs by name pattern. 17 such hubs as of
    # 2026-05-19. Caller can override with exclude_test=false for debug.
    # NOTE: `%` literals must be doubled for psycopg's % placeholder parser
    # (per feedback_psycopg_percent_escape.md).
    test_filter = ""
    if exclude_test:
        test_filter = (
            "AND h.hub_name NOT ILIKE '%%test%%' "
            "AND h.hub_name NOT ILIKE '%%demo%%' "
            "AND h.hub_name NOT ILIKE '%%dummy%%' "
            "AND h.hub_name NOT ILIKE '%%sandbox%%' "
            "AND h.hub_name NOT ILIKE '%%trial%%'"
        )

    # Build the aggregation SQL. Three CTEs (NPS · journey · penalty) joined to
    # hub_org.hub with active-FieldSpecialist count from specialist.master. months_in_data
    # for lifetime mode = MAX-MIN penalty_date months, falls back to 1.
    if months is None:
        months_sql = (
            "GREATEST(1.0, EXTRACT(YEAR FROM AGE(NOW(), COALESCE(MIN(p.penalty_date), NOW()))) * 12 "
            "+ EXTRACT(MONTH FROM AGE(NOW(), COALESCE(MIN(p.penalty_date), NOW()))))"
        )
    else:
        months_sql = f"{months}::numeric"

    # Per-1k denominator pivot 2026-05-19 (Mohan): VPP/MPP/grooming are
    # all "per 1000 ORDERS COMPLETED in the hub", not "per 1000 NPS responses".
    #   vpp_per_1k     = 1000 × SUM(painful_count)     / SUM(orders_completed)
    #   mpp_per_1k     = 1000 × SUM(multi_prick_count) / SUM(orders_completed)
    #   grooming_per_1k= 1000 × SUM(grooming_fail)     / SUM(orders_completed)
    # where SUM is over active FieldSpecialist in the hub.
    # Orders denominator comes from specialist.vpp_painful_per_1000_90d (precomputed
    # per-FieldSpecialist table refreshed by the VPP sync worker). For 30d / lifetime
    # windows we still use the _90d table for now — re-derivation for narrower /
    # wider windows is a follow-up if Mohan asks for them. NPS avg is the row-
    # level AVG of every nps.response row in the window (NOT avg-of-avg).
    sql = f"""
        WITH active_em AS (
          SELECT hub_id, COUNT(*) AS active_specialist_count
            FROM specialist.master
           WHERE status = 'active' AND is_deleted = false AND hub_id IS NOT NULL
           GROUP BY hub_id
        ),
        vpp_agg AS (
          SELECT m.hub_id,
                 SUM(v.painful_count_90d)::numeric    AS painful_count,
                 SUM(v.orders_completed_90d)::numeric AS orders_completed
            FROM specialist.vpp_painful_per_1000_90d v
            JOIN specialist.master m ON m.specialist_id = v.specialist_id
           WHERE m.status = 'active' AND m.is_deleted = false
           GROUP BY m.hub_id
        ),
        nps_agg AS (
          -- Per-metric gates (canonical WBR): nps_sample/avg window on
          -- completed_at + nps IS NOT NULL; multi-prick/grooming window on
          -- source_created_at with no nps gate (autosaved prick answers count).
          SELECT m.hub_id,
                 COUNT(*) FILTER (
                   WHERE r.nps IS NOT NULL
                     AND r.completed_at >= NOW() - INTERVAL '{interval_sql}'
                 ) AS nps_sample,
                 ROUND(AVG(r.nps) FILTER (
                   WHERE r.nps IS NOT NULL
                     AND r.completed_at >= NOW() - INTERVAL '{interval_sql}'
                 )::numeric, 2) AS nps_avg,
                 COUNT(*) FILTER (
                   WHERE r.is_multi_prick
                     AND r.source_created_at >= NOW() - INTERVAL '{interval_sql}'
                 ) AS multi_prick_count,
                 COUNT(*) FILTER (
                   WHERE r.is_grooming_fail
                     AND r.source_created_at >= NOW() - INTERVAL '{interval_sql}'
                 ) AS grooming_fail_count
            FROM nps.response_live r
            JOIN specialist.master m ON m.specialist_id = r.specialist_id
           WHERE m.status = 'active' AND m.is_deleted = false
             AND (
               (r.completed_at >= NOW() - INTERVAL '{interval_sql}' AND r.nps IS NOT NULL)
               OR r.source_created_at >= NOW() - INTERVAL '{interval_sql}'
             )
           GROUP BY m.hub_id
        ),
        journey_agg AS (
          SELECT m.hub_id,
                 COUNT(*) AS journey_count,
                 -- ontime_pct: percent of arrivals ON TIME within a 15-min grace
                 -- window of the slot. SUPERSEDES the 2026-05-19 <=0 definition
                 -- (which gave 82% vs the operational 96%+). 15-min = 96.4%
                 -- network (Mohan 2026-06-23, base-data: <=10→94.7/<=15→96.4/<=30→98.1).
                 -- Kept consistent with composition_v2 (FieldSpecialist-360). Higher = better.
                 CASE WHEN COUNT(j.arrival_delay_minutes) > 0
                      THEN ROUND(100.0 * COUNT(*) FILTER (WHERE j.arrival_delay_minutes <= 15)::numeric
                                          / GREATEST(COUNT(j.arrival_delay_minutes), 1), 2)
                      ELSE NULL END AS ontime_pct
            FROM request_journey.journey j
            JOIN specialist.master m ON m.specialist_id = j.specialist_id
           WHERE m.status = 'active' AND m.is_deleted = false
             AND j.created_at >= NOW() - INTERVAL '{interval_sql}'
           GROUP BY m.hub_id
        ),
        penalty_agg AS (
          SELECT m.hub_id,
                 COUNT(*) AS penalty_count,
                 {months_sql} AS months_in_window
            FROM penalty.event p
            JOIN specialist.master m ON m.specialist_id = p.specialist_id
           WHERE m.status = 'active' AND m.is_deleted = false
             AND p.is_active = true
             AND p.penalty_date >= (NOW() - INTERVAL '{interval_sql}')::date
           GROUP BY m.hub_id
        )
        SELECT
          h.hub_id,
          h.hub_name,
          h.city_code,
          h.channel,
          COALESCE(ae.active_specialist_count, 0) AS active_specialist_count,
          COALESCE(n.nps_sample, 0)            AS nps_sample,
          COALESCE(v.orders_completed, 0)::bigint AS orders_completed,
          n.nps_avg,
          CASE WHEN COALESCE(v.orders_completed, 0) > 0
               THEN ROUND(1000.0 * COALESCE(v.painful_count, 0) / v.orders_completed, 1)
               ELSE NULL END                   AS vpp_per_1k,
          CASE WHEN COALESCE(v.orders_completed, 0) > 0
               THEN ROUND(1000.0 * COALESCE(n.multi_prick_count, 0) / v.orders_completed, 1)
               ELSE NULL END                   AS mpp_per_1k,
          j.ontime_pct,
          COALESCE(n.grooming_fail_count, 0)::bigint AS grooming_total,
          CASE WHEN COALESCE(ae.active_specialist_count, 0) > 0
               THEN ROUND(COALESCE(n.grooming_fail_count, 0)::numeric / ae.active_specialist_count, 2)
               ELSE NULL END                   AS grooming_per_member,
          CASE WHEN COALESCE(ae.active_specialist_count, 0) > 0 AND COALESCE(pa.penalty_count, 0) > 0
               THEN ROUND(COALESCE(pa.penalty_count, 0)::numeric / ae.active_specialist_count / pa.months_in_window, 2)
               ELSE 0 END                      AS penalties_pmpm,
          (COALESCE(ae.active_specialist_count, 0) < %s) AS is_sparse
        FROM hub_org.hub h
        LEFT JOIN active_em ae   ON ae.hub_id = h.hub_id
        LEFT JOIN vpp_agg v      ON v.hub_id  = h.hub_id
        LEFT JOIN nps_agg n      ON n.hub_id  = h.hub_id
        LEFT JOIN journey_agg j  ON j.hub_id  = h.hub_id
        LEFT JOIN penalty_agg pa ON pa.hub_id = h.hub_id
        WHERE h.is_active = TRUE
          {city_filter}
          {channel_filter}
          {test_filter}
        ORDER BY
          (CASE WHEN n.nps_sample IS NULL OR n.nps_sample = 0 THEN 1 ELSE 0 END),
          vpp_per_1k ASC NULLS LAST,
          nps_avg DESC NULLS LAST,
          h.hub_name ASC
    """

    params_full = [min_specialists] + params
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params_full)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]

    # Coerce Decimal → float for JSON friendliness.
    for r in rows:
        for k in ("nps_avg", "vpp_per_1k", "mpp_per_1k", "ontime_pct", "grooming_per_member", "penalties_pmpm"):
            v = r.get(k)
            if v is not None and not isinstance(v, (int, float, bool)):
                r[k] = float(v)

    return {
        "window": window,
        "city_filter": city.upper() if city else None,
        "channel_filter": channel_resolved,
        "min_specialists_for_full_rank": min_specialists,
        "count": len(rows),
        "hubs": rows,
    }


# pii-mask: not-applicable — hub/org + FieldSpecialist reference data - employee/hub fields, not customer PII
@router.get(
    "/hubs/{hub_id}/members-ranked",
    summary="Hub detail — members + their key metrics",
    dependencies=[Depends(require_internal_key)],
)
async def hub_members_ranked(
    hub_id: int,
    window: str = Query("90d", description="Time window: 30d | 90d | lifetime"),
) -> dict[str, Any]:
    """Hub detail page — every active FieldSpecialist in the hub with their per-FieldSpecialist
    key metrics. Mohan 2026-05-19: "when I click the hub name I should see
    the hub members, the HMO, and their numbers of VPP, MPP, NPS, no of
    painful pricks in last 90 days".

    Returns:
      hub:    identity + city + channel + hmo flag + HMO FieldSpecialist resolved
              (id + name) if present.
      members: list of active FieldSpecialist with their raw counts and rates over
              the window. Ordered by painful_count DESC (worst-painful first),
              then by specialist_id ASC for deterministic ties.

    Per-FieldSpecialist metrics:
      - painful_count   · COUNT of painful pricks in window (from specialist.vpp_painful_per_1000_90d.painful_count_90d for 90d)
      - mpp_count       · COUNT FILTER(is_multi_prick) on nps.response
      - nps_avg         · AVG(nps) on nps.response in window
      - nps_sample      · COUNT(*) of NPS responses in window
      - orders_completed · SUM of orders_completed_90d (90d only for now)
      - vpp_per_1k      · 1000 × painful_count / orders_completed
      - is_hmo          · TRUE if this FieldSpecialist is the hub's HMO
    """
    if window != "90d":
        # Re-derive painful_count + orders_completed for non-90d windows
        # is a follow-up; for now lock to 90d (matches the precomputed table).
        raise HTTPException(
            status_code=400,
            detail=f"window must be '90d' for hub-detail (got '{window}'). " f"30d/lifetime support is a follow-up.",
        )

    with pg_conn() as conn:
        with conn.cursor() as cur:
            # Resolve hub identity + HMO FieldSpecialist name (if any).
            cur.execute(
                """
                SELECT h.hub_id, h.hub_name, h.city_code, h.channel,
                       h.is_active, h.hmo_specialist_id,
                       hmo.name_canonical AS hmo_name,
                       hmo.emp_id         AS hmo_emp_id
                  FROM hub_org.hub h
                  LEFT JOIN specialist.master hmo ON hmo.specialist_id = h.hmo_specialist_id
                 WHERE h.hub_id = %s
                """,
                (hub_id,),
            )
            hub_row = cur.fetchone()
            if not hub_row:
                raise HTTPException(status_code=404, detail=f"hub_id {hub_id} not found")
            hub = _row_to_dict(cur, hub_row)

            # Per-FieldSpecialist metrics for all active members of this hub.
            cur.execute(
                """
                SELECT
                    m.specialist_id,
                    m.emp_id,
                    m.name_canonical AS name,
                    m.status,
                    COALESCE(v.painful_count_90d, 0)::bigint    AS painful_count,
                    COALESCE(v.orders_completed_90d, 0)::bigint AS orders_completed,
                    COALESCE(n.nps_sample, 0)::bigint           AS nps_sample,
                    n.nps_avg,
                    COALESCE(n.multi_prick_count, 0)::bigint    AS mpp_count,
                    CASE WHEN COALESCE(v.orders_completed_90d, 0) > 0
                         THEN ROUND(1000.0 * COALESCE(v.painful_count_90d, 0) / v.orders_completed_90d, 1)
                         ELSE NULL END                          AS vpp_per_1k,
                    (m.specialist_id = %s) AS is_hmo
                  FROM specialist.master m
                  LEFT JOIN specialist.vpp_painful_per_1000_90d v ON v.specialist_id = m.specialist_id
                  LEFT JOIN (
                    -- Per-metric gates: NPS sample/avg completed_at+nps;
                    -- multi-prick source_created_at, no nps gate.
                    SELECT r.specialist_id,
                           COUNT(*) FILTER (
                             WHERE r.nps IS NOT NULL
                               AND r.completed_at >= NOW() - INTERVAL '90 days'
                           ) AS nps_sample,
                           ROUND(AVG(r.nps) FILTER (
                             WHERE r.nps IS NOT NULL
                               AND r.completed_at >= NOW() - INTERVAL '90 days'
                           )::numeric, 2) AS nps_avg,
                           COUNT(*) FILTER (
                             WHERE r.is_multi_prick
                               AND r.source_created_at >= NOW() - INTERVAL '90 days'
                           ) AS multi_prick_count
                      FROM nps.response_live r
                     WHERE (r.completed_at >= NOW() - INTERVAL '90 days' AND r.nps IS NOT NULL)
                        OR r.source_created_at >= NOW() - INTERVAL '90 days'
                     GROUP BY r.specialist_id
                  ) n ON n.specialist_id = m.specialist_id
                 WHERE m.hub_id = %s
                   AND m.status = 'active'
                   AND m.is_deleted = false
                 ORDER BY painful_count DESC, m.specialist_id ASC
                """,
                (hub.get("hmo_specialist_id"), hub_id),
            )
            members = [_row_to_dict(cur, r) for r in cur.fetchall()]

    # Decimal → float JSON coerce.
    for r in members:
        for k in ("nps_avg", "vpp_per_1k"):
            v = r.get(k)
            if v is not None and not isinstance(v, (int, float, bool)):
                r[k] = float(v)

    return {
        "hub": hub,
        "window": "90d",
        "member_count": len(members),
        "members": members,
    }


# pii-mask: not-applicable — hub/org + FieldSpecialist reference data - employee/hub fields, not customer PII
@router.get("/city/{city_code}", summary="City master row", dependencies=[Depends(require_internal_key)])
async def get_city(city_code: str) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT city_code, city_id_snowflake, city_name, parent_city, timezone,
                       is_active, created_at, updated_at, synced_at
                  FROM hub_org.city WHERE city_code = %s
                """,
                (city_code.upper(),),
            )
            r = cur.fetchone()
            if not r:
                raise HTTPException(status_code=404, detail=f"city_code {city_code} not found")
            return _row_to_dict(cur, r)


# pii-mask: not-applicable — hub/org + FieldSpecialist reference data - employee/hub fields, not customer PII
@router.get("/cities", summary="List cities", dependencies=[Depends(require_internal_key)])
async def list_cities(active: bool = Query(True)) -> dict[str, Any]:
    sql = """
        SELECT city_code, city_name, parent_city, timezone, is_active, synced_at
          FROM hub_org.city
    """
    if active:
        sql += " WHERE is_active = TRUE"
    sql += " ORDER BY city_code"
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"count": len(rows), "cities": rows}
