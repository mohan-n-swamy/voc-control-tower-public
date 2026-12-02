-- Reverses 093_m5_mple_module_event.sql
-- Drops training.mple_module_event (including indexes, sequences, grants)
-- and restores the sync_run_mode_check constraint to its pre-093 value set.
-- Safe to re-run: DROP ... IF EXISTS, constraint add is idempotent.

BEGIN;

-- 1. Drop the table (CASCADE drops indexes + FK refs automatically)
DROP TABLE IF EXISTS training.mple_module_event CASCADE;

-- 2. Restore sync_run.mode CHECK to the pre-093 set
--    (pre-093 values: 'full','incremental','csv','progress_only')
ALTER TABLE training.sync_run
    DROP CONSTRAINT IF EXISTS sync_run_mode_check;

ALTER TABLE training.sync_run
    ADD CONSTRAINT sync_run_mode_check
    CHECK (mode IN ('full','incremental','csv','progress_only'));

-- 3. Remove self-record from migrations ledger
DELETE FROM migrations.applied WHERE name = '093_m5_mple_module_event';

COMMIT;
