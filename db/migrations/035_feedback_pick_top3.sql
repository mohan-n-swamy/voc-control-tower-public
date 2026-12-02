-- ============================================================
-- 035_feedback_pick_top3.sql — switch specialist.feedback_pick to 3-best/3-worst final-state model
-- ============================================================
-- BACKGROUND
--   Original schema (029): one row per (specialist_id, kind, picked_at::date).
--     UNIQUE INDEX idx_feedback_pick_daily enforced one refresh per day per kind.
--     Worker also queried nps.callback_queue + nps.extraction — but extraction
--     has 0 rows (manual STT) so worker was failing silently with "no_feedback".
--
--   New model (035 + worker rewrite):
--     - rank 1..3 per (specialist_id, kind) — top-3 best, top-3 worst.
--     - Idempotent rebuild semantics: DELETE+INSERT 6 rows per FieldSpecialist.
--     - Source switched to specialist.event (event_type='nps_comment_extract').
--
-- IDEMPOTENT
--   Uses IF EXISTS / IF NOT EXISTS guards. Re-running this migration on an
--   already-migrated database is a no-op (no DROP-then-CREATE thrash).
--
-- BACKWARD COMPATIBLE
--   `rank` column has DEFAULT 1 so any pre-existing reader that selects without
--   filtering on rank continues to work (picks row with rank=1 implicitly when
--   reading "the" best/worst quote, which matches single-pick semantics).
--
-- V-gate (post-apply):
--   \d specialist.feedback_pick  →  rank column present
--   SELECT indexdef FROM pg_indexes WHERE indexname='idx_feedback_pick_rank';
--   SELECT 1 FROM pg_indexes WHERE indexname='idx_feedback_pick_daily';  -- 0 rows
-- ============================================================

BEGIN;

-- Drop the legacy per-day UNIQUE index.
DROP INDEX IF EXISTS specialist.idx_feedback_pick_daily;

-- Add rank column (1..3) with default 1 for any pre-existing rows.
ALTER TABLE specialist.feedback_pick
    ADD COLUMN IF NOT EXISTS rank INT NOT NULL DEFAULT 1;

-- CHECK constraint — Postgres has no idempotent ADD CONSTRAINT, so guard via catalog lookup.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'specialist.feedback_pick'::regclass
          AND conname = 'feedback_pick_rank_check'
    ) THEN
        ALTER TABLE specialist.feedback_pick
            ADD CONSTRAINT feedback_pick_rank_check CHECK (rank BETWEEN 1 AND 3);
    END IF;
END$$;

-- New UNIQUE — top-3 enforcement: at most one row per (specialist_id, kind, rank).
CREATE UNIQUE INDEX IF NOT EXISTS idx_feedback_pick_rank
    ON specialist.feedback_pick (specialist_id, kind, rank);

COMMIT;

-- ============================================================
-- Post-migration sanity (run manually after applying)
-- ============================================================
--   SELECT COUNT(*) FROM specialist.feedback_pick;                                          -- pre-rebuild
--   SELECT indexdef FROM pg_indexes WHERE indexname IN
--     ('idx_feedback_pick_daily', 'idx_feedback_pick_rank', 'idx_feedback_pick_specialist');
--   -- expected: 'idx_feedback_pick_daily' returns 0 rows; other two return 1 each.
