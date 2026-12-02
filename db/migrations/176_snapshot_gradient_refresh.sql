-- 176_snapshot_gradient_refresh.sql
-- 2026-07-26  Snapshot gradient refresh — add is_latest_wave and avg_score_pct
--
-- Adds two columns to TrainingAcademy.learner_course_snapshot:
-- 1. is_latest_wave (BOOLEAN) — marks the latest assignment wave per (employee_code, training_name)
-- 2. avg_score_pct (NUMERIC) — average assessment score percentage (alias/copy of avg_assessment_score)
--
-- These columns enable the simplified _COURSE_LIST_SQL query (C6) that reads directly
-- from the snapshot without rebuilding ladder counts from wave reconciliation.
--
-- Rollback: 176_snapshot_gradient_refresh.down.sql
-- Depends: 166_academy_learner_course_snapshot (snapshot table exists)
--          169_academy_learner_course_snapshot_4tier (if applied, 4-tier ladder exists)
-- ============================================================================

BEGIN;

-- 1. Add is_latest_wave column
ALTER TABLE TrainingAcademy.learner_course_snapshot
    ADD COLUMN is_latest_wave BOOLEAN NOT NULL DEFAULT FALSE;

-- 2. Add avg_score_pct column (copy of avg_assessment_score)
ALTER TABLE TrainingAcademy.learner_course_snapshot
    ADD COLUMN avg_score_pct NUMERIC;

-- 3. Populate is_latest_wave: mark the row with MAX(assigned_at) per (employee_code, training_name)
UPDATE TrainingAcademy.learner_course_snapshot lcs
SET is_latest_wave = TRUE
WHERE (lcs.employee_code, lcs.training_name, lcs.assigned_at) IN (
    SELECT employee_code, training_name, MAX(assigned_at)
    FROM TrainingAcademy.learner_course_snapshot
    GROUP BY employee_code, training_name
);

-- 4. Populate avg_score_pct from avg_assessment_score
UPDATE TrainingAcademy.learner_course_snapshot
SET avg_score_pct = avg_assessment_score
WHERE avg_assessment_score IS NOT NULL;

-- 5. Create index on is_latest_wave for efficient filtering
CREATE INDEX idx_learner_course_snapshot_latest_wave
    ON TrainingAcademy.learner_course_snapshot (is_latest_wave)
    WHERE is_latest_wave = TRUE;

-- 6. Record migration
INSERT INTO migrations.applied(name)
VALUES ('176_snapshot_gradient_refresh')
ON CONFLICT DO NOTHING;

COMMIT;
