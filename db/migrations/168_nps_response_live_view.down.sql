BEGIN;
DROP VIEW IF EXISTS nps.response_live;
DELETE FROM migrations.applied WHERE name = '168_nps_response_live_view';
COMMIT;
