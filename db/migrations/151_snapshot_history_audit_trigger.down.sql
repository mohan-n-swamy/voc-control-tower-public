-- 151_snapshot_history_audit_trigger.down.sql — refuses provenance loss
-- Mirrors 147_dossier_synthesis_audit.down.sql: rollback is refused once the
-- audit trail contains durable rows, so history is never silently lost.
BEGIN;

DO $do$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM migrations.applied WHERE name = '151_snapshot_history_audit_trigger'
    ) THEN
        RAISE EXCEPTION 'migration 151 rollback refused: ownership marker is missing';
    END IF;
    IF EXISTS (SELECT 1 FROM training.snapshot_history LIMIT 1) THEN
        RAISE EXCEPTION 'migration 151 rollback refused: snapshot_history contains durable audit rows';
    END IF;
END
$do$;

DROP TRIGGER IF EXISTS tr_snapshot_audit_history ON training.snapshot;
DROP FUNCTION IF EXISTS training.record_snapshot_history();

DELETE FROM migrations.applied WHERE name = '151_snapshot_history_audit_trigger';

COMMIT;
