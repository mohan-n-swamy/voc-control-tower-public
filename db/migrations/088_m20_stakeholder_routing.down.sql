-- 088_m20_stakeholder_routing.down.sql
-- 2026-05-15  Rollback for M20 stakeholder_routing v1.
--
-- DROPs schema + role. Idempotent — safe to re-run.
--
-- WARNING: this wipes all routing rules + notification audit + unmatched-event
-- log. notification_log + unmatched_event rows are unrecoverable.

BEGIN;

-- Revoke voc_orchestrator grants before dropping schema (cleanest path).
DO $do$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_orchestrator')
       AND EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'stakeholder_routing')
    THEN
        EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA stakeholder_routing FROM voc_orchestrator';
        EXECUTE 'REVOKE ALL ON ALL SEQUENCES IN SCHEMA stakeholder_routing FROM voc_orchestrator';
        EXECUTE 'REVOKE USAGE ON SCHEMA stakeholder_routing FROM voc_orchestrator';
    END IF;
END$do$;

DROP SCHEMA IF EXISTS stakeholder_routing CASCADE;

DO $do$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_routing') THEN
        -- Drop cross-schema READ grants that voc_routing held.
        IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'voc_complaints') THEN
            EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA voc_complaints FROM voc_routing';
            EXECUTE 'REVOKE USAGE ON SCHEMA voc_complaints FROM voc_routing';
        END IF;
        EXECUTE 'DROP ROLE voc_routing';
    END IF;
EXCEPTION WHEN OTHERS THEN
    NULL;
END$do$;

DELETE FROM migrations.applied WHERE name = '088_m20_stakeholder_routing';

COMMIT;
