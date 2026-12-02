-- 191_training_code_migration_grants.up.sql
-- 2026-08-05  MPLE employee-code migration — grants for voc_training
--
-- BACKGROUND:
-- MPLE occasionally changes a user's employeeCode while keeping the stable
-- mple_user_id (observed 2026-07/08: 490→0490 Learner Gamma, 627→0627,
-- 1490→1355). The registry sync's collision guard skipped these rows every
-- run, so the full-sync sweep deactivated them and they vanished from the
-- TrainingAcademy learner spine.
--
-- The sync worker (role voc_training) now migrates the employee_code in
-- place, re-keying all rows keyed by the old code. It already holds full
-- rights on training.*; this migration adds the missing UPDATE on the
-- TrainingAcademy tables it must re-key.
--
-- Rollback: 191_training_code_migration_grants.down.sql

BEGIN;

GRANT UPDATE ON TrainingAcademy.learner_photo            TO voc_training;
GRANT UPDATE ON TrainingAcademy.learner_course_snapshot  TO voc_training;
GRANT UPDATE ON TrainingAcademy.learner_exclusion_list   TO voc_training;

INSERT INTO migrations.applied(name) VALUES ('191_training_code_migration_grants') ON CONFLICT DO NOTHING;

COMMIT;
