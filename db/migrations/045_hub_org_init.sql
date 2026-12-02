-- 045_hub_org_init.sql
-- 2026-05-13  M2 (Module Rebuild Canon) — hub_org initial schema
--
-- Purpose
-- -------
-- Canonical hub identity + city master + live specialist membership view.
-- Replaces specialist.hubs (mig 009) once M4 specialist_360 rebuild re-points
-- specialist.master.hub_current_id reads to hub_org.hub via API.
--
-- Locked scope (Mohan 2026-05-13, narrowed across multiple rounds):
--   Only THREE entities — city, hub, hub_specialists view.
--   No manager table (HMO specialist_id stored on hub directly).
--   No closure, no hub_history, no test_hub_override, no escalation_route
--   (all explicitly out-of-scope per Mohan; future Phase 2 if needed).
--   No lab table (no consumer demand yet).
--
-- Canon: specialist_id is the JOIN spine. NOT employee_id. HMO_SPECIALIST_ID on
-- Snowflake HUBS points at specialist.ID (PK). We mirror it as
-- hub.hmo_specialist_id BIGINT pointing at specialist.master.specialist_id.
--
-- Source-of-truth: Snowflake STAGING.PROD_DISPATCH_API.CITIES + HUBS.
-- New cities + hubs land in M2 via daily UPSERT sync.
-- HMO moves + specialist moves propagate via daily sync (HMO) + live view
-- (specialist membership — instant on specialist.master.hub_current_id change).
--
-- Stress-test: .stress-test-temp/2026-05-13-0736-hub-org/final.md
-- Spec: docs/plans/hub_org-spec.md
-- Canon: docs/plans/module-rebuild-canon-2026-05-13.md
--
-- Tables (2): city, hub
-- View (1): hub_specialists
-- Role: voc_hub_org (writer); SELECT to all voc_* service roles.
-- ----------------------------------------------------------------------------

BEGIN;

-- ===========================================================================
-- Role
-- ===========================================================================

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_hub_org') THEN
    CREATE ROLE voc_hub_org WITH LOGIN PASSWORD '${VOC_PG_HUB_ORG_PASSWORD}';
  END IF;
END
$$;

-- ===========================================================================
-- Schema
-- ===========================================================================

CREATE SCHEMA IF NOT EXISTS hub_org AUTHORIZATION voc_hub_org;

-- ===========================================================================
-- 1. city — geography master (sourced from Snowflake CITIES)
-- ===========================================================================

CREATE TABLE hub_org.city (
  city_code         TEXT PRIMARY KEY,                   -- 'BLR' / 'HYD' (SHORTENED_NAME)
  city_id_snowflake INT  UNIQUE,                        -- CITIES.ID (for re-sync joins)
  city_name         TEXT NOT NULL,
  parent_city       TEXT,                               -- Snowflake CITIES.PARENT_CITY hint
  timezone          TEXT NOT NULL DEFAULT 'Asia/Kolkata',
  is_active         BOOLEAN NOT NULL DEFAULT TRUE,      -- LIVE='true' AND IS_DELETED='false'
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  synced_at         TIMESTAMPTZ
);

CREATE INDEX idx_city_active ON hub_org.city(is_active) WHERE is_active = TRUE;

-- ===========================================================================
-- 2. hub — physical service location (sourced from Snowflake HUBS)
-- ===========================================================================

CREATE TABLE hub_org.hub (
  hub_id            BIGINT PRIMARY KEY,                 -- HUBS.ID
  hub_name          TEXT NOT NULL,                      -- HUBS.NAME
  city_code         TEXT NOT NULL REFERENCES hub_org.city(city_code),
  channel           TEXT NOT NULL CHECK (channel IN ('at_home','occ')),
  occ_id            BIGINT,                             -- HUBS.OCC_ID; non-null iff channel='occ'
  address           TEXT,
  lat               NUMERIC(9, 6),
  lng               NUMERIC(9, 6),
  hmo_specialist_id     BIGINT,                             -- HUBS.HMO_SPECIALIST_ID (Snowflake PK, NOT emp_id)
  is_active         BOOLEAN NOT NULL DEFAULT TRUE,      -- IS_ACTIVE AND NOT IS_DELETED
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  synced_at         TIMESTAMPTZ,
  CONSTRAINT chk_occ_id_required CHECK (channel = 'at_home' OR occ_id IS NOT NULL)
);

