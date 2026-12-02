-- 136_vpp_painful_per_1000_60d.down.sql — drop the 60d VPP table.
BEGIN;
DROP TABLE IF EXISTS specialist.vpp_painful_per_1000_60d;
DELETE FROM migrations.applied WHERE name = '136_vpp_painful_per_1000_60d';
COMMIT;
