-- 029_specialist_360_schema.sql
-- specialist-360-service (port :8004) schema deltas — own-distribution mat views,
-- b2c demographics mirror, pediatric/geriatric segment mat views, training events,
-- LLM-picked feedback quotes, PII access audit trail, and hot-path profile cache.
--
-- Sole writers per table:
--   specialist.distribution_90d / _lifetime / _segment_* : future `refresh_mat_views` cron (nightly 04:30 IST)
--   orders.b2c_demographics                          : future `orders_sync` worker (nightly 04:00 IST)
--   training.event                                   : future `mple_sync` worker (nightly 05:00 IST)
--   specialist.feedback_pick                             : future `feedback_pick_worker` (nightly Haiku batch)
--   audit.pii_access                                 : future `specialist-360-api` service (per-reveal write)
--   specialist.profile_cache                             : future `profile_cache_refresh` cron (nightly 04:45 IST)
--
-- Grants: NOT written here — separate migration (orchestrator will add specialist_360_api role).
-- See docs/plans/specialist-360-service.md §4.1–§4.6 for design rationale.
--
-- Type alignment (verified against 002_specialist_schema.sql):
--   specialist_id  = BIGINT (002 line 12, PK of specialist.master)
--   request_id = TEXT   (002 line 117, PK component of specialist.scorecard)
--   All timestamps = TIMESTAMPTZ (IST-aware)

-- ============================================================
-- pg_trgm extension (idempotent guard — may already exist from 001)
-- Used by: search trigram index on name_canonical (already in 002)
--          and by enrich_scheduler_request_ids tool (similarity())
-- ============================================================
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- ============================================================
-- voc_specialist_360 service role — RESTORED 2026-06-11 (specs/003 T-102).
-- 044's header documents this role as "created in 029"; the 2026-05-25
-- history squash lost the CREATE. Prod has the role (created here
-- originally); from-zero replay broke at 044's GRANT without it.
-- Idempotent guard mirrors 008's idiom — no-op on prod.
-- ============================================================
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
        CREATE ROLE voc_specialist_360 WITH LOGIN PASSWORD '${VOC_PG_SPECIALIST_360_PASSWORD}';
    END IF;
END $$;

-- ============================================================
-- specialist.distribution_90d — OWN-distribution percentiles, rolling 90d
-- Per plan §4.1. "Own distribution" = spread of THIS FieldSpecialist's order-level
-- NPS + VPP + on-time scores over the last 90 days (NOT peer-percentile).
-- Peer-percentile remains on GET /v1/specialist/{id}/peer-percentile (LLD §11.1).
-- ============================================================
-- V-gate: SELECT COUNT(*) FROM specialist.distribution_90d
--   → row per active FieldSpecialist with ≥1 completed scorecard row in last 90d.
--   Expect 400–700 rows after first full refresh.

DROP MATERIALIZED VIEW IF EXISTS specialist.distribution_90d;
CREATE MATERIALIZED VIEW specialist.distribution_90d AS
SELECT
    s.specialist_id,
    percentile_cont(0.25) WITHIN GROUP (ORDER BY n.nps)        AS nps_p25,
    percentile_cont(0.50) WITHIN GROUP (ORDER BY n.nps)        AS nps_p50,
    percentile_cont(0.75) WITHIN GROUP (ORDER BY n.nps)        AS nps_p75,
    AVG(s.vpp_pain_flag::int) * 1000                                  AS vpp_per_1k,
    percentile_cont(0.25) WITHIN GROUP (
        ORDER BY EXTRACT(EPOCH FROM (s.arrived_time - s.scheduled_at)) / 60
    )                                                                  AS ontime_minutes_p25,
    percentile_cont(0.50) WITHIN GROUP (
        ORDER BY EXTRACT(EPOCH FROM (s.arrived_time - s.scheduled_at)) / 60
    )                                                                  AS ontime_minutes_p50,
    percentile_cont(0.75) WITHIN GROUP (
        ORDER BY EXTRACT(EPOCH FROM (s.arrived_time - s.scheduled_at)) / 60
    )                                                                  AS ontime_minutes_p75,
    AVG(CASE WHEN s.arrived_time <= s.scheduled_at + INTERVAL '5 min'
             THEN 1.0 ELSE 0.0 END) * 100                             AS ontime_pct,
    COUNT(*)                                                           AS total_draws_90d,
    NOW()                                                              AS refreshed_at
