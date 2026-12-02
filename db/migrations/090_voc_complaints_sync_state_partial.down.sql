-- 090_voc_complaints_sync_state_partial.down.sql
-- Revert the CHECK enum back to the pre-090 set (ok/error/running).
-- WARNING: any rows currently holding last_run_status='partial' will block
-- the constraint re-add — set them to 'error' first if migrating down.

BEGIN;

ALTER TABLE voc_complaints.sync_state
    DROP CONSTRAINT IF EXISTS sync_state_last_run_status_check;

ALTER TABLE voc_complaints.sync_state
    ADD CONSTRAINT sync_state_last_run_status_check
    CHECK (last_run_status = ANY (ARRAY[
        'ok'::text,
        'error'::text,
        'running'::text
    ]));

DELETE FROM migrations.applied
    WHERE name = '090_voc_complaints_sync_state_partial';

COMMIT;
