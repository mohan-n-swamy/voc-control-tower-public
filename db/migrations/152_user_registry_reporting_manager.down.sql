-- 152_user_registry_reporting_manager.down.sql — rollback only when no durable SCD2
-- reporting-manager history exists (guard idiom per 145_voc_capa_bridge.down.sql).
BEGIN;

DO $do$
DECLARE
    has_mgr_rows BOOLEAN;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM migrations.applied WHERE name = '152_user_registry_reporting_manager'
    ) THEN
        RAISE EXCEPTION 'migration 148 rollback refused: ownership marker is missing';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM training.user_registry_history
        WHERE field_changed = 'reporting_manager_id'
        LIMIT 1
    ) THEN
        RAISE EXCEPTION
            'migration 148 rollback refused: user_registry_history contains durable reporting_manager_id SCD2 rows';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM training.user_registry
        WHERE reporting_manager_id IS NOT NULL
        LIMIT 1
    ) THEN
        RAISE EXCEPTION
            'migration 148 rollback refused: user_registry contains durable reporting_manager_id values';
    END IF;
END
$do$;

-- Restore the original mig-060 CHECK (without 'reporting_manager_id').
ALTER TABLE training.user_registry_history
    DROP CONSTRAINT IF EXISTS user_registry_history_field_changed_check;

ALTER TABLE training.user_registry_history
    ADD CONSTRAINT user_registry_history_field_changed_check CHECK (field_changed IN (
        'role','designation','department','zone','head_qtr','region',
        'phone_number','email','name','mple_user_id'
    ));

DROP INDEX IF EXISTS training.idx_user_registry_reporting_manager;

ALTER TABLE training.user_registry
    DROP COLUMN IF EXISTS reporting_manager_id;

DELETE FROM migrations.applied WHERE name = '152_user_registry_reporting_manager';

COMMIT;
