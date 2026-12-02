-- 091_rbac_access_log_grants.sql
-- 2026-05-15  Pass-1 P1 carryover: log_access() exported but never called.
--             Wiring it on PII-bearing read routes requires every reading
--             service role to be able to INSERT into rbac.access_log.
--
-- Before this migration, mig 084_m24_rbac granted INSERT only to:
--   - voc_rbac (sole writer on rbac.*)
--   - voc_orchestrator (the role voc-complaints-api connects as)
--
-- Other read services connect as their own role (defence-in-depth from the
-- M16 single-writer canon). They must also be able to INSERT audit rows
-- when they reveal PII to the caller. Without this, log_access() would
-- raise `permission denied for table access_log` at runtime.
--
-- Per docker-compose.yml the affected roles are:
--   - voc_case_summary   (case-summary-api)
--   - voc_freshdesk_recent (freshdesk_recent_api — DATABASE_URL was
--     voc_orchestrator in some envs but the worker uses
--     voc_freshdesk_recent; this is a defensive grant for both deploys)
--
-- customer_360_api uses voc_orchestrator (already covered by mig 084).
-- voc_complaints_api uses voc_orchestrator (already covered by mig 084).
--
-- Idempotent — re-runnable. Defensive existence guard mirrors mig 084 §6.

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
            EXECUTE format('GRANT USAGE ON SCHEMA rbac TO %I', consumer);
            EXECUTE format('GRANT SELECT, INSERT ON rbac.access_log TO %I', consumer);
            EXECUTE format(
                'GRANT USAGE ON ALL SEQUENCES IN SCHEMA rbac TO %I',
                consumer
            );
        END IF;
    END LOOP;
END$do$;

INSERT INTO migrations.applied(name)
    VALUES ('091_rbac_access_log_grants')
    ON CONFLICT DO NOTHING;

COMMIT;
