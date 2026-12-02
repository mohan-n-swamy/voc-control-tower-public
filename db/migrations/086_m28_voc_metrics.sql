-- 086_m28_voc_metrics.sql
-- 2026-05-15  M28 voc_metrics_dashboard v1-slim — daily/weekly/monthly rollups
--
-- Phase 2 module. Derived layer over the M16 voc_complaints spine + M8 nps +
-- (later) M21 action_tracking + M22 capa. v1-slim ships 5 metric_keys across
-- 6 dimensions; v1.1+ layers in TAT/SLA/stakeholder-response once M20/M21
-- ship.
--
-- Substrate:
--   - New schema  voc_metrics
--   - New role    voc_metrics_writer (sole writer for voc_metrics.*)
--   - 4 tables    daily_rollup · weekly_rollup · monthly_rollup · dashboard_config
--
-- Metric definitions (inherited from voc-dashboard 2026-03-26 design):
--   volume              — count of voc_complaints.case rows received_at in window
--   volume_resolved     — count where pipeline_status IN (resolved, closed)
--   nps_trend_avg       — AVG(nps.response.nps) over window (0-5 scale)
--   capa_closure_rate   — capa_completed_at IS NOT NULL / total CAPA-launched (capa_handoff_at IS NOT NULL)
--   dpmo_numerator      — defect count after exclude-categories filter (NUMERATOR ONLY).
--                          True DPMO = dpmo_numerator / (86 * orders_count) * 1,000,000 —
--                          formula from voc-dashboard config.py (DPMO_OPPORTUNITIES=86).
--                          Iter-2 (2026-05-15) RENAME from 'dpmo' so the missing-denominator
--                          semantics are explicit. 'dpmo' is RESERVED for v1.1 when M10
--                          customer_360.order_patient daily counts land. Dashboards must
--                          NOT divide dpmo_numerator until 'dpmo' label is shipped.
--
-- Date bucketing (Iter-2 2026-05-15): all daily/weekly/monthly rollups bucket
-- on the IST (Asia/Kolkata) calendar date — production probe of voc_complaints
-- showed 12,659 legacy rows received at 18:30:00+00 = 00:00 IST next day,
-- making UTC-bucketing misallocate every legacy row by one calendar day.
--
-- Dimensions emitted (Iter-2):
--   category · subcategory · channel · city · overall
-- Reserved (v1.1, blocked on M7 hub_id JOIN):
--   hub
--
-- Composition:
--   - Reads voc_complaints.case (M16) + nps.response (M8 — already granted to voc_metrics_writer
--     defensively via DO block below; if M8 grant absent, rollup compute skips metric cleanly).
--   - Writes voc_metrics.{daily,weekly,monthly}_rollup wide-format rows.
--
-- Out-of-scope v1.1+: TAT medians (M21) · SLA breach rate (M21) · stakeholder
-- response (M20) · cluster volume (M23) · repeat-offender leaderboard
-- (M6+M11+M21) · scheduled stakeholder digests (M20) · subsume-vs-layer M19
-- voc_dpmo decision (kept separate v1; revisit after M19 ships).
--
-- Spec: docs/plans/m28-voc-metrics-stage1.md
-- Rollback: 086_m28_voc_metrics.down.sql
--
-- Lessons reused:
--   - M5 mig 074: USAGE on schema MUST precede table grants
--   - M16 mig 077: re-assert ownership on tables created under current_user
--   - M16-G1 pattern: writer-set EXACT match on each rollup table
--   - M28-G2: rollup freshness sentinel — skip when substrate empty

BEGIN;

-- =============================================================================
-- 1. SCHEMA + ROLE
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS voc_metrics;

-- envsubst replaces ${VOC_PG_METRICS_WRITER_PASSWORD} before piping to psql
-- (ops/migrate.sh REQUIRED_PG_PWD_VARS allowlist; mig 086 added 2026-05-15).
DO $do$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_metrics_writer') THEN
        EXECUTE 'CREATE ROLE voc_metrics_writer LOGIN PASSWORD ' || quote_literal('${VOC_PG_METRICS_WRITER_PASSWORD}');
    END IF;
END$do$;

ALTER SCHEMA voc_metrics OWNER TO voc_metrics_writer;

-- =============================================================================
-- 2. voc_metrics.daily_rollup — wide-format daily aggregates
-- =============================================================================

CREATE TABLE IF NOT EXISTS voc_metrics.daily_rollup (
    rollup_date       DATE NOT NULL,
    dimension         TEXT NOT NULL CHECK (dimension IN
        ('hub','category','subcategory','channel','city','overall')),
    dimension_value   TEXT NOT NULL,                                                              -- '_overall_' sentinel when dimension='overall'
    metric_key        TEXT NOT NULL,                                                              -- one of {volume,volume_resolved,nps_trend_avg,capa_closure_rate,dpmo_numerator}
    metric_value      NUMERIC,                                                                    -- numeric scalar (count, avg, rate); NULL = insufficient data
    sample_size       INT,                                                                        -- denominator / row count behind the metric (for rate metrics)
    computed_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (rollup_date, dimension, dimension_value, metric_key)
);

CREATE INDEX IF NOT EXISTS idx_daily_rollup_metric_date
    ON voc_metrics.daily_rollup (metric_key, rollup_date DESC);

CREATE INDEX IF NOT EXISTS idx_daily_rollup_dim
    ON voc_metrics.daily_rollup (dimension, dimension_value, rollup_date DESC);

-- =============================================================================
-- 3. voc_metrics.weekly_rollup — wide-format weekly aggregates
-- =============================================================================

