-- 181_pre_check.sql
-- 2026-07-26  TrainingAcademy LMS v3 — pre-check gate before mig 181 ladder regeneration
--
-- GATE: Verifies the snapshot is safe to rewrite (non-empty, reasonable size).
-- RUN THIS FIRST: psql -v ON_ERROR_STOP=1 -f db/migrations/181_pre_check.sql
-- THEN RUN: psql -v ON_ERROR_STOP=1 -f db/migrations/181_regenerate_snapshot_4tier_ladder.up.sql
--
-- RATIONALE:
-- Migration 181 rewrites ladder_level for every row in TrainingAcademy.learner_course_snapshot.
-- If the snapshot is empty (row_count = 0), the UPDATE succeeds silently on 0 rows,
-- leaving ladder_level unchanged. Every downstream screen then serves [] or blank data.
-- This gate prevents that failure mode.
--
-- EXPECTED:
-- If successful, this script exits 0 and logs: "Pre-check OK: NNNN rows (X.X% from baseline)."
-- If the snapshot is unsafe, psql exits 1 and blocks the subsequent migration.

BEGIN;

DO $$
DECLARE
  row_count   BIGINT;
  expected    BIGINT := 6212;   -- locked baseline, PRD §Ladder counts
  drift_pct   NUMERIC;
BEGIN
  SELECT COUNT(*) INTO row_count FROM TrainingAcademy.learner_course_snapshot;

  IF row_count = 0 THEN
    RAISE EXCEPTION
      'ABORT mig 181: snapshot is empty. Rewriting ladder_level on 0 rows '
      'would silently succeed and leave every screen blank. '
      'Re-run the sync and confirm a populated snapshot first.';
  END IF;

  drift_pct := ABS(row_count - expected)::NUMERIC / expected * 100;

  IF drift_pct > 20 THEN
    RAISE EXCEPTION
      'ABORT mig 181: snapshot has % rows, expected ~% (%.1f%% drift). '
      'A shift this large means the sync changed shape; the 4-rung counts '
      'this migration asserts (E=589, C=2239, I=769, NS=2615) will not hold. '
      'Investigate before rewriting ladder_level.',
      row_count, expected, drift_pct;
  END IF;

  RAISE NOTICE 'Pre-check OK: % rows (%.1f%% from baseline).', row_count, drift_pct;
END $$;

COMMIT;
