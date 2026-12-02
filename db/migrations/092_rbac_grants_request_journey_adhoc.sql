-- =============================================================================
-- 092 — rbac grants for voc_request_journey + voc_adhoc (Pass-3 PII guard)
-- =============================================================================
-- Pass-3 Axis 1 P0 + Axis 7 P1: log_access() in request_journey_api +
-- adhoc_api needs INSERT on rbac.access_log + SELECT on rbac.user_role.
--
-- voc_orchestrator already has both grants (mig 084 §6). adhoc_api uses
-- voc_orchestrator for reads so this is belt-and-braces for the writer
-- path. request_journey_api connects as voc_request_journey directly —
-- without this grant, log_access raises "permission denied for table
-- access_log".
--
-- Idempotent — uses IF EXISTS guard on role. Re-applies the 084 DO-block
-- pattern so SELECT on user_role survives even if 084's array list shifts.
-- =============================================================================

BEGIN;

DO $do$
DECLARE
    consumer TEXT;
BEGIN
    FOREACH consumer IN ARRAY ARRAY[
        'voc_request_journey','voc_adhoc'
    ] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = consumer) THEN
            EXECUTE format('GRANT USAGE ON SCHEMA rbac TO %I', consumer);
            EXECUTE format('GRANT SELECT          ON rbac.user_role  TO %I', consumer);
            EXECUTE format('GRANT SELECT, INSERT  ON rbac.access_log TO %I', consumer);
            EXECUTE format('GRANT USAGE ON ALL SEQUENCES IN SCHEMA rbac TO %I', consumer);
        END IF;
    END LOOP;
END$do$;

COMMIT;
