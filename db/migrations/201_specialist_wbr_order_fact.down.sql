-- 201 down — additive-only migration; dropping loses only the nightly-rebuildable fact (S1b rebuilds from 2026-01-01).
BEGIN;
DROP VIEW IF EXISTS specialist_wbr.enriched_order_fact;
DROP TABLE IF EXISTS specialist_wbr.order_fact;
DELETE FROM specialist_wbr.state_code WHERE place_code IN (30, 31);
DELETE FROM migrations.applied WHERE name = '201_specialist_wbr_order_fact';
COMMIT;
