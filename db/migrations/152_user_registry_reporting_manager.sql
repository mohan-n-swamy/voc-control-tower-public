-- 152_user_registry_reporting_manager.sql — PW4: reporting manager on user_registry.
-- Adds the reporting_manager_id column (NULL = legitimately no manager, per PRD DG1;
-- never guessed, never coerced) and extends the user_registry_history.field_changed
-- CHECK so SCD2 rows can be emitted for manager changes. Feeds F34 (My Team) + F20/F35.
BEGIN;

ALTER TABLE training.user_registry
    ADD COLUMN IF NOT EXISTS reporting_manager_id TEXT;

-- Non-unique index: many reports share one manager; My-Team resolution filters on this.
CREATE INDEX IF NOT EXISTS idx_user_registry_reporting_manager
    ON training.user_registry (reporting_manager_id)
    WHERE reporting_manager_id IS NOT NULL;

-- Extend the field_changed CHECK (mig 060 lines 87-90) to admit 'reporting_manager_id'.
-- Postgres has no ALTER CONSTRAINT for CHECK content → DROP then ADD.
ALTER TABLE training.user_registry_history
    DROP CONSTRAINT IF EXISTS user_registry_history_field_changed_check;

ALTER TABLE training.user_registry_history
    ADD CONSTRAINT user_registry_history_field_changed_check CHECK (field_changed IN (
        'role','designation','department','zone','head_qtr','region',
        'phone_number','email','name','mple_user_id','reporting_manager_id'
    ));

INSERT INTO migrations.applied(name) VALUES ('152_user_registry_reporting_manager')
    ON CONFLICT DO NOTHING;

COMMIT;
