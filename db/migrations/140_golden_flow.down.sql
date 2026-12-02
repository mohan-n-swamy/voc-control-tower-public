-- 140_golden_flow.down.sql — rollback Golden Flow v2 rollup storage (spec 061)
BEGIN;
DROP TABLE IF EXISTS golden_flow.rollup;
DROP SCHEMA IF EXISTS golden_flow;
COMMIT;
