-- 221_trainer_registry_email_identity.sql
--
-- WHY THIS EXISTS. TrainingAcademy.trainer_registry (mig 148) made specialist_id the PK with
-- FOREIGN KEY REFERENCES specialist_360.identity — the schema assumed trainers are
-- FieldSpecialist. They are not: of Mohan's 22-trainer roster (2026-08-31), only 5 resolve
-- to an active identity row (deliberately-created test rows at that). The other 17
-- could never be registered, so V2-LOG's actor→trainer resolution
-- (training_log.py:_resolve_trainer, lower(email) match — mig 206 added the column)
-- returned 403 "not registered as trainer" for most of the training team.
--
-- WHAT IT DOES. Email becomes the identity; specialist_id becomes an optional link:
--   1. trainer_id BIGINT GENERATED ALWAYS AS IDENTITY — new surrogate PK
--   2. specialist_id: FK dropped, NOT NULL dropped, PK moved off it
--   3. UNIQUE constraint on specialist_id. DELIBERATE DEVIATION from the brief's
--      "UNIQUE ... WHERE NOT NULL": a plain UNIQUE constraint is semantically
--      identical in Postgres (NULLs are distinct) AND is required for
--      ON CONFLICT (specialist_id) arbiter inference — a partial index would not
--      match trainer_csv_sync's historical conflict target without a WHERE
--      clause. (That worker now conflicts on lower(email), but the constraint
--      keeps the invariant enforceable either way.)
--   4. email NOT NULL + the mig-206 unique index rebuilt WITHOUT its partial
--      predicate (email can no longer be NULL), so ON CONFLICT (lower(email))
--      infers it directly.
--
-- Dependents swept (repo grep + prod pg_constraint 2026-08-31): NO table holds a
-- FK to trainer_registry (trainer_feedback.trainer_id and intervention.trainer_id
-- store specialist ids without FKs). All reads join or filter on specialist_id, which
-- stays unique. Writers adjusted in this branch: trainer_csv_sync.py (email in
-- upsert, lower(email) arbiter), ops/seed-trainer-registry.sh (email-keyed).
--
-- Precondition: every existing row carries an email (mig 206 + seed script did);
-- the DO block aborts loudly if prod drifted.

BEGIN;

DO $$
DECLARE n BIGINT;
BEGIN
  SELECT count(*) INTO n FROM TrainingAcademy.trainer_registry WHERE email IS NULL OR email = '';
  IF n > 0 THEN
    RAISE EXCEPTION 'trainer_registry has % row(s) without email — backfill before 221', n;
  END IF;
END $$;

ALTER TABLE TrainingAcademy.trainer_registry
  ADD COLUMN IF NOT EXISTS trainer_id BIGINT GENERATED ALWAYS AS IDENTITY;

ALTER TABLE TrainingAcademy.trainer_registry
  DROP CONSTRAINT IF EXISTS trainer_registry_specialist_id_fkey;
ALTER TABLE TrainingAcademy.trainer_registry
  DROP CONSTRAINT IF EXISTS trainer_registry_pkey;
ALTER TABLE TrainingAcademy.trainer_registry
  ADD CONSTRAINT trainer_registry_pkey PRIMARY KEY (trainer_id);

ALTER TABLE TrainingAcademy.trainer_registry
  ALTER COLUMN specialist_id DROP NOT NULL;
ALTER TABLE TrainingAcademy.trainer_registry
  ADD CONSTRAINT trainer_registry_specialist_id_uq UNIQUE (specialist_id);

ALTER TABLE TrainingAcademy.trainer_registry
  ALTER COLUMN email SET NOT NULL;
DROP INDEX IF EXISTS TrainingAcademy.trainer_registry_email_uq;
CREATE UNIQUE INDEX trainer_registry_email_uq
  ON TrainingAcademy.trainer_registry (lower(email));

-- The identity column minted a new sequence; the single-writer role (mig 148
-- canon: voc_academy) needs it for INSERTs (trainer_csv_sync connects as it).
GRANT USAGE, SELECT ON SEQUENCE TrainingAcademy.trainer_registry_trainer_id_seq TO voc_academy;

INSERT INTO migrations.applied(name) VALUES ('221_trainer_registry_email_identity') ON CONFLICT DO NOTHING;

COMMIT;
