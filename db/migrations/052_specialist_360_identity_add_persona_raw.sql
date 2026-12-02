-- 052_specialist_360_identity_add_persona_raw.sql
-- 2026-05-13  M4 identity — add persona_raw (passthrough of specialist.PERSONA)
--
-- Source: STAGING.PROD_DISPATCH_API.specialist.PERSONA (TEXT, nullable).
-- Current observed values (active FieldSpecialist): specialist (620), NULL (462),
-- CONNECTOR (3), RUNNER (1). Composite role_type derived at API read
-- (JOIN hub_org.hub for at_home/occ + HMO reverse-lookup) — NOT stored.

BEGIN;

ALTER TABLE specialist_360.identity
  ADD COLUMN IF NOT EXISTS persona_raw TEXT;

CREATE INDEX IF NOT EXISTS idx_identity_persona
  ON specialist_360.identity (persona_raw) WHERE persona_raw IS NOT NULL;

INSERT INTO migrations.applied(name) VALUES ('052_specialist_360_identity_add_persona_raw') ON CONFLICT DO NOTHING;

COMMIT;
