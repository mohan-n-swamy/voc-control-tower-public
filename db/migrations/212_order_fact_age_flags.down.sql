-- 212 down — drop the flags and their partial indexes. The min/max columns they derive
-- from belong to 211 and are left alone.
BEGIN;

DROP INDEX IF EXISTS specialist_wbr.idx_order_fact_paediatric;
DROP INDEX IF EXISTS specialist_wbr.idx_order_fact_geriatric;

ALTER TABLE specialist_wbr.order_fact
  DROP COLUMN IF EXISTS is_paediatric,
  DROP COLUMN IF EXISTS is_geriatric;

DELETE FROM migrations.applied WHERE name = '212_order_fact_age_flags';

COMMIT;
