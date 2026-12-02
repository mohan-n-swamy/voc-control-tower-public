-- 074_training_event_grants.down.sql
-- Reverse the GRANTs on pre-existing training.* tables.
-- WARNING: voc_training worker will lose write access; ingest will fail.

BEGIN;

REVOKE INSERT, UPDATE, DELETE, REFERENCES, TRIGGER
    ON training.event,
       training.ingest_run,
       training.sync_run,
       training.snapshot,
       training.snapshot_history,
       training.user_registry,
       training.user_registry_history
    FROM voc_training;

REVOKE SELECT ON ALL TABLES IN SCHEMA training FROM voc_orchestrator;

DELETE FROM migrations.applied WHERE name = '074_training_event_grants';

COMMIT;
