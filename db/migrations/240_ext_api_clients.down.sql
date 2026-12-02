-- Drops every client key and the access trail. Export ext_api.access_log first
-- if the trail is still needed.
BEGIN;
DROP TABLE IF EXISTS ext_api.access_log;
DROP TABLE IF EXISTS ext_api.client;
DROP SCHEMA IF EXISTS ext_api;
DELETE FROM migrations.applied WHERE name = '240_ext_api_clients';
COMMIT;