CREATE TABLE IF NOT EXISTS voc_metrics.weekly_rollup (
    rollup_week_start DATE NOT NULL,                                                              -- ISO Monday
    dimension         TEXT NOT NULL CHECK (dimension IN
        ('hub','category','subcategory','channel','city','overall')),
    dimension_value   TEXT NOT NULL,
    metric_key        TEXT NOT NULL,
    metric_value      NUMERIC,
    sample_size       INT,
    computed_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (rollup_week_start, dimension, dimension_value, metric_key)
);

CREATE INDEX IF NOT EXISTS idx_weekly_rollup_metric_week
    ON voc_metrics.weekly_rollup (metric_key, rollup_week_start DESC);

CREATE INDEX IF NOT EXISTS idx_weekly_rollup_dim
    ON voc_metrics.weekly_rollup (dimension, dimension_value, rollup_week_start DESC);

-- =============================================================================
-- 4. voc_metrics.monthly_rollup — wide-format monthly aggregates
-- =============================================================================

CREATE TABLE IF NOT EXISTS voc_metrics.monthly_rollup (
    rollup_month_start DATE NOT NULL,                                                             -- 1st of month
    dimension          TEXT NOT NULL CHECK (dimension IN
        ('hub','category','subcategory','channel','city','overall')),
    dimension_value    TEXT NOT NULL,
    metric_key         TEXT NOT NULL,
    metric_value       NUMERIC,
    sample_size        INT,
    computed_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (rollup_month_start, dimension, dimension_value, metric_key)
);

CREATE INDEX IF NOT EXISTS idx_monthly_rollup_metric_month
    ON voc_metrics.monthly_rollup (metric_key, rollup_month_start DESC);

CREATE INDEX IF NOT EXISTS idx_monthly_rollup_dim
    ON voc_metrics.monthly_rollup (dimension, dimension_value, rollup_month_start DESC);

-- =============================================================================
-- 5. voc_metrics.dashboard_config — feature-flag + threshold KV
-- =============================================================================

CREATE TABLE IF NOT EXISTS voc_metrics.dashboard_config (
    config_key   TEXT PRIMARY KEY,
    config_value JSONB NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- =============================================================================
-- 6. Re-assert ownership on tables (M16 mig 077 lesson)
-- =============================================================================

ALTER TABLE voc_metrics.daily_rollup       OWNER TO voc_metrics_writer;
ALTER TABLE voc_metrics.weekly_rollup      OWNER TO voc_metrics_writer;
ALTER TABLE voc_metrics.monthly_rollup     OWNER TO voc_metrics_writer;
ALTER TABLE voc_metrics.dashboard_config   OWNER TO voc_metrics_writer;

-- =============================================================================
-- 7. GRANTS — single-writer canon
-- =============================================================================
-- USAGE on schema MUST precede table grants (M5 mig 074 lesson).

-- voc_metrics_writer (sole writer on voc_metrics.*)
GRANT USAGE ON SCHEMA voc_metrics TO voc_metrics_writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON voc_metrics.daily_rollup     TO voc_metrics_writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON voc_metrics.weekly_rollup    TO voc_metrics_writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON voc_metrics.monthly_rollup   TO voc_metrics_writer;
GRANT SELECT, INSERT, UPDATE         ON voc_metrics.dashboard_config TO voc_metrics_writer;

-- voc_metrics_writer needs SELECT on the substrate it rolls up:
--   - voc_complaints.case (M16) — volume / volume_resolved / capa_closure_rate
--   - nps.response (M8)         — nps_trend_avg
-- Grants applied defensively (only if source schema exists).
DO $do$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'voc_complaints') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA voc_complaints TO voc_metrics_writer';
        EXECUTE 'GRANT SELECT ON voc_complaints.case TO voc_metrics_writer';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'nps') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA nps TO voc_metrics_writer';
        EXECUTE 'GRANT SELECT ON nps.response TO voc_metrics_writer';
    END IF;
END$do$;

-- voc_orchestrator — read path for API endpoints on voc-complaints-api.
GRANT USAGE ON SCHEMA voc_metrics TO voc_orchestrator;
GRANT SELECT ON voc_metrics.daily_rollup     TO voc_orchestrator;
GRANT SELECT ON voc_metrics.weekly_rollup    TO voc_orchestrator;
GRANT SELECT ON voc_metrics.monthly_rollup   TO voc_orchestrator;
GRANT SELECT ON voc_metrics.dashboard_config TO voc_orchestrator;

-- Default privileges: future tables added to voc_metrics by voc_metrics_writer
-- auto-grant SELECT to voc_orchestrator (sticky discipline).
ALTER DEFAULT PRIVILEGES FOR ROLE voc_metrics_writer IN SCHEMA voc_metrics
    GRANT SELECT ON TABLES TO voc_orchestrator;

-- =============================================================================
-- 8. BOOTSTRAP — seed dashboard_config defaults
-- =============================================================================

INSERT INTO voc_metrics.dashboard_config (config_key, config_value)
    VALUES
        ('dpmo_opportunities_per_order', '{"value": 86}'::jsonb),
        ('dpmo_exclude_categories', '["Not A Complaint","Testing Ticket","Suggestion"]'::jsonb),
        ('valid_cities', '["BLR","HYD","MUM","DEL","NOA"]'::jsonb),
        ('default_window_days', '{"daily": 1, "weekly": 7, "monthly": 30}'::jsonb)
    ON CONFLICT (config_key) DO NOTHING;

-- =============================================================================
-- 9. MIGRATION TRACKING
-- =============================================================================

INSERT INTO migrations.applied(name)
    VALUES ('086_m28_voc_metrics')
    ON CONFLICT DO NOTHING;

COMMIT;
