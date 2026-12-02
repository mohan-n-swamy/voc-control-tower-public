-- 083_m6_freshdesk_voc.down.sql
-- Rollback for 083_m6_freshdesk_voc.sql
-- WARNING: drops freshdesk_voc schema (cascades 3 tables) + role. All ticket
-- rows lost. Snapshot pg_dump before applying.

BEGIN;

-- Drop schema cascades all tables, indexes, sequences inside it.
DROP SCHEMA IF EXISTS freshdesk_voc CASCADE;

-- Revoke source-table grants from the role before dropping it.
REVOKE ALL ON webhook.event FROM voc_freshdesk_voc;
REVOKE USAGE ON SCHEMA webhook FROM voc_freshdesk_voc;

DO $do$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.schemata WHERE schema_name = 'customer_360') THEN
        EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA customer_360 FROM voc_freshdesk_voc';
        EXECUTE 'REVOKE USAGE ON SCHEMA customer_360 FROM voc_freshdesk_voc';
    END IF;

    IF EXISTS (SELECT 1 FROM information_schema.schemata WHERE schema_name = 'request_journey') THEN
        EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA request_journey FROM voc_freshdesk_voc';
        EXECUTE 'REVOKE USAGE ON SCHEMA request_journey FROM voc_freshdesk_voc';
    END IF;
END$do$;

DROP ROLE IF EXISTS voc_freshdesk_voc;

DELETE FROM migrations.applied WHERE name = '083_m6_freshdesk_voc';

COMMIT;
