-- 172_cdr_import_row_stt_dead_letter.down.sql
-- Rollback: drop the dead-letter column (backfill falls back to re-selecting
-- failed rows — prior behavior).

BEGIN;

ALTER TABLE cdr.import_row
    DROP COLUMN IF EXISTS stt_download_failed_at;

DELETE FROM migrations.applied
WHERE name = '172_cdr_import_row_stt_dead_letter';

COMMIT;
