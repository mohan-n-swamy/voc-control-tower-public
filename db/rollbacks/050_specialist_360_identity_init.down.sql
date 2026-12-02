-- 050_specialist_360_identity_init.down.sql
BEGIN;
DROP TABLE IF EXISTS specialist_360.identity_history;
DROP TABLE IF EXISTS specialist_360.identity;
DROP SCHEMA IF EXISTS specialist_360 CASCADE;
DELETE FROM migrations.applied WHERE name = '050_specialist_360_identity_init';
COMMIT;
