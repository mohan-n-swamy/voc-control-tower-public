-- 137_training_event_natural_key_dedup.down.sql
-- Restore the old (specialist_id, course_id) unique index. CANNOT resurrect the
-- 1856 deleted duplicate rows — deletion is irreversible (a re-run of
-- training_sheet_sync will re-fetch current sheet state into the new natural key).
BEGIN;
DROP INDEX IF EXISTS training.idx_training_event_natural;
DROP INDEX IF EXISTS training.idx_training_event_course_id_incomplete;
CREATE UNIQUE INDEX idx_training_event_natural
    ON training.event (specialist_id, course_id);
DELETE FROM migrations.applied WHERE name = '137_training_event_natural_key_dedup';
COMMIT;
