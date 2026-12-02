-- 181_regenerate_snapshot_4tier_ladder.up.sql
-- 2026-07-26  TrainingAcademy LMS v3 — regenerate learner_course_snapshot ladder_level under 4-tier scale
--
-- ⚠️ SUPERSEDES MIGRATION 177 — DIFFERENT BAR
-- Migration 177 (already applied to this DB) rebuilds ladder_level to the same four tier
-- names but at a **90% bar** (ratio >= 0.90), expecting counts 1039/2125/433/2615.
-- That bar is WRONG. The locked rule is **95%** (ratio >= 0.95), expecting 589/2239/769/2615.
--
-- This migration OVERWRITES 177's result with the correct 95% bar.
--
-- PRECONDITION:
-- Run 181_pre_check.sql FIRST to verify the snapshot is populated and safe to rewrite.
-- psql -v ON_ERROR_STOP=1 -f db/migrations/181_pre_check.sql
-- psql -v ON_ERROR_STOP=1 -f db/migrations/181_regenerate_snapshot_4tier_ladder.up.sql
--
-- ⚠️ SINGLE DERIVATION RULE (C2 owns the algorithm; C1 only applies it)
-- The CASE below is `LADDER_CASE_SQL` from components/C2-LADDER-SERVICE.md,
-- pasted VERBATIM. Do NOT hand-edit it here, do NOT "simplify" it, do NOT
-- re-derive an equivalent. If the rule changes, it changes in C2 and is
-- re-pasted here byte-for-byte.
--
-- Why this is load-bearing: an earlier draft of this migration used
-- `BOOL_AND(COALESCE(ratio >= 0.95, score IS NULL))` with no
-- `AND score IS NOT NULL` filter. That form returns TRUE for a completed
-- assessment whose score is NULL, so a NULL-scored learner earned
-- 'expert_certified' — violating the locked rule in
-- design/075-DATA-CONTRACT.md:447 and V-3 in lld.md. Two implementations of
-- one contract WILL drift. There is now exactly one.
--
-- G-guard: ops/lint-ladder-sql-single-source.sh asserts this block is
-- byte-identical to C2's LADDER_CASE_SQL. CI fails on divergence.
--
-- Rollback: 181_regenerate_snapshot_4tier_ladder.down.sql (manual, see that file)

BEGIN;

UPDATE TrainingAcademy.learner_course_snapshot lcs
  SET ladder_level = computed_rung.rung_id
  FROM (
    SELECT DISTINCT ON (mme.employee_code, mme.training_name, DATE(mme.assigned_at))
      mme.employee_code,
      mme.training_name,
      DATE(mme.assigned_at) as assigned_at,
      -- BEGIN LADDER_CASE_SQL (verbatim from C2) --
      CASE
        WHEN (SELECT BOOL_OR(completed_at IS NOT NULL OR score IS NOT NULL OR COALESCE(attempts,0) > 0)
              FROM training.mple_module_event mme2
              WHERE mme2.employee_code = mme.employee_code
                AND mme2.training_name = mme.training_name
                AND DATE(mme2.assigned_at) = DATE(mme.assigned_at)
                AND mme2.is_current_curriculum = TRUE) = FALSE
        THEN 'not_started'

        WHEN (SELECT BOOL_OR(module_type IN ('assessment', 'evaluationModule'))
              FROM training.mple_module_event mme2
              WHERE mme2.employee_code = mme.employee_code
                AND mme2.training_name = mme.training_name
                AND DATE(mme2.assigned_at) = DATE(mme.assigned_at)
                AND mme2.is_current_curriculum = TRUE) = TRUE
          AND (SELECT BOOL_OR(completed_at IS NULL)
               FROM training.mple_module_event mme2
               WHERE mme2.employee_code = mme.employee_code
                 AND mme2.training_name = mme.training_name
                 AND DATE(mme2.assigned_at) = DATE(mme.assigned_at)
                 AND mme2.is_current_curriculum = TRUE
                 AND module_type IN ('assessment', 'evaluationModule')) = TRUE
        THEN 'incomplete'

        WHEN (SELECT BOOL_AND((score::NUMERIC / NULLIF(max_score::NUMERIC, 0)) >= 0.95)
              FROM training.mple_module_event mme2
              WHERE mme2.employee_code = mme.employee_code
                AND mme2.training_name = mme.training_name
                AND DATE(mme2.assigned_at) = DATE(mme.assigned_at)
                AND mme2.is_current_curriculum = TRUE
                AND module_type IN ('assessment', 'evaluationModule')
                AND score IS NOT NULL) = TRUE
          AND (SELECT BOOL_AND(completed_at IS NOT NULL)
               FROM training.mple_module_event mme2
               WHERE mme2.employee_code = mme.employee_code
                 AND mme2.training_name = mme.training_name
                 AND DATE(mme2.assigned_at) = DATE(mme.assigned_at)
                 AND mme2.is_current_curriculum = TRUE) = TRUE
          AND (SELECT COUNT(*) FILTER (WHERE score IS NULL)
               FROM training.mple_module_event mme2
               WHERE mme2.employee_code = mme.employee_code
                 AND mme2.training_name = mme.training_name
                 AND DATE(mme2.assigned_at) = DATE(mme.assigned_at)
                 AND mme2.is_current_curriculum = TRUE
                 AND module_type IN ('assessment', 'evaluationModule')) = 0
        THEN 'expert_certified'

        
        WHEN (SELECT BOOL_AND(completed_at IS NOT NULL)
              FROM training.mple_module_event mme2
              WHERE mme2.employee_code = mme.employee_code
                AND mme2.training_name = mme.training_name
                AND DATE(mme2.assigned_at) = DATE(mme.assigned_at)
                AND mme2.is_current_curriculum = TRUE) = TRUE
        THEN 'completed'

        ELSE 'incomplete'
      END as rung_id
      -- END LADDER_CASE_SQL --
    FROM training.mple_module_event mme
    WHERE mme.is_current_curriculum = TRUE
    ORDER BY mme.employee_code, mme.training_name, DATE(mme.assigned_at)
  ) computed_rung
  WHERE lcs.employee_code = computed_rung.employee_code
    AND lcs.training_name = computed_rung.training_name
    AND DATE(lcs.assigned_at) = computed_rung.assigned_at;

