BEGIN;
ALTER TABLE golden_flow.order_detail DROP COLUMN IF EXISTS evidence;
DELETE FROM migrations.applied WHERE name = '232_golden_flow_evidence';
COMMIT;