FROM specialist.scorecard s
LEFT JOIN nps.callback_queue n ON n.request_id = s.request_id
WHERE s.task_status = 3
  AND s.deleted_at_sf IS NULL
  AND s.created_at_sf >= NOW() - INTERVAL '90 days'
GROUP BY s.specialist_id;

-- UNIQUE required for REFRESH MATERIALIZED VIEW CONCURRENTLY
CREATE UNIQUE INDEX idx_dist_90d ON specialist.distribution_90d(specialist_id);

-- ============================================================
-- specialist.distribution_lifetime — OWN-distribution percentiles, all-time
-- Per plan §4.1. Same shape as distribution_90d; no date filter.
-- ============================================================
-- V-gate: SELECT COUNT(*) FROM specialist.distribution_lifetime
--   → row per FieldSpecialist with ≥1 completed scorecard row ever.
--   Count ≥ distribution_90d count (superset).

DROP MATERIALIZED VIEW IF EXISTS specialist.distribution_lifetime;
CREATE MATERIALIZED VIEW specialist.distribution_lifetime AS
SELECT
    s.specialist_id,
    percentile_cont(0.25) WITHIN GROUP (ORDER BY n.nps)        AS nps_p25,
    percentile_cont(0.50) WITHIN GROUP (ORDER BY n.nps)        AS nps_p50,
    percentile_cont(0.75) WITHIN GROUP (ORDER BY n.nps)        AS nps_p75,
    AVG(s.vpp_pain_flag::int) * 1000                                  AS vpp_per_1k,
    percentile_cont(0.25) WITHIN GROUP (
        ORDER BY EXTRACT(EPOCH FROM (s.arrived_time - s.scheduled_at)) / 60
    )                                                                  AS ontime_minutes_p25,
    percentile_cont(0.50) WITHIN GROUP (
        ORDER BY EXTRACT(EPOCH FROM (s.arrived_time - s.scheduled_at)) / 60
    )                                                                  AS ontime_minutes_p50,
    percentile_cont(0.75) WITHIN GROUP (
        ORDER BY EXTRACT(EPOCH FROM (s.arrived_time - s.scheduled_at)) / 60
    )                                                                  AS ontime_minutes_p75,
    AVG(CASE WHEN s.arrived_time <= s.scheduled_at + INTERVAL '5 min'
             THEN 1.0 ELSE 0.0 END) * 100                             AS ontime_pct,
    COUNT(*)                                                           AS total_draws_lifetime,
    NOW()                                                              AS refreshed_at
FROM specialist.scorecard s
LEFT JOIN nps.callback_queue n ON n.request_id = s.request_id
WHERE s.task_status = 3
  AND s.deleted_at_sf IS NULL
GROUP BY s.specialist_id;

CREATE UNIQUE INDEX idx_dist_lifetime ON specialist.distribution_lifetime(specialist_id);

-- ============================================================
-- orders schema + orders.b2c_demographics — Snowflake B2C mirror
-- Per plan §4.2. request_id grain; patient_age drives pediatric/geriatric segment views.
-- Why a mirror: live Snowflake join per request would add 100–500ms latency per API call.
-- Source table: GOLD.B2C.AT_HOME_ORDERS (column name TBC per OV3 — patient_age vs customer_age).
-- ============================================================
-- V-gate: SELECT COUNT(*) FROM orders.b2c_demographics
--   → ≥80% of completed scorecard request_ids matched after orders_sync backfill.
--   V-pediatric-data: patient_age populated for ≥80% of recent completed orders.

CREATE SCHEMA IF NOT EXISTS orders;

