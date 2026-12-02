-- 196_phonebook_fidelity.down.sql — rollback spec 213 Phone Book fidelity.
--
-- Drops the vehicle table and the slack_handle column. Both carry employee-
-- entered data that exists nowhere else: pg_dump the table and the column
-- FIRST if real rows exist.
--
-- You almost certainly do not need this. Migration 196 is additive only, so an
-- older people_api image serves correctly against the new schema; an unused
-- column and an empty table are inert. Reverting the SERVICE is the rollback.
-- Reverting the SCHEMA is only for undoing the migration itself.
--
-- No ${...} placeholders — apply with plain psql -f (no envsubst needed).

BEGIN;

DROP TABLE IF EXISTS people_profile.vehicle;

ALTER TABLE people_profile.profile
  DROP COLUMN IF EXISTS slack_handle;

DELETE FROM migrations.applied WHERE name = '196_phonebook_fidelity';

COMMIT;
