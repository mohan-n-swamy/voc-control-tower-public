-- 192_training_code_migration_select_grants.down.sql

BEGIN;

REVOKE SELECT ON TrainingAcademy.learner_photo           FROM voc_training;
REVOKE SELECT ON TrainingAcademy.learner_exclusion_list  FROM voc_training;
REVOKE SELECT ON TrainingAcademy.learner_course_snapshot FROM voc_training;

COMMIT;
