-- Reverses 160_training_sync_truth.sql.  Historical base columns are untouched.

BEGIN;

ALTER TABLE training.sync_run
    DROP CONSTRAINT IF EXISTS training_sync_run_counts_check,
    DROP CONSTRAINT IF EXISTS training_sync_run_scope_check,
    DROP COLUMN IF EXISTS users_not_found,
    DROP COLUMN IF EXISTS users_succeeded,
    DROP COLUMN IF EXISTS users_expected,
    DROP COLUMN IF EXISTS run_scope;

DELETE FROM migrations.applied WHERE name = '160_training_sync_truth';

COMMIT;
