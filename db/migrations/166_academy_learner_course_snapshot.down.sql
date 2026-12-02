BEGIN;

DROP TABLE IF EXISTS TrainingAcademy.learner_course_snapshot;

-- Restore the pre-166 privilege state for the sync role (no TrainingAcademy access).
REVOKE SELECT ON TrainingAcademy.course_config,
                 TrainingAcademy.training_matrix,
                 TrainingAcademy.learner_exclusion_list
    FROM voc_training;
REVOKE USAGE ON SCHEMA TrainingAcademy FROM voc_training;

DELETE FROM migrations.applied WHERE name = '166_academy_learner_course_snapshot';

COMMIT;
