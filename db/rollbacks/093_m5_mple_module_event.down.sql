-- 093_m5_mple_module_event.down.sql
-- 2026-05-15 Rollback for 093_m5_mple_module_event.sql.
--
-- Drops the per-module training event table (new in v1.1) and reverts the
-- training.sync_run.mode CHECK constraint to the mig 060 set.
--
-- Side-effects: any rows in training.mple_module_event are LOST. The
-- worker `mple_module_sync.py` will fail with relation-does-not-exist
-- after this rollback (intended — disable the systemd timer first).

BEGIN;

-- Drop the new table (CASCADE handles FK from training.sync_run cleanly
-- if any sync_run_id is set — only the FK link is dropped, not sync_run rows).
DROP TABLE IF EXISTS training.mple_module_event CASCADE;

-- Revert CHECK constraint on training.sync_run.mode to the original set.
ALTER TABLE training.sync_run
    DROP CONSTRAINT IF EXISTS sync_run_mode_check;

ALTER TABLE training.sync_run
    ADD CONSTRAINT sync_run_mode_check
    CHECK (mode IN ('full','incremental','csv','progress_only'));

-- Unrecord
DELETE FROM migrations.applied WHERE name = '093_m5_mple_module_event';

COMMIT;
