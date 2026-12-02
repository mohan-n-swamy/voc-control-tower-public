-- 009_specialist_hubs.sql
-- specialist.hubs table — hub master mirrored from RAW.PROD_DISPATCH_API.HUBS.
-- Sole writer: voc_specialist_sync (GRANT already covers all specialist.* tables via 008).
--
-- Column mapping verified against snowflake-schema-2026-05-07.md §6 (30-col HUBS table).
-- Drop-list per rules/snowflake_mirror_columns.yaml — HUBS has no drops (empty list).
-- Columns mirrored: ID, NAME, IS_ACTIVE, ADDRESS, LATITUDE, LONGITUDE, CITY_ID (→ city_code),
--   HMO_SPECIALIST_ID, OCC_ID, CREATED_AT, UPDATED_AT.
-- Columns NOT mirrored (operational detail, not needed for 360 view):
--   EXTERNAL_TEAM_ID, SPECIALIST_COUNT, IS_UNASSIGNED, EXTERNAL_REGION_ID,
--   IS_USED_OPERATIONALLY, POLYGON_BOUNDARY_POINTS, LOCUS_EXTERNAL_TEAM_ID,
--   SEARCH_LABEL, TYPE, SWITCH_DATE, HUB_TAT_IN_MINS, ZONE_ID, SERVICING_LAB_ID,
--   COS, ON_DEMAND_ENABLED, GEOFENCE_EFFECTIVE_DATE, INSERT_TIMESTAMP,
--   IS_DELETED, DELETED_AT.
-- is_test_hub: derived field — no source column; used by specialist_sync to flag hubs
--   that should be excluded from metrics (per HLD §X test-hub exclusion rule).

CREATE TABLE IF NOT EXISTS specialist.hubs (
    hub_id          INT PRIMARY KEY,            -- from RAW.PROD_DISPATCH_API.HUBS.ID
    hub_name        TEXT NOT NULL,              -- HUBS.NAME
    city_id         INT,                        -- HUBS.CITY_ID (raw; city_code resolved via join)
    city_code       TEXT,                       -- resolved short code (BLR, HYD, etc.)
    city_name       TEXT,                       -- resolved full city name
    address         TEXT,                       -- HUBS.ADDRESS
    lat             NUMERIC(10, 7),             -- HUBS.LATITUDE (VARCHAR in source → cast)
    lng             NUMERIC(10, 7),             -- HUBS.LONGITUDE (VARCHAR in source → cast)
    hmo_specialist_id   BIGINT,                     -- HUBS.HMO_SPECIALIST_ID → joins back to specialist.master
    occ_id          INT,                        -- HUBS.OCC_ID (ServiceHub channel link)
    is_active       BOOLEAN DEFAULT TRUE,       -- HUBS.IS_ACTIVE
    is_test_hub     BOOLEAN DEFAULT FALSE,      -- derived: test hubs filtered out per HLD §X
    created_at      TIMESTAMPTZ,               -- HUBS.CREATED_AT (TIMESTAMP_NTZ → UTC)
    updated_at      TIMESTAMPTZ,               -- HUBS.UPDATED_AT (TIMESTAMP_NTZ → UTC)
    synced_at       TIMESTAMPTZ DEFAULT NOW()   -- when voc-control-tower last mirrored this row
);

CREATE INDEX IF NOT EXISTS idx_hubs_city_code ON specialist.hubs(city_code);
CREATE INDEX IF NOT EXISTS idx_hubs_is_active ON specialist.hubs(is_active);
CREATE INDEX IF NOT EXISTS idx_hubs_hmo_specialist ON specialist.hubs(hmo_specialist_id);

-- ============================================================
-- Grants — voc_specialist_sync is sole writer (already covered by
-- "GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA specialist TO voc_specialist_sync"
-- in 008_roles_and_grants.sql, but we add explicit grant here for clarity
-- and to ensure future ALTER TABLE-created tables are covered).
-- ============================================================
GRANT SELECT, INSERT, UPDATE ON specialist.hubs TO voc_specialist_sync;

-- All other roles that have read on specialist schema (per 008):
GRANT SELECT ON specialist.hubs TO
    voc_orchestrator,
    voc_freshdesk_webhook,
    voc_cdr_import,
    voc_stt_worker,
    voc_llm_extract,
    voc_email_dispatch,
    voc_sheet_sync,
    voc_pattern_detect;

INSERT INTO migrations.applied(name) VALUES ('009_specialist_hubs') ON CONFLICT DO NOTHING;
