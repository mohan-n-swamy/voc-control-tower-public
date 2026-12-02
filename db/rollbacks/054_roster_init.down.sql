BEGIN;
DROP VIEW IF EXISTS roster.current;
DROP TABLE IF EXISTS roster.daily;
DROP SCHEMA IF EXISTS roster CASCADE;
-- Keep voc_roster role across rollback.
DELETE FROM migrations.applied WHERE name = '054_roster_init';
COMMIT;
