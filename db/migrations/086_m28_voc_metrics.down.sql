-- 086_m28_voc_metrics.down.sql
-- 2026-05-15  Rollback for M28 voc_metrics_dashboard v1-slim.
--
-- DROPs schema + role. Idempotent — safe to re-run.
--
-- WARNING: this wipes all rollup data. Re-compute via worker after restore.

BEGIN;

DROP SCHEMA IF EXISTS voc_metrics CASCADE;

DO $do$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_metrics_writer') THEN
        -- Drop any default-privilege overrides this role created.
        EXECUTE 'ALTER DEFAULT PRIVILEGES FOR ROLE voc_metrics_writer IN SCHEMA voc_metrics REVOKE ALL ON TABLES FROM voc_orchestrator';
        EXECUTE 'DROP ROLE voc_metrics_writer';
    END IF;
EXCEPTION WHEN OTHERS THEN
    -- Best-effort: if ALTER DEFAULT PRIVILEGES fails because schema is gone, ignore.
    NULL;
END$do$;

DELETE FROM migrations.applied WHERE name = '086_m28_voc_metrics';

COMMIT;
