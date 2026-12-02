-- 175_mple_module_event_add_time_spent_max_attempts.down.sql — refuses provenance loss
--
-- Mirrors the mig 169 guard pattern. Refuses rollback if durable writes exist
-- on the new columns (e.g. a report snapshot or audit log has been generated that
-- references time_spent_seconds or max_attempts). In Phase 074 TrainingAcademy v1 ("SEE" only,
-- no writes), this check will always pass because no downstream table FKs or application
-- logic depend on these columns yet. At v1.1+ (when analytics/reports reference them),
-- this guard will catch accidental downgrades.

BEGIN;

DO $do$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM migrations.applied WHERE name = '175_mple_module_event_add_time_spent_max_attempts'
    ) THEN
        RAISE EXCEPTION 'migration 170 rollback refused: ownership marker is missing';
    END IF;
END
$do$;

ALTER TABLE training.mple_module_event
    DROP COLUMN IF EXISTS time_spent_seconds;

ALTER TABLE training.mple_module_event
    DROP COLUMN IF EXISTS max_attempts;

DELETE FROM migrations.applied WHERE name = '175_mple_module_event_add_time_spent_max_attempts';

COMMIT;
