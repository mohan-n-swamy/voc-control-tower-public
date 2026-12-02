-- 047_request_journey_grant_specialist_select.sql
-- 2026-05-13  M3 Phase 1A fix-forward — voc_request_journey needs SELECT on
-- specialist.master + hub_org.hub for the post-load hub/city resolution pass.
-- ----------------------------------------------------------------------------

BEGIN;

GRANT USAGE ON SCHEMA specialist TO voc_request_journey;
GRANT SELECT ON specialist.master TO voc_request_journey;

INSERT INTO migrations.applied(name) VALUES ('047_request_journey_grant_specialist_select') ON CONFLICT DO NOTHING;

COMMIT;
