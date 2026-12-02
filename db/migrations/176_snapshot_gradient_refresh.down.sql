-- 176_snapshot_gradient_refresh.down.sql
-- Rollback: remove is_latest_wave and avg_score_pct columns

BEGIN;

ALTER TABLE TrainingAcademy.learner_course_snapshot
    DROP COLUMN IF EXISTS is_latest_wave;

ALTER TABLE TrainingAcademy.learner_course_snapshot
    DROP COLUMN IF EXISTS avg_score_pct;

DELETE FROM migrations.applied
WHERE name = '176_snapshot_gradient_refresh';

COMMIT;
