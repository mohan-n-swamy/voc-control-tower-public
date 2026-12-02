-- 123_hub_org_ranked_grants.sql
-- 2026-05-19 — voc_hub_org needs read access to atomic metric sources
-- so /v1/hubs/ranked can aggregate nps/journey/penalty data at hub level.
--
-- Previous migrations granted SELECT on individual tables (e.g. mig 055 line 97
-- gave voc_hub_org SELECT on nps.response) but the schema USAGE grant was
-- scoped only to the owning role. Without USAGE on the schema, SELECT on the
-- table inside still raises "permission denied for schema X".
--
-- This migration adds the missing USAGE + SELECT pieces for voc_hub_org to
-- read the atomic substrate for hub aggregation.

BEGIN;

-- 1. nps schema — voc_hub_org already had SELECT on nps.response (mig 055)
--    but lacked USAGE on the schema.
GRANT USAGE ON SCHEMA nps TO voc_hub_org;

-- 2. request_journey schema — needed for ontime_pct aggregation.
GRANT USAGE ON SCHEMA request_journey TO voc_hub_org;
GRANT SELECT ON request_journey.journey TO voc_hub_org;

-- 3. penalty schema — needed for penalties-per-member-per-month metric.
GRANT USAGE ON SCHEMA penalty TO voc_hub_org;
GRANT SELECT ON penalty.event TO voc_hub_org;

-- 4. specialist schema — voc_hub_org needs to read specialist.master to filter
--    active FieldSpecialist and JOIN to hub_id. The hub_org.hub_specialists view used
--    by /hub/{id}/specialist already implicitly relies on specialist.master, but
--    the hubs/ranked SQL queries specialist.master directly.
GRANT USAGE ON SCHEMA specialist TO voc_hub_org;
GRANT SELECT ON specialist.master TO voc_hub_org;

INSERT INTO migrations.applied(name) VALUES ('123_hub_org_ranked_grants') ON CONFLICT DO NOTHING;

COMMIT;
