-- 221 down — restore specialist_id as PK + FK to specialist_360.identity.
--
-- DATA LOSS BY DESIGN: rows with specialist_id IS NULL (trainers who are not
-- FieldSpecialist — 17 of the 22-trainer roster) CANNOT exist under the mig-148 shape
-- and are DELETED. Re-running the up migration + ops/seed-trainer-registry.sh
-- recreates them; anything hand-edited on those rows is gone.

BEGIN;

DELETE FROM TrainingAcademy.trainer_registry WHERE specialist_id IS NULL;

-- email back to the mig-206 shape: nullable, partial unique index
DROP INDEX IF EXISTS TrainingAcademy.trainer_registry_email_uq;
CREATE UNIQUE INDEX trainer_registry_email_uq
  ON TrainingAcademy.trainer_registry (lower(email))
  WHERE email IS NOT NULL;
ALTER TABLE TrainingAcademy.trainer_registry
  ALTER COLUMN email DROP NOT NULL;

-- surrogate PK out, natural PK back (ADD PRIMARY KEY re-imposes NOT NULL)
ALTER TABLE TrainingAcademy.trainer_registry
  DROP CONSTRAINT IF EXISTS trainer_registry_pkey;
ALTER TABLE TrainingAcademy.trainer_registry
  DROP COLUMN IF EXISTS trainer_id;
ALTER TABLE TrainingAcademy.trainer_registry
  DROP CONSTRAINT IF EXISTS trainer_registry_specialist_id_uq;
ALTER TABLE TrainingAcademy.trainer_registry
  ADD CONSTRAINT trainer_registry_pkey PRIMARY KEY (specialist_id);
-- safe: every surviving specialist_id was resolved FROM identity
ALTER TABLE TrainingAcademy.trainer_registry
  ADD CONSTRAINT trainer_registry_specialist_id_fkey
  FOREIGN KEY (specialist_id) REFERENCES specialist_360.identity(specialist_id) ON DELETE CASCADE;

DELETE FROM migrations.applied WHERE name = '221_trainer_registry_email_identity';

COMMIT;
