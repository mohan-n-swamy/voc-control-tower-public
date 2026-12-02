-- Rollback 156: refuse to orphan retained photo bytes. The table may be
-- removed only while empty; volume bytes remain intentionally untouched.

BEGIN;

DO $do$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM migrations.applied
         WHERE name = '156_academy_learner_photo'
    ) THEN
        RAISE EXCEPTION 'migration 156 rollback refused: ownership marker is missing';
    END IF;
    IF EXISTS (SELECT 1 FROM TrainingAcademy.learner_photo LIMIT 1) THEN
        RAISE EXCEPTION 'migration 156 rollback refused: learner photo metadata exists';
    END IF;
END
$do$;

REVOKE SELECT, INSERT, UPDATE
    ON TrainingAcademy.learner_photo
    FROM voc_orchestrator;

DROP TABLE TrainingAcademy.learner_photo;

DELETE FROM migrations.applied
WHERE name = '156_academy_learner_photo';

COMMIT;