CREATE INDEX idx_hub_city ON hub_org.hub(city_code);
CREATE INDEX idx_hub_active ON hub_org.hub(is_active) WHERE is_active = TRUE;
CREATE INDEX idx_hub_channel ON hub_org.hub(channel);
CREATE INDEX idx_hub_hmo ON hub_org.hub(hmo_specialist_id);

-- ===========================================================================
-- 3. hub_specialists — VIEW: live membership (no materialisation, instant reflect)
-- ===========================================================================
-- Live JOIN on specialist.master. When an specialist moves hubs (Snowflake
-- specialist.HUB_ID updates → specialist_sync worker propagates → specialist.master.
-- hub_current_id updates), this view auto-reflects on next read.
-- After M4 specialist_360 rebuild, re-point source to specialist_360.specialist.

CREATE OR REPLACE VIEW hub_org.hub_specialists AS
SELECT
  m.hub_id          AS hub_id,
  m.specialist_id,
  m.emp_id,
  m.name_canonical  AS name,
  m.status,
  m.is_rostered,
  (m.hub_id IS NOT NULL AND m.specialist_id = (SELECT h.hmo_specialist_id FROM hub_org.hub h WHERE h.hub_id = m.hub_id)) AS is_hmo
FROM specialist.master m
WHERE m.status = 'active' AND m.is_deleted = FALSE;

COMMENT ON VIEW hub_org.hub_specialists IS
  'Live specialist→hub membership. Caller aggregates hub-level metrics via specialist_360 /aggregate using the specialist_id list returned here. is_hmo computed at read time. specialist_id is the JOIN spine (Snowflake PK), NOT emp_id.';

-- ===========================================================================
-- GRANTs — single-writer (voc_hub_org) + reader fan-out
-- ===========================================================================

GRANT USAGE ON SCHEMA hub_org TO voc_hub_org;
GRANT ALL ON ALL TABLES IN SCHEMA hub_org TO voc_hub_org;
GRANT ALL ON ALL SEQUENCES IN SCHEMA hub_org TO voc_hub_org;
ALTER DEFAULT PRIVILEGES IN SCHEMA hub_org GRANT ALL ON TABLES TO voc_hub_org;
ALTER DEFAULT PRIVILEGES IN SCHEMA hub_org GRANT ALL ON SEQUENCES TO voc_hub_org;

GRANT USAGE ON SCHEMA hub_org TO
  voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
  voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
  voc_cdr_import, voc_email_dispatch, voc_specialist_360, voc_coc_catalog;

GRANT SELECT ON ALL TABLES IN SCHEMA hub_org TO
  voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
  voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
  voc_cdr_import, voc_email_dispatch, voc_specialist_360, voc_coc_catalog;

ALTER DEFAULT PRIVILEGES FOR ROLE voc_hub_org IN SCHEMA hub_org
  GRANT SELECT ON TABLES TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_specialist_360, voc_coc_catalog;

-- voc_hub_org needs SELECT on specialist.master for the hub_specialists view
GRANT USAGE ON SCHEMA specialist TO voc_hub_org;
GRANT SELECT ON specialist.master TO voc_hub_org;

REVOKE ALL ON SCHEMA hub_org FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA hub_org FROM PUBLIC;

-- ===========================================================================
-- Ledger record
-- ===========================================================================

INSERT INTO migrations.applied(name) VALUES ('045_hub_org_init') ON CONFLICT DO NOTHING;

COMMIT;
