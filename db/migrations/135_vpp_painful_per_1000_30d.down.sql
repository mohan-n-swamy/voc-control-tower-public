-- 135_vpp_painful_per_1000_30d.down.sql — drop the 30d VPP table.
BEGIN;
DROP TABLE IF EXISTS specialist.vpp_painful_per_1000_30d;
DELETE FROM migrations.applied WHERE name = '135_vpp_painful_per_1000_30d';
COMMIT;
