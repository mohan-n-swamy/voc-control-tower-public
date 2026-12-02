BEGIN;
DROP INDEX IF EXISTS nps.idx_nps_response_source_created;
DELETE FROM migrations.applied WHERE name = '167_nps_response_source_created_index';
COMMIT;
