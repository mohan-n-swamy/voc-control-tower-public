-- 148_academy_schema_and_config_seed.down.sql — refuses provenance loss
-- Mirrors the 147_dossier_synthesis_audit.down.sql guard pattern.
BEGIN;

DO $do$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM migrations.applied WHERE name = '148_academy_schema_and_config_seed'
    ) THEN
        RAISE EXCEPTION 'migration 148 rollback refused: ownership marker is missing';
    END IF;
    -- v1 "SEE" tables are read-only config + empty logs; the only durable WRITE
    -- surfaces (trainer_feedback, published_report_snapshot, nudge_send_log) are
    -- v1.1/v1.2 features and must be empty at v1 rollback time.
    IF EXISTS (SELECT 1 FROM TrainingAcademy.trainer_feedback LIMIT 1) THEN
        RAISE EXCEPTION 'migration 148 rollback refused: trainer_feedback contains durable ratings';
    END IF;
    IF EXISTS (SELECT 1 FROM TrainingAcademy.published_report_snapshot LIMIT 1) THEN
        RAISE EXCEPTION 'migration 148 rollback refused: published_report_snapshot contains frozen reports';
    END IF;
    IF EXISTS (SELECT 1 FROM TrainingAcademy.nudge_send_log LIMIT 1) THEN
        RAISE EXCEPTION 'migration 148 rollback refused: nudge_send_log contains send history';
    END IF;
END
$do$;

DROP TABLE IF EXISTS TrainingAcademy.trainer_registry;
DROP TABLE IF EXISTS TrainingAcademy.trainer_feedback;
DROP TABLE IF EXISTS TrainingAcademy.published_report_snapshot;
DROP TABLE IF EXISTS TrainingAcademy.nudge_send_log;
DROP TABLE IF EXISTS TrainingAcademy.learner_exclusion_list;
DROP TABLE IF EXISTS TrainingAcademy.training_matrix;
DROP TABLE IF EXISTS TrainingAcademy.course_config;

DROP SCHEMA IF EXISTS TrainingAcademy CASCADE;

DELETE FROM migrations.applied WHERE name = '148_academy_schema_and_config_seed';

COMMIT;
