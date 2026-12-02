-- 179_migrate_role_mandatory_text_array.up.sql
-- 2026-07-26  TrainingAcademy LMS v3 — convert role_mandatory from positional boolean[] to named text[]
--
-- BACKGROUND:
-- The original role_mandatory was a positional boolean array:
--   [1] = specialist
--   [2] = RUNNER
--   [3] = CONNECTOR
--
-- This conversion replaces it with a named text array (e.g. {'specialist', 'RUNNER'})
-- to eliminate positional fragility (tenet: states-as-numbers, generalized to arrays).
--
-- RULE:
-- A row with role_mandatory = {true, false, true} becomes {'specialist', 'CONNECTOR'}.
-- A row with role_mandatory = {false, false, false} becomes {} (empty array).
-- A row with role_mandatory IS NULL remains NULL.
--
-- VERIFICATION (must return 0 before proceeding):
-- SELECT COUNT(*) FILTER (WHERE role_mandatory IS NOT NULL AND role_mandatory_v2 IS NULL)
-- FROM TrainingAcademy.course_config;
--
-- If the count is > 0, the conversion failed and the DOWN migration must be applied
-- to restore the original boolean[] column for manual repair.
--
-- Rollback: 179_migrate_role_mandatory_text_array.down.sql

BEGIN;

ALTER TABLE TrainingAcademy.course_config
  ADD COLUMN role_mandatory_v2 TEXT[];

-- Map positional [1]=specialist, [2]=RUNNER, [3]=CONNECTOR to named text array
UPDATE TrainingAcademy.course_config
  SET role_mandatory_v2 = ARRAY_CAT(
    CASE WHEN role_mandatory[1] THEN ARRAY['specialist'] ELSE ARRAY[]::TEXT[] END,
    ARRAY_CAT(
      CASE WHEN role_mandatory[2] THEN ARRAY['RUNNER'] ELSE ARRAY[]::TEXT[] END,
      CASE WHEN role_mandatory[3] THEN ARRAY['CONNECTOR'] ELSE ARRAY[]::TEXT[] END
    )
  )
  WHERE role_mandatory IS NOT NULL;

-- VERIFICATION GATE — abort if conversion failed
DO $$
DECLARE
  mismatch_count BIGINT;
BEGIN
  SELECT COUNT(*) FILTER (WHERE role_mandatory IS NOT NULL AND role_mandatory_v2 IS NULL)
  INTO mismatch_count
  FROM TrainingAcademy.course_config;

  IF mismatch_count > 0 THEN
    RAISE EXCEPTION
      'ABORT mig 179: % rows have non-NULL role_mandatory but NULL role_mandatory_v2. '
      'The conversion failed. Apply the DOWN migration and investigate before retrying.',
      mismatch_count;
  END IF;

  RAISE NOTICE 'Mig 179: conversion verified — all rows converted or NULL-preserved.';
END $$;

-- Safe to drop old column and rename the new one.
-- RENAME COLUMN cannot share an ALTER TABLE with any other action in Postgres:
-- `DROP COLUMN a, RENAME COLUMN b TO a` is a syntax error, not a no-op. The
-- spec carried the combined form and it failed on first execution against the
-- real database. Two statements.
ALTER TABLE TrainingAcademy.course_config
  DROP COLUMN role_mandatory;

ALTER TABLE TrainingAcademy.course_config
  RENAME COLUMN role_mandatory_v2 TO role_mandatory;

ALTER TABLE TrainingAcademy.course_config
  ALTER COLUMN role_mandatory SET DEFAULT ARRAY[]::TEXT[];

INSERT INTO migrations.applied(name)
VALUES ('179_migrate_role_mandatory_text_array')
    ON CONFLICT DO NOTHING;

COMMIT;
