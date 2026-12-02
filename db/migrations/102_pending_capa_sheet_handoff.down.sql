-- 102_pending_capa_sheet_handoff.down.sql
-- Rollback: M22 pilot MVP CAPA handoff row.
--
-- Reverses:
--   - target_tab column (CHECK + default)
--   - per-tab partial-unique index
--   - voc_orchestrator INSERT (target_tab) grant
--   - pending_capa partial index
--
-- WARNING: only safe if zero pending pending_capa rows exist. Run pre-check:
--   SELECT COUNT(*) FROM voc_complaints.sheet_write_queue
--    WHERE target_tab='pending_capa' AND appended_at IS NULL;

BEGIN;

DELETE FROM migrations.applied
WHERE name = '102_pending_capa_sheet_handoff';

DROP INDEX IF EXISTS voc_complaints.idx_sheet_queue_pending_capa;

REVOKE INSERT (target_tab) ON voc_complaints.sheet_write_queue FROM voc_orchestrator;

DROP INDEX IF EXISTS voc_complaints.idx_sheet_queue_unique;

CREATE UNIQUE INDEX idx_sheet_queue_unique
    ON voc_complaints.sheet_write_queue (voc_case_id)
    WHERE appended_at IS NULL;

ALTER TABLE voc_complaints.sheet_write_queue
    DROP COLUMN IF EXISTS target_tab;

COMMIT;
