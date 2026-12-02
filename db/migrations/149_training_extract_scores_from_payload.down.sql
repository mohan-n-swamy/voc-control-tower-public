-- 149_training_extract_scores_from_payload.down.sql
-- 2026-07-17  rollback for 149_training_extract_scores_from_payload.sql
--
-- Drops the two indexes and the three promoted columns from
-- training.mple_module_event. Safe to re-run: IF EXISTS throughout.
--
-- Data note: the raw score/maxScore/attempts values REMAIN inside raw_payload
-- JSONB (mig 093), so this rollback loses no upstream truth — only the
-- first-class columns + their rollup indexes. Re-running 149 + backfill_scores
-- fully reconstructs them.

BEGIN;

DROP INDEX IF EXISTS training.idx_mme_score;
DROP INDEX IF EXISTS training.idx_mme_assigned_at;

ALTER TABLE training.mple_module_event
    DROP COLUMN IF EXISTS score,
    DROP COLUMN IF EXISTS max_score,
    DROP COLUMN IF EXISTS attempts;

DELETE FROM migrations.applied
    WHERE name = '149_training_extract_scores_from_payload';

COMMIT;
