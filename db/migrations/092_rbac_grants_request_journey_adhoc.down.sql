-- Down for 091 — revoke rbac grants for voc_request_journey + voc_adhoc.

BEGIN;

DO $do$
DECLARE
    consumer TEXT;
BEGIN
    FOREACH consumer IN ARRAY ARRAY[
        'voc_request_journey','voc_adhoc'
    ] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = consumer) THEN
            EXECUTE format('REVOKE ALL ON rbac.access_log FROM %I', consumer);
            EXECUTE format('REVOKE ALL ON rbac.user_role  FROM %I', consumer);
            EXECUTE format('REVOKE USAGE ON SCHEMA rbac FROM %I', consumer);
        END IF;
    END LOOP;
END$do$;

COMMIT;
