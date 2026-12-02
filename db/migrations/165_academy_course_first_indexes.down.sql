BEGIN;
DROP INDEX IF EXISTS training.idx_mme_course_user_assignment;
DROP INDEX IF EXISTS training.idx_user_registry_lower_email;
DELETE FROM migrations.applied WHERE name = '165_academy_course_first_indexes';
COMMIT;
