-- 226_peer_percentile_null_honesty.sql
-- specialist.peer_percentile_30d — two defects against mig 034's OWN stated intent
-- (2026-09-01 audit):
--
-- 1. The 034 comment promises "NULL when no NPS responses → PERCENT_RANK=NULL
--    → 404 sentinel at API layer". PERCENT_RANK never returns NULL: with
--    NULLS FIRST, an FieldSpecialist with zero NPS responses ranked at 0.0 — the WORST
--    percentile — and inflated everyone else's rank. Absence rendered as the
--    worst value is the banned absence-as-zero class (C3). Now: null-NPS rows
--    get nps_pctile NULL; the non-null cohort ranks among itself.
-- 2. penalty_date window anchored on CURRENT_DATE (DB session = Etc/UTC in
--    prod) while penalty_date is an IST calendar date — the window was a day
--    behind for the 5.5h after midnight IST. Now anchored on the IST date.
--
-- DELIBERATELY UNCHANGED (their own earlier locks; 217 reconciliation is a
-- product call, tracked on the 217 audit matrix):
--   * 5-minute late-arrival grace (HLD-DETAILED §5.10 lock 2026-05-07 — a
--     different metric from spec 217's 15-min ontime_pct).
--   * roster-flag cohort (m.status='active'; cohort doctrine locked
--     2026-05-12) vs 217 R41/R42 drew-in-window.
--   * rolling_nps window on inserted_at — feedback_created_at is NULL on 73%
--     of scored rows (probed 2026-09-01), so it cannot carry the window yet.
--
-- Sole reader unchanged: /v1/specialist/{id}/peer-percentile.

DROP MATERIALIZED VIEW IF EXISTS specialist.peer_percentile_30d;

CREATE MATERIALIZED VIEW specialist.peer_percentile_30d AS
WITH per_specialist_metrics AS (
    SELECT
        m.specialist_id,
        m.city_code,
        (
            SELECT AVG(cq.nps::FLOAT)
            FROM nps.callback_queue cq
            WHERE cq.specialist_id = m.specialist_id
              AND cq.nps IS NOT NULL
              AND cq.inserted_at >= NOW() - INTERVAL '30 days'
        ) AS rolling_nps,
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
        (
            SELECT COUNT(*)
            FROM penalty.event p
            WHERE p.specialist_id = m.specialist_id
              AND p.is_active = TRUE
              AND p.penalty_date >= (now() AT TIME ZONE 'Asia/Kolkata')::date - INTERVAL '30 days'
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
    -- Absence is NULL, never the worst rank. Non-null cohort ranks among
    -- itself (the null-flag partition keys null rows into their own window,
    -- whose rank we discard).
    CASE WHEN pem.rolling_nps IS NULL THEN NULL
         ELSE PERCENT_RANK() OVER (
             PARTITION BY pem.city_code, (pem.rolling_nps IS NULL)
             ORDER BY pem.rolling_nps
         )
    END AS nps_pctile,
    PERCENT_RANK() OVER (PARTITION BY pem.city_code ORDER BY pem.late_arrivals_30d) AS late_pctile,
    PERCENT_RANK() OVER (PARTITION BY pem.city_code ORDER BY pem.penalty_events_30d) AS pen_pctile,
    COUNT(*) OVER (PARTITION BY pem.city_code) AS cohort_size,
    NOW() AS refreshed_at
FROM per_specialist_metrics pem;

CREATE UNIQUE INDEX IF NOT EXISTS idx_peer_pctile_30d_pk
    ON specialist.peer_percentile_30d(specialist_id);
CREATE INDEX IF NOT EXISTS idx_peer_pctile_30d_city
    ON specialist.peer_percentile_30d(city_code, cohort_size);

-- V-gate: rows with rolling_nps IS NULL have nps_pctile IS NULL (0 violations).
-- V-gate: COUNT(*) matches active undeleted city-coded specialist.master.

INSERT INTO migrations.applied(name) VALUES ('226_peer_percentile_null_honesty') ON CONFLICT DO NOTHING;
