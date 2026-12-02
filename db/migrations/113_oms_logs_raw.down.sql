-- Down for 113_oms_logs_raw.sql

BEGIN;
DROP TABLE IF EXISTS oms_logs_raw.log;
DROP SCHEMA IF EXISTS oms_logs_raw;
DELETE FROM migrations.applied WHERE name = '113_oms_logs_raw';
COMMIT;
