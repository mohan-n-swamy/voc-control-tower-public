BEGIN;
ALTER TABLE golden_flow.order_detail
    DROP COLUMN IF EXISTS late_arrival_lab,
    DROP COLUMN IF EXISTS lab_delay,
    DROP COLUMN IF EXISTS delivery_delay,
    DROP COLUMN IF EXISTS saved_by_lab,
    DROP COLUMN IF EXISTS timing_unknown,
    DROP COLUMN IF EXISTS mixed_delay;
DELETE FROM migrations.applied WHERE name = '231_golden_flow_lab_timing';
COMMIT;
