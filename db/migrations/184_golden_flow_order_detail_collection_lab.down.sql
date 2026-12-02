-- Rollback for 184_golden_flow_order_detail_collection_lab.sql
--
-- Drops the collection-mode + lab-type drilldown columns. Safe: nothing outside the Golden Flow
-- failed-cases export reads them, and the export tolerates their absence (fields are optional in
-- the response model). Data loss is acceptable on rollback — the values are derived from
-- Snowflake and are fully reproducible by re-running golden_flow_sync.

BEGIN;

ALTER TABLE golden_flow.order_detail
    DROP CONSTRAINT IF EXISTS ck_gf_order_detail_collection_type;

ALTER TABLE golden_flow.order_detail
    DROP COLUMN IF EXISTS collection_type,
    DROP COLUMN IF EXISTS has_inhouse,
    DROP COLUMN IF EXISTS has_national_referral,
    DROP COLUMN IF EXISTS has_outsourced;

DELETE FROM migrations.applied
WHERE name = '184_golden_flow_order_detail_collection_lab';

COMMIT;
