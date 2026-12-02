-- 084_m24_rbac.down.sql
-- Rollback for 084_m24_rbac.sql
-- WARNING: drops rbac schema (cascades 3 tables) + role. All tier grants +
-- audit-log rows lost. Snapshot pg_dump before applying.

BEGIN;

-- Revoke consumer SELECTs on rbac.user_role before dropping the schema. Each
-- REVOKE is wrapped in an EXISTS-check so it's safe to run even if the role
-- was already dropped manually.
DO $do$
DECLARE
    consumer TEXT;
BEGIN
    FOREACH consumer IN ARRAY ARRAY[
        'voc_orchestrator','voc_specialist_360','voc_customer_360','voc_case_summary',
        'voc_aggregator','voc_freshdesk_voc','voc_telephony',
        'voc_social_ingest','voc_adhoc'
    ] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = consumer) THEN
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA rbac FROM %I', consumer);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA rbac FROM %I', consumer);
            EXECUTE format('REVOKE USAGE ON SCHEMA rbac FROM %I', consumer);
        END IF;
    END LOOP;
END$do$;

-- Drop schema cascades all tables, indexes, sequences inside it.
DROP SCHEMA IF EXISTS rbac CASCADE;

DROP ROLE IF EXISTS voc_rbac;

DELETE FROM migrations.applied WHERE name = '084_m24_rbac';

COMMIT;
