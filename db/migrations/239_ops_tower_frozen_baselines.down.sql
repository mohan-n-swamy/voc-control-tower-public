BEGIN;
DROP TABLE IF EXISTS ops_tower.hub_vpp_gap;
DROP TABLE IF EXISTS ops_tower.chart_baseline;
DELETE FROM ops_tower.code WHERE code IN (1660, 1670);
DELETE FROM migrations.applied WHERE name = '239_ops_tower_frozen_baselines';
COMMIT;
