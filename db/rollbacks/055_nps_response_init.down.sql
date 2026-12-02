BEGIN;
DROP TABLE IF EXISTS nps.response;
DELETE FROM migrations.applied WHERE name = '055_nps_response_init';
COMMIT;
