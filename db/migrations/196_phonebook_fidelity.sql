-- 196_phonebook_fidelity.sql
-- 2026-08-09  spec 213 — Phone Book fidelity: Slack handle + vehicles.
--
-- Additive only. No existing row is rewritten, no existing column changes type,
-- so an older people_api image keeps serving unchanged against this schema.
-- That is what makes the rollback cheap: an unused column and an empty table are
-- inert, and 196_phonebook_fidelity.down.sql is only needed if you want the
-- schema itself reverted.
--
-- Authz is unchanged. These are employee-owned fields sitting behind the same
-- owner-or-breakglass gate as every other people_profile column
-- (routes_write._is_owner_or_breakglass). RBAC tier grants NOTHING here — see
-- CLAUDE.md "People surface", locked 2026-08-06.
--
-- Probe evidence (P0, 2026-08-09, run before this file was written):
--   - voc_people holds DELETE,INSERT,SELECT,UPDATE on people_profile.profile,
--     so the grant below matches the role the API actually connects as.
--   - regexp_replace and upper are both IMMUTABLE, so the GENERATED ... STORED
--     column below is legal. If either were not, plate search would have needed
--     a trigger instead and this design would be wrong.
--   Skipping that probe is what cost M12 W3 four post-migration failures.

BEGIN;

ALTER TABLE people_profile.profile
  ADD COLUMN slack_handle text;

COMMENT ON COLUMN people_profile.profile.slack_handle IS
  'Employee-owned Slack handle, no leading @. Self-filled, spec 213.';

-- Plate-to-owner lookup, so a blocked ramp can be traced to a person.
--
-- THIS COLUMN SET IS A BOUNDARY (prd.md §Non-goals). It holds plate, type,
-- owner and audit. It must NEVER gain a sighting timestamp, a location, a gate
-- or camera event, a parking slot, or movement history: that would turn a
-- directory field into vehicle tracking, which is a different product with a
-- different consent basis. ops/data-quality-check.sh asserts this exact column
-- set and fails on any addition (G-guard people_vehicle_column_set, C8).
CREATE TABLE people_profile.vehicle (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_id         bigint NOT NULL
                      REFERENCES people.employee(person_id) ON DELETE CASCADE,
  plate             text NOT NULL,
  -- Search key. The TS side (normalisePlate, C11) must produce the same string
  -- for the same input, or a plate the user can see is not findable (R17).
  plate_normalised  text GENERATED ALWAYS AS
                      (upper(regexp_replace(plate, '[^A-Za-z0-9]', '', 'g'))) STORED,
  kind              text NOT NULL CHECK (kind IN (
                      'CAR',
                      'TWO WHEELER',
                      'CAR, FAMILY',
                      'TWO WHEELER, FAMILY',
                      'CAR, SPOUSE')),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  updated_by_email  text NOT NULL
);

COMMENT ON TABLE people_profile.vehicle IS
  'Employee-owned vehicle plates, spec 213. Plate, type, owner, audit ONLY. '
  'No sightings, locations, gate events, parking slots or movement history.';

CREATE INDEX idx_pp_vehicle_person ON people_profile.vehicle(person_id);
CREATE INDEX idx_pp_vehicle_plate  ON people_profile.vehicle(plate_normalised);

-- The same DML grant migration 195 gave the other people_profile tables.
-- Without it every vehicle write fails at the database rather than at the gate.
GRANT SELECT, INSERT, UPDATE, DELETE ON people_profile.vehicle TO voc_people;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA people_profile TO voc_people;

-- Self-register. ops/migrate.sh READS migrations.applied as its idempotency
-- gate but never writes it, so a migration that omits this line is re-applied
-- on every run and fails on the second (ADD COLUMN is not idempotent).
INSERT INTO migrations.applied(name) VALUES ('196_phonebook_fidelity')
  ON CONFLICT DO NOTHING;

COMMIT;