-- Update CHECK constraint to 4-tier values only
ALTER TABLE TrainingAcademy.learner_course_snapshot
  DROP CONSTRAINT IF EXISTS learner_course_snapshot_ladder_level_check,
  ADD CONSTRAINT learner_course_snapshot_ladder_level_check
    CHECK (ladder_level IN ('expert_certified', 'completed', 'incomplete', 'not_started'));

-- Post-run assertion — the rewrite must reproduce the locked counts.
-- Full rationale + the matching pre-run gate: risks.md §13.
DO $$
DECLARE
  e BIGINT; c BIGINT; i BIGINT; n BIGINT;
BEGIN
  SELECT
    COUNT(*) FILTER (WHERE ladder_level = 'expert_certified'),
    COUNT(*) FILTER (WHERE ladder_level = 'completed'),
    COUNT(*) FILTER (WHERE ladder_level = 'incomplete'),
    COUNT(*) FILTER (WHERE ladder_level = 'not_started')
  INTO e, c, i, n
  FROM TrainingAcademy.learner_course_snapshot;

  -- An EMPTY snapshot table is not a derivation change — it is a database with
  -- no data yet. CI applies every migration from zero against a fresh Postgres,
  -- so this guard aborted the entire chain on all-zero counts. Migration 177
  -- carried the identical bug and was exempted the same way.
  --
  -- The protection that matters is unchanged: on a POPULATED table the counts
  -- must still match exactly, which is what catches a derivation that has
  -- silently changed meaning.
  IF (e + c + i + n) = 0 THEN
    RAISE NOTICE 'Mig 181: snapshot table is empty (fresh database) — count assertion skipped.';
  ELSIF (e, c, i, n) IS DISTINCT FROM (589::BIGINT, 2239::BIGINT, 769::BIGINT, 2615::BIGINT) THEN
    RAISE EXCEPTION
      'ABORT mig 181: ladder counts are E=% C=% I=% NS=%, expected '
      'E=589 C=2239 I=769 NS=2615. The derivation changed meaning.',
      e, c, i, n;
  ELSE
    RAISE NOTICE 'Mig 181: ladder regeneration verified — counts match expected distribution.';
  END IF;
END $$;

INSERT INTO migrations.applied(name)
VALUES ('181_regenerate_snapshot_4tier_ladder')
    ON CONFLICT DO NOTHING;

COMMIT;
