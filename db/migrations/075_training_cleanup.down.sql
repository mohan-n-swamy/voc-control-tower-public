-- 075_training_cleanup.down.sql
-- Reverse: re-grant writes to voc_orchestrator + restore old UNIQUE.
-- WARNING: re-introduces NULL-collision UPSERT bug + breaks single-writer canon.

BEGIN;

GRANT INSERT, UPDATE, DELETE
    ON ALL TABLES IN SCHEMA training
    TO voc_orchestrator;

DROP INDEX IF EXISTS training.idx_training_event_natural;
CREATE UNIQUE INDEX idx_training_event_natural
    ON training.event (specialist_id, course_id, (COALESCE(started_at, assigned_at)));

DELETE FROM migrations.applied WHERE name = '075_training_cleanup';

COMMIT;