CREATE TABLE IF NOT EXISTS orders.b2c_demographics (
    request_id          TEXT PRIMARY KEY,
    patient_age         INT,
    patient_gender      TEXT,
    patient_pincode     TEXT,
    snowflake_synced_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_b2c_demo_age
    ON orders.b2c_demographics(patient_age)
    WHERE patient_age IS NOT NULL;

-- ============================================================
-- specialist.distribution_segment_pediatric_90d — pediatric draws, 90d
-- Per plan §4.2. Pediatric = patient_age < 12. Joined via orders.b2c_demographics.
-- ============================================================
-- V-gate: SELECT COUNT(*) FROM specialist.distribution_segment_pediatric_90d
--   → row per FieldSpecialist who had ≥1 pediatric completed draw in last 90d.
--   Typically 50–200 rows (not all FieldSpecialist serve pediatric patients).

DROP MATERIALIZED VIEW IF EXISTS specialist.distribution_segment_pediatric_90d;
CREATE MATERIALIZED VIEW specialist.distribution_segment_pediatric_90d AS
SELECT
    s.specialist_id,
    COUNT(*)                       AS draws,
    AVG(s.vpp_pain_flag::int) * 100 AS vpp_pct,
    AVG(n.nps)               AS nps_avg,
    NOW()                          AS refreshed_at
FROM specialist.scorecard s
JOIN orders.b2c_demographics d ON d.request_id = s.request_id
LEFT JOIN nps.callback_queue n ON n.request_id = s.request_id
WHERE d.patient_age < 12
  AND s.task_status = 3
  AND s.deleted_at_sf IS NULL
  AND s.created_at_sf >= NOW() - INTERVAL '90 days'
GROUP BY s.specialist_id;

CREATE UNIQUE INDEX idx_dist_ped_90d
    ON specialist.distribution_segment_pediatric_90d(specialist_id);

-- ============================================================
-- specialist.distribution_segment_geriatric_90d — geriatric draws, 90d
-- Per plan §4.2. Geriatric = patient_age > 65.
-- ============================================================
-- V-gate: SELECT COUNT(*) FROM specialist.distribution_segment_geriatric_90d
--   → row per FieldSpecialist with ≥1 geriatric completed draw in last 90d.

DROP MATERIALIZED VIEW IF EXISTS specialist.distribution_segment_geriatric_90d;
CREATE MATERIALIZED VIEW specialist.distribution_segment_geriatric_90d AS
SELECT
    s.specialist_id,
    COUNT(*)                       AS draws,
    AVG(s.vpp_pain_flag::int) * 100 AS vpp_pct,
    AVG(n.nps)               AS nps_avg,
    NOW()                          AS refreshed_at
FROM specialist.scorecard s
JOIN orders.b2c_demographics d ON d.request_id = s.request_id
LEFT JOIN nps.callback_queue n ON n.request_id = s.request_id
WHERE d.patient_age > 65
  AND s.task_status = 3
  AND s.deleted_at_sf IS NULL
  AND s.created_at_sf >= NOW() - INTERVAL '90 days'
GROUP BY s.specialist_id;

CREATE UNIQUE INDEX idx_dist_ger_90d
    ON specialist.distribution_segment_geriatric_90d(specialist_id);

-- ============================================================
-- specialist.distribution_segment_pediatric_lifetime — pediatric draws, all-time
-- Per plan §4.2. Same shape as pediatric_90d; no date filter.
-- ============================================================
-- V-gate: SELECT COUNT(*) FROM specialist.distribution_segment_pediatric_lifetime
--   → count ≥ pediatric_90d count (superset).

DROP MATERIALIZED VIEW IF EXISTS specialist.distribution_segment_pediatric_lifetime;
CREATE MATERIALIZED VIEW specialist.distribution_segment_pediatric_lifetime AS
SELECT
    s.specialist_id,
    COUNT(*)                       AS draws,
    AVG(s.vpp_pain_flag::int) * 100 AS vpp_pct,
    AVG(n.nps)               AS nps_avg,
    NOW()                          AS refreshed_at
FROM specialist.scorecard s
JOIN orders.b2c_demographics d ON d.request_id = s.request_id
LEFT JOIN nps.callback_queue n ON n.request_id = s.request_id
WHERE d.patient_age < 12
  AND s.task_status = 3
  AND s.deleted_at_sf IS NULL
GROUP BY s.specialist_id;

CREATE UNIQUE INDEX idx_dist_ped_lifetime
    ON specialist.distribution_segment_pediatric_lifetime(specialist_id);

-- ============================================================
-- specialist.distribution_segment_geriatric_lifetime — geriatric draws, all-time
-- Per plan §4.2. Same shape as geriatric_90d; no date filter.
-- ============================================================
-- V-gate: SELECT COUNT(*) FROM specialist.distribution_segment_geriatric_lifetime
--   → count ≥ geriatric_90d count (superset).

DROP MATERIALIZED VIEW IF EXISTS specialist.distribution_segment_geriatric_lifetime;
CREATE MATERIALIZED VIEW specialist.distribution_segment_geriatric_lifetime AS
SELECT
    s.specialist_id,
    COUNT(*)                       AS draws,
    AVG(s.vpp_pain_flag::int) * 100 AS vpp_pct,
    AVG(n.nps)               AS nps_avg,
    NOW()                          AS refreshed_at
FROM specialist.scorecard s
JOIN orders.b2c_demographics d ON d.request_id = s.request_id
LEFT JOIN nps.callback_queue n ON n.request_id = s.request_id
WHERE d.patient_age > 65
  AND s.task_status = 3
  AND s.deleted_at_sf IS NULL
GROUP BY s.specialist_id;

CREATE UNIQUE INDEX idx_dist_ger_lifetime
    ON specialist.distribution_segment_geriatric_lifetime(specialist_id);

-- ============================================================
-- training schema + training.event — Mple ingest table
-- Per plan §4.3. Sole writer: mple_sync worker (daily 05:00 IST).
-- Bridge key: mple.employee_code → specialist.master.emp_id → specialist_id.
-- course_kind values: 'course'|'roleplay'|'coach'|'assessment'|'activity'|'recertification'
-- status values: 'assigned'|'in_progress'|'completed'|'overdue'|'failed'
-- ============================================================
-- V-gate: SELECT COUNT(DISTINCT specialist_id) FROM training.event WHERE status='completed'
--   → > 0 after first mple_sync run. Bridge-match rate >95% per V-mple-bridge.

CREATE SCHEMA IF NOT EXISTS training;

CREATE TABLE IF NOT EXISTS training.event (
    training_event_id  BIGSERIAL PRIMARY KEY,
    specialist_id          BIGINT NOT NULL REFERENCES specialist.master(specialist_id),
    course_id          TEXT NOT NULL,
    course_name        TEXT NOT NULL,
    course_kind        TEXT NOT NULL,
    -- 'course' | 'roleplay' | 'coach' | 'assessment' | 'activity' | 'recertification'
    assigned_at        TIMESTAMPTZ,
    started_at         TIMESTAMPTZ,
    completed_at       TIMESTAMPTZ,
    preeval_score      NUMERIC,
    posteval_score     NUMERIC,
    next_refresher_at  DATE,
    status             TEXT NOT NULL,
    -- 'assigned' | 'in_progress' | 'completed' | 'overdue' | 'failed'
    raw_payload        JSONB NOT NULL,
    source_pull_id     TEXT NOT NULL,
    inserted_at        TIMESTAMPTZ DEFAULT NOW()
    -- UNIQUE prevents duplicate imports; COALESCE handles rows with only
    -- assigned_at set (not yet started). Postgres inline UNIQUE constraints
    -- don't accept expressions — must be a separate UNIQUE INDEX (below).
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_training_event_natural
    ON training.event (specialist_id, course_id, COALESCE(started_at, assigned_at));

CREATE INDEX IF NOT EXISTS idx_training_event_specialist
    ON training.event(specialist_id, completed_at DESC);

CREATE INDEX IF NOT EXISTS idx_training_event_overdue
    ON training.event(specialist_id)
    WHERE status = 'overdue';

-- ============================================================
-- specialist.feedback_pick — LLM-picked best/worst feedback quotes
-- Per plan §4.4. Sole writer: feedback_pick_worker (nightly Haiku batch).
-- Cost: ~$18/month for 600 FieldSpecialist. All 4 LLM cost levers stacked (§9).
-- kind: 'best' | 'worst' — one of each per FieldSpecialist per day.
-- UNIQUE on (specialist_id, kind, picked_at::date) allows one refresh per day.
-- specialist_id is BIGINT — verified against 002_specialist_schema.sql line 12.
-- ============================================================
-- V-gate: SELECT COUNT(*) FROM specialist.feedback_pick WHERE feedback_date >= CURRENT_DATE - 1
--   → ~1200 rows after nightly run (600 FieldSpecialist × 2 picks).
-- V-feedback-pick: daily Haiku spend < $1/day.

CREATE TABLE IF NOT EXISTS specialist.feedback_pick (
    feedback_pick_id   BIGSERIAL PRIMARY KEY,
    specialist_id          BIGINT NOT NULL REFERENCES specialist.master(specialist_id),
    kind               TEXT NOT NULL,        -- 'best' | 'worst'
    quote              TEXT NOT NULL,
    request_id         TEXT,
    nps_score          INT,
    feedback_date      DATE,
    picked_at          TIMESTAMPTZ DEFAULT NOW(),
    picked_by_model    TEXT NOT NULL
    -- UNIQUE on (specialist_id, kind, picked_at::date) — see UNIQUE INDEX below.
    -- Postgres inline UNIQUE constraints don't accept expressions.
);

-- (picked_at AT TIME ZONE 'UTC')::date — IMMUTABLE because the timezone
-- arg is a constant literal. Bare picked_at::date is NOT immutable
-- (depends on session timezone) and Postgres rejects it in indexes.
CREATE UNIQUE INDEX IF NOT EXISTS idx_feedback_pick_daily
    ON specialist.feedback_pick (specialist_id, kind, ((picked_at AT TIME ZONE 'UTC')::date));

CREATE INDEX IF NOT EXISTS idx_feedback_pick_specialist
    ON specialist.feedback_pick(specialist_id, picked_at DESC);

-- ============================================================
-- audit schema + audit.pii_access — role-gated PII reveal trail
-- Per plan §4.5. Sole writer: specialist-360-api service (per-reveal, role-checked).
-- field values: 'phone' | 'aadhaar' | 'address'
-- accessor: agent email from JWT claim.
-- Roles that may reveal: quality_lead (phone+aadhaar+address), hr (all + exit fields).
-- voc_agent role → 403 on PII reveal (enforced in API layer, not DB layer).
-- ============================================================
-- V-gate: INSERT INTO audit.pii_access(specialist_id,field,accessor,accessor_role)
--           VALUES(1,'phone','test@ops.example.org','quality_lead');
--         SELECT * FROM audit.pii_access WHERE accessor='test@ops.example.org';
--   → 1 row returned within 1s (V-aadhaar-reveal-audit).

CREATE SCHEMA IF NOT EXISTS audit;

CREATE TABLE IF NOT EXISTS audit.pii_access (
    audit_id           BIGSERIAL PRIMARY KEY,
    specialist_id          BIGINT NOT NULL,
    -- No FK to specialist.master — audit rows must survive even if FieldSpecialist record is deleted
    field              TEXT NOT NULL,        -- 'phone' | 'aadhaar' | 'address'
    accessor           TEXT NOT NULL,        -- agent email from JWT
    accessor_role      TEXT NOT NULL,
    request_id_context TEXT,                 -- optional: which case triggered the reveal
    accessed_at        TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_pii_access_specialist
    ON audit.pii_access(specialist_id, accessed_at DESC);

CREATE INDEX IF NOT EXISTS idx_pii_access_accessor
    ON audit.pii_access(accessor, accessed_at DESC);

-- ============================================================
-- specialist.profile_cache — denormalized 1-row hot read per FieldSpecialist
-- Per plan §4.6. Sole writer: profile_cache_refresh cron (nightly 04:45 IST,
-- after mat-view refresh at 04:30). Provides p95 < 50ms for GET /v1/specialist/{id}
-- when combined with Redis (1h TTL).
-- payload: full profile JSON (identity + percentiles + draw counts + segment summary).
-- ============================================================
-- V-gate: SELECT COUNT(*) FROM specialist.profile_cache
--   → row count ≈ COUNT(*) FROM specialist.master WHERE status='active' AND is_deleted=FALSE
--   after first profile_cache_refresh run.
-- V-profile-cache-hit: /v1/specialist/{id} p95 < 50ms (Redis + profile_cache).

CREATE TABLE IF NOT EXISTS specialist.profile_cache (
    specialist_id    BIGINT PRIMARY KEY REFERENCES specialist.master(specialist_id),
    payload      JSONB NOT NULL,
    refreshed_at TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================================
-- Phone last-4 index — search by last 4 digits of mobile_number
-- Per plan §4.8 + §6. New index not present in 002_specialist_schema.sql.
-- Enables: SELECT * FROM specialist.master WHERE right(mobile_number, 4) = $1
-- ============================================================
-- V-gate: EXPLAIN SELECT * FROM specialist.master WHERE right(mobile_number,4)='1234'
--   → should show Index Scan on idx_master_mobile_last4.

CREATE INDEX IF NOT EXISTS idx_master_mobile_last4
    ON specialist.master ((right(mobile_number, 4)));

-- ============================================================
-- Migration ledger
-- ============================================================
INSERT INTO migrations.applied(name) VALUES ('029_specialist_360_schema') ON CONFLICT DO NOTHING;
