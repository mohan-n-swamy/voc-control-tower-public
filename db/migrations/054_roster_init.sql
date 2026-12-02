-- 054_roster_init.sql
-- 2026-05-13  M7 — roster module (canon position #7)
--
-- Daily per-FieldSpecialist snapshot store. Time-series, not state-on-specialist.
-- Source: GOLD.LOGISTICS.DAILY_SPECIALIST_DATA. ~2,319 rows/day. 180d ≈ 417K rows.
--
-- Spec: docs/plans/roster-spec.md
-- Stress-test: .stress-test-temp/2026-05-13-roster/stress-test.md
-- Single-writer: voc_roster. Readers: all voc_* roles.
-- ----------------------------------------------------------------------------

BEGIN;

-- ===========================================================================
-- Role
-- ===========================================================================

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_roster') THEN
    CREATE ROLE voc_roster WITH LOGIN PASSWORD '${VOC_PG_ROSTER_PASSWORD}';
  END IF;
END
$$;

-- ===========================================================================
-- Schema
-- ===========================================================================

CREATE SCHEMA IF NOT EXISTS roster AUTHORIZATION voc_roster;

-- ===========================================================================
-- roster.daily — per-day per-specialist snapshot
-- ===========================================================================

CREATE TABLE roster.daily (
    calendar_date    DATE NOT NULL,
    specialist_id        BIGINT NOT NULL,
    is_off           BOOLEAN NOT NULL DEFAULT FALSE,
    hub_id           BIGINT,
    hub_name         TEXT,
    city_code        TEXT,
    shift_tags       TEXT,
    task_count       INT NOT NULL DEFAULT 0,
    is_pte           BOOLEAN,
    source           TEXT NOT NULL DEFAULT 'snowflake_daily_specialist_data',
    synced_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (calendar_date, specialist_id)
);

CREATE INDEX idx_roster_daily_specialist   ON roster.daily (specialist_id, calendar_date DESC);
CREATE INDEX idx_roster_daily_hub      ON roster.daily (hub_id, calendar_date DESC);
CREATE INDEX idx_roster_daily_offs     ON roster.daily (calendar_date) WHERE is_off = TRUE;

-- ===========================================================================
-- roster.current — most-recent row per specialist_id (view)
-- ===========================================================================

CREATE VIEW roster.current AS
  SELECT DISTINCT ON (specialist_id)
    specialist_id, calendar_date, is_off, hub_id, hub_name, city_code,
    shift_tags, task_count, is_pte, synced_at
  FROM roster.daily
  ORDER BY specialist_id, calendar_date DESC;

-- ===========================================================================
-- GRANTs — single-writer + reader fan-out
-- ===========================================================================

GRANT USAGE ON SCHEMA roster TO voc_roster;
GRANT ALL ON ALL TABLES IN SCHEMA roster TO voc_roster;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA roster TO voc_roster;
ALTER DEFAULT PRIVILEGES IN SCHEMA roster GRANT ALL ON TABLES TO voc_roster;
ALTER DEFAULT PRIVILEGES IN SCHEMA roster GRANT ALL ON SEQUENCES TO voc_roster;

GRANT USAGE ON SCHEMA roster TO
  voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
  voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
  voc_cdr_import, voc_email_dispatch, voc_specialist_360, voc_coc_catalog,
  voc_hub_org, voc_request_journey, voc_penalty;

GRANT SELECT ON ALL TABLES IN SCHEMA roster TO
  voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
  voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
  voc_cdr_import, voc_email_dispatch, voc_specialist_360, voc_coc_catalog,
  voc_hub_org, voc_request_journey, voc_penalty;

ALTER DEFAULT PRIVILEGES FOR ROLE voc_roster IN SCHEMA roster
  GRANT SELECT ON TABLES TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_specialist_360, voc_coc_catalog,
    voc_hub_org, voc_request_journey, voc_penalty;

REVOKE ALL ON SCHEMA roster FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA roster FROM PUBLIC;

INSERT INTO migrations.applied(name) VALUES ('054_roster_init') ON CONFLICT DO NOTHING;

COMMIT;
