-- 034_specialist_peer_percentile_30d.sql
-- specialist.peer_percentile_30d — last-30-day peer-rank materialized view.
--
-- Locked Mohan 2026-05-12: peer-percentile compute is INTERNAL to specialist-360-api.
-- Other services (case-page §10b, workbench, future leaderboard) consume via
--   GET /v1/specialist/{id}/peer-percentile
-- specialist-360-api owns the math; no Snowflake passthrough, no voc-orchestrator proxy.
--
-- Three metrics surfaced per HLD-DETAILED §5.10 lock 2026-05-07:
--   rolling_nps          — avg NPS score from nps.callback_queue.nps last 30d
--   late_arrivals_30d    — count(arrived_time > scheduled_at + 5min) last 30d
--   penalty_events_30d   — count(penalty.event) last 30d (active rows only)
--
-- Cohort: same city_code, active + undeleted FieldSpecialist. PERCENT_RANK by city.
-- Refresh: nightly 04:35 IST via REFRESH MATERIALIZED VIEW CONCURRENTLY
--   (unique index on specialist_id makes CONCURRENTLY valid).
--
-- Sole writer: future `refresh_mat_views` cron.
-- Sole reader: src/services/specialist_360_api/routes/specialist.py /v1/specialist/{id}/peer-percentile.
--
-- See docs/plans/specialist-360-service.md §11 (cohort doctrine — case-page vs full-page split).

DROP MATERIALIZED VIEW IF EXISTS specialist.peer_percentile_30d;

CREATE MATERIALIZED VIEW specialist.peer_percentile_30d AS
WITH per_specialist_metrics AS (
    SELECT
        m.specialist_id,
        m.city_code,
        -- Rolling NPS: average nps over last 30 days from callback_queue.
        -- NULL when no NPS responses (FieldSpecialist gets PERCENT_RANK=NULL → 404 sentinel handled at API layer).
        (
            SELECT AVG(cq.nps::FLOAT)
            FROM nps.callback_queue cq
            WHERE cq.specialist_id = m.specialist_id
              AND cq.nps IS NOT NULL
              AND cq.inserted_at >= NOW() - INTERVAL '30 days'
        ) AS rolling_nps,
        -- Late arrivals: scorecard rows where arrived > scheduled + 5min, completed only.
        (
            SELECT COUNT(*)
            FROM specialist.scorecard s
            WHERE s.specialist_id = m.specialist_id
              AND s.task_status = 3
              AND s.deleted_at_sf IS NULL
              AND s.arrived_time IS NOT NULL AND s.scheduled_at IS NOT NULL
              AND s.arrived_time > s.scheduled_at + INTERVAL '5 minutes'
              AND s.created_at_sf >= NOW() - INTERVAL '30 days'
        ) AS late_arrivals_30d,
        -- Penalty events: count from penalty.event, active rows only.
        (
            SELECT COUNT(*)
            FROM penalty.event p
            WHERE p.specialist_id = m.specialist_id
              AND p.is_active = TRUE
              AND p.penalty_date >= CURRENT_DATE - INTERVAL '30 days'
        ) AS penalty_events_30d
    FROM specialist.master m
    WHERE m.status = 'active'
      AND m.is_deleted = FALSE
      AND m.city_code IS NOT NULL
)
SELECT
    pem.specialist_id,
    pem.city_code,
    pem.rolling_nps,
    pem.late_arrivals_30d,
    pem.penalty_events_30d,
    -- Percentile rank within city cohort.
    -- nps: HIGHER is better → rank ascending (0.0 = lowest NPS, 1.0 = highest).
    PERCENT_RANK() OVER (PARTITION BY pem.city_code ORDER BY pem.rolling_nps NULLS FIRST) AS nps_pctile,
    -- late_arrivals: LOWER is better → rank DESCENDING then invert (1 - rank).
    -- Or equivalently rank ascending on negative count: PARTITION BY city ORDER BY late DESC.
    -- We use ASC ORDER on count means 0.0 = fewest late (best); flip semantics in API layer
    -- consistently with this comment.
    PERCENT_RANK() OVER (PARTITION BY pem.city_code ORDER BY pem.late_arrivals_30d) AS late_pctile,
    -- penalty_events: LOWER is better → same convention (0.0 = fewest penalties = best).
    PERCENT_RANK() OVER (PARTITION BY pem.city_code ORDER BY pem.penalty_events_30d) AS pen_pctile,
    -- Cohort size for context (sample size warning if < 10).
    COUNT(*) OVER (PARTITION BY pem.city_code) AS cohort_size,
    NOW() AS refreshed_at
FROM per_specialist_metrics pem;

-- UNIQUE INDEX required for REFRESH MATERIALIZED VIEW CONCURRENTLY.
CREATE UNIQUE INDEX IF NOT EXISTS idx_peer_pctile_30d_pk
    ON specialist.peer_percentile_30d(specialist_id);

-- Cohort index for ad-hoc city queries (e.g. hub leaderboard).
CREATE INDEX IF NOT EXISTS idx_peer_pctile_30d_city
    ON specialist.peer_percentile_30d(city_code, cohort_size);

-- V-gate: SELECT COUNT(*) FROM specialist.peer_percentile_30d
--   → matches COUNT(*) FROM specialist.master WHERE status='active' AND is_deleted=FALSE AND city_code IS NOT NULL.
-- V-gate: per-specialist query (SELECT * WHERE specialist_id=$1) < 50ms p95 (single-row PK lookup).
-- V-gate: cohort_size > 10 for ≥80% of rows (else "cohort too small" warning on UI).
-- G-guard: stale alarm — refreshed_at < now() - 26h → email-on-error.

INSERT INTO migrations.applied(name) VALUES ('034_specialist_peer_percentile_30d') ON CONFLICT DO NOTHING;
