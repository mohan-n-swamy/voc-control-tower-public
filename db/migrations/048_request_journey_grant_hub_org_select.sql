-- 048_request_journey_grant_hub_org_select.sql
-- 2026-05-13 fix-forward — voc_request_journey needs SELECT on hub_org.hub
-- for the post-load hub/city/channel resolution pass in request_journey_sync.

BEGIN;

GRANT USAGE ON SCHEMA hub_org TO voc_request_journey;
GRANT SELECT ON hub_org.hub TO voc_request_journey;
GRANT SELECT ON hub_org.city TO voc_request_journey;

INSERT INTO migrations.applied(name) VALUES ('048_request_journey_grant_hub_org_select') ON CONFLICT DO NOTHING;

COMMIT;
