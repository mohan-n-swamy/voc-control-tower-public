-- 051_specialist_360_identity_add_is_part_time.sql
-- 2026-05-13  M4 identity — add is_part_time
--
-- Source: STAGING.PROD_DISPATCH_API.specialist.IS_PTE (BOOLEAN).
-- tenure_days is NOT stored — derived at API layer via (CURRENT_DATE - doj).

BEGIN;

ALTER TABLE specialist_360.identity
  ADD COLUMN IF NOT EXISTS is_part_time BOOLEAN;

CREATE INDEX IF NOT EXISTS idx_identity_part_time
  ON specialist_360.identity (is_part_time) WHERE is_part_time IS NOT NULL;

INSERT INTO migrations.applied(name) VALUES ('051_specialist_360_identity_add_is_part_time') ON CONFLICT DO NOTHING;

COMMIT;
