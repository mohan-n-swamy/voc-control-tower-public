-- 192_training_code_migration_select_grants.up.sql
-- 2026-08-05  Employee-code migration — SELECT grants for voc_training
--
-- BACKGROUND:
-- Mig 191 granted UPDATE on the three TrainingAcademy tables the code-migration
-- re-keys, but an UPDATE ... WHERE employee_code = %s also reads the column,
-- which requires SELECT. First prod run failed with
-- "permission denied for table learner_photo".
--
-- Rollback: 192_training_code_migration_select_grants.down.sql

BEGIN;

GRANT SELECT ON TrainingAcademy.learner_photo           TO voc_training;
GRANT SELECT ON TrainingAcademy.learner_exclusion_list  TO voc_training;
GRANT SELECT ON TrainingAcademy.learner_course_snapshot TO voc_training;

INSERT INTO migrations.applied(name) VALUES ('192_training_code_migration_select_grants') ON CONFLICT DO NOTHING;

COMMIT;
