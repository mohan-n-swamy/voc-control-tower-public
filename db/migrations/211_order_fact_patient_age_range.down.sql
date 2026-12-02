-- 211 down — drop the range columns and their CHECK. age_segment is untouched by 211
-- in either direction, so nothing to restore there.
BEGIN;

ALTER TABLE specialist_wbr.order_fact DROP CONSTRAINT IF EXISTS order_fact_age_range_chk;
ALTER TABLE specialist_wbr.order_fact
  DROP COLUMN IF EXISTS patient_age_min,
  DROP COLUMN IF EXISTS patient_age_max;

DELETE FROM migrations.applied WHERE name = '211_order_fact_patient_age_range';

COMMIT;
