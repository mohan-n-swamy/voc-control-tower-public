-- 091_rbac_access_log_grants.down.sql
-- Reverse mig 091 — REVOKE access_log INSERT from the consumer roles.

BEGIN;

DO $do$
DECLARE
    consumer TEXT;
BEGIN
    FOREACH consumer IN ARRAY ARRAY[
        'voc_case_summary',
        'voc_freshdesk_recent'
    ] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = consumer) THEN
            EXECUTE format('REVOKE SELECT, INSERT ON rbac.access_log FROM %I', consumer);
        END IF;
    END LOOP;
END$do$;

DELETE FROM migrations.applied WHERE name = '091_rbac_access_log_grants';

COMMIT;
