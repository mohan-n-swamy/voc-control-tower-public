-- 149_training_extract_scores_from_payload.sql
-- 2026-07-17  TrainingAcademy Phase 0 / PW2 / F10 — extract score columns from raw_payload JSONB.
--
-- Adds three nullable INT columns to training.mple_module_event (mig 093):
--   score      — assessment score, 0..100 (CHECK-bounded). NULL when the module
--                is not scored (video / roleplay) or not yet attempted.
--   max_score  — module max score; may differ per module. NULL until Mple exposes it.
--   attempts   — attempt count for this (learner, module, assignment wave).
--
-- All three are ALSO present verbatim inside raw_payload JSONB (keyed
-- 'score' / 'maxScore' / 'attempts' per LLD §7 Mig 149 + DG2). This migration
-- promotes them to first-class columns so the Ladder SQL (lld.md §2.1) and the
-- /learner, /trainings, /departments read paths can filter/aggregate without a
-- JSONB probe per row.
--
-- Backfill is a SEPARATE worker (src/workers/backfill_scores.py) — this DDL is
-- schema-only, fast, and non-blocking (nullable columns, no table rewrite).
--
-- Idiom: copies mig 093 (the table's own creator) — BEGIN/COMMIT,
-- IF NOT EXISTS guards, partial indexes, migrations.applied self-record.
-- Single-writer canon is unchanged: voc_training already owns this table.

BEGIN;

-- ===========================================================================
-- 1. Columns (idempotent; safe to re-run)
-- ===========================================================================
ALTER TABLE training.mple_module_event
    ADD COLUMN IF NOT EXISTS score     INT CHECK (score >= 0 AND score <= 100),
    ADD COLUMN IF NOT EXISTS max_score INT,
    ADD COLUMN IF NOT EXISTS attempts  INT;

COMMENT ON COLUMN training.mple_module_event.score IS
    'Assessment score 0..100 (CHECK-bounded). NULL for unscored modules '
    '(video/roleplay) or not-yet-attempted assessments. Promoted from '
    'raw_payload->>''score'' by backfill_scores.py and by the daily '
    'mple_module_sync worker once Mple exposes the field (data gap DG2).';

COMMENT ON COLUMN training.mple_module_event.max_score IS
    'Module max score; may differ per module. Promoted from '
    'raw_payload->>''maxScore''. NULL until Mple exposes it.';

COMMENT ON COLUMN training.mple_module_event.attempts IS
    'Attempt count for this (learner, module, assigned_at wave). Promoted '
    'from raw_payload->>''attempts''. Used by F5/F6 drill-down (attempts_total).';

-- ===========================================================================
-- 2. Indexes — chosen for the LLD ladder read paths
--    idx_mme_score        : LLD §2.1 rollup — per-training score distribution
--                           + Capability shortlist sort. Partial (score NOT NULL)
--                           so unscored rows never bloat it.
--    idx_mme_assigned_at  : monthly-bucket + velocity scans (lld.md §1.3, §4).
-- ===========================================================================
CREATE INDEX IF NOT EXISTS idx_mme_score
    ON training.mple_module_event (training_name, score DESC)
    WHERE score IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_mme_assigned_at
    ON training.mple_module_event (assigned_at DESC);

-- ===========================================================================
-- 3. Self-record (mig 093 / mig 060 idiom — idempotent)
-- ===========================================================================
INSERT INTO migrations.applied(name)
    VALUES ('149_training_extract_scores_from_payload')
    ON CONFLICT DO NOTHING;

COMMIT;
