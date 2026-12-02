-- 177_snapshot_4tier_rebuild.sql
-- 2026-07-26  Rebuild TrainingAcademy.learner_course_snapshot.ladder_level as 4 tiers
--
-- Replaces the 5-tier ladder (Certified / Completed with Distinction /
-- Completed / Audited / Assigned) with the 4 tiers Mohan locked on 2026-07-26:
--   expert_certified  scored 90% or higher on every assessment
--   completed         all modules done, but scored under 90%
--   incomplete        one or more assigned modules still pending
--   not_started       assigned, never opened
--
-- WHY THIS IS AN UPDATE AND NOT A DELETE + REBUILD
--
-- The C12 spec called for `DELETE FROM TrainingAcademy.learner_course_snapshot` followed
-- by an INSERT that recomputed tiers FROM THE OLD SNAPSHOT'S OWN COUNTERS. Its
-- comments admitted the flaw:
--     "we approximate: if old certified_count == total_assessments, then likely >=0.9"
--     "BEST approach: recompute from mple_module_event directly"
-- The old certified_count was computed at a 90% bar and distinction_count at 80%,
-- so deriving the new 90% tier from them is guesswork — and the down-migration
-- cannot restore ladder values, so the guess would have been permanent.
--
-- The approximation is unnecessary. training.mple_module_event carries raw
-- scores: 3,575 scored events, values 0..100, max_score uniformly 100. The 90%
-- bar is directly computable, so this migration recomputes from source.
--
-- It is also an UPDATE rather than DELETE + INSERT. The rebuild only changes one
-- column; every other column is already correct. Not deleting 6,212 rows means
-- no window where the dashboard reads an empty table, and no risk of the INSERT
-- reconstructing 25 columns subtly differently from the sync worker that owns them.
--
-- ROW CONSERVATION: verified before writing this. The recompute below produces
-- exactly 6,212 learner-course pairs, matching the live table. Getting there
-- required the same three filters the snapshot itself applies — active identity,
-- and is_current_curriculum. Without the curriculum filter the count is 6,215:
-- three NANOSHOT rows whose events are all is_current_curriculum = false.
--
-- EXPECTED RESULT (computed from production 2026-07-26, read-only):
--   not_started       2615
--   completed         2125
--   expert_certified  1039
--   incomplete         433
--   TOTAL             6212
-- Compare against the pre-change 5-tier distribution:
--   Assigned 3193 · Completed 1686 · Certified 692 · Distinction 450 · Audited 191
-- expert_certified (1039) must not exceed Certified + Distinction (1142), since
-- the new 90%-on-every-assessment bar is stricter than the old 90/80 split.
--
-- Backup: TrainingAcademy.learner_course_snapshot_bak_20260726 (6212 rows, taken before
-- any component ran). Rollback restores ladder_level from it — see the .down.sql.
--
-- Depends: 166_academy_learner_course_snapshot, 176_snapshot_gradient_refresh

BEGIN;

-- Guard: refuse to run if the table is not in the state we measured.
--
-- An EMPTY table is exempt. A fresh database (CI's migrate-from-zero smoke, a
-- local rebuild) has never run the sync worker, so there are no rows to
-- protect and nothing to re-measure — the UPDATE below is a no-op there. The
-- guard exists to stop a re-apply against a POPULATED table whose shape drifted
-- from the 6212 rows measured on production 2026-07-26; that protection is
-- unchanged for any non-empty table.
DO $$
DECLARE
    n bigint;
BEGIN
    SELECT count(*) INTO n FROM TrainingAcademy.learner_course_snapshot;
    IF n <> 0 AND n <> 6212 THEN
        RAISE EXCEPTION
            'snapshot has % rows, expected 6212 — the table changed since this migration was written; re-measure before applying', n;
    END IF;
END $$;

-- Recompute each learner-course pair's tier from raw module events.
WITH cohort AS (
    SELECT DISTINCT ur.employee_code
      FROM training.user_registry ur
      JOIN specialist_360.identity ei ON ei.emp_id = ur.employee_code
     WHERE ei.is_deleted = FALSE
       AND ei.leaver_date IS NULL
),
lc AS (
    SELECT
        e.employee_code,
        e.training_name,
        count(*) FILTER (
            WHERE e.module_type NOT IN ('assessment', 'evaluationModule')
        ) AS content_total,
        count(*) FILTER (
            WHERE e.module_type NOT IN ('assessment', 'evaluationModule')
              AND e.completed
        ) AS content_done,
        count(*) FILTER (
            WHERE e.module_type IN ('assessment', 'evaluationModule')
        ) AS assess_total,
        -- An unscored assessment does not block Expert Certified: a NULL score
        -- means Mple reported no grade, not that the learner scored badly.
        count(*) FILTER (
            WHERE e.module_type IN ('assessment', 'evaluationModule')
              AND (e.score IS NULL OR e.score >= 90)
        ) AS expert_ok,
        bool_or(
            e.completed OR e.score IS NOT NULL OR COALESCE(e.attempts, 0) > 0
        ) AS activity
      FROM training.mple_module_event e
      JOIN cohort c ON c.employee_code = e.employee_code
     WHERE e.is_current_curriculum
     GROUP BY e.employee_code, e.training_name
),
tiered AS (
    SELECT
        employee_code,
        training_name,
        CASE
            WHEN NOT activity THEN 'not_started'
            WHEN content_done < content_total THEN 'incomplete'
            WHEN assess_total > 0 AND expert_ok = assess_total THEN 'expert_certified'
            ELSE 'completed'
        END AS new_level
      FROM lc
)
UPDATE TrainingAcademy.learner_course_snapshot s
   SET ladder_level = t.new_level,
       synced_at = NOW()
  FROM tiered t
 WHERE s.employee_code = t.employee_code
   AND s.training_name = t.training_name;

-- Post-conditions, asserted INSIDE the transaction so a bad rebuild rolls back
-- rather than committing. Fixing forward is not available here: the old ladder
-- values exist only in the backup table once this commits.
DO $$
DECLARE
    total bigint;
    stale bigint;
    expert bigint;
BEGIN
    -- Empty table exempt for the same reason as the pre-flight guard above:
    -- a fresh database has no rows to conserve. The stale-tier and
    -- expert_certified ceiling checks below are already empty-safe (both
    -- count to 0), so they need no exemption.
    SELECT count(*) INTO total FROM TrainingAcademy.learner_course_snapshot;
    IF total <> 0 AND total <> 6212 THEN
        RAISE EXCEPTION 'row count changed: % (expected 6212)', total;
    END IF;

    SELECT count(*) INTO stale
      FROM TrainingAcademy.learner_course_snapshot
     WHERE ladder_level NOT IN
           ('expert_certified', 'completed', 'incomplete', 'not_started');
    IF stale > 0 THEN
        RAISE EXCEPTION
            '% rows still carry a non-4-tier ladder_level — the UPDATE did not reach every row', stale;
    END IF;

    SELECT count(*) INTO expert
      FROM TrainingAcademy.learner_course_snapshot
     WHERE ladder_level = 'expert_certified';
    IF expert > 1142 THEN
        RAISE EXCEPTION
            'expert_certified is %, above the 1142 ceiling (old Certified 692 + Distinction 450) — the 90%% bar was applied wrongly', expert;
    END IF;

    RAISE NOTICE 'snapshot rebuilt: % rows, % expert_certified', total, expert;
END $$;

INSERT INTO migrations.applied (name)
VALUES ('177_snapshot_4tier_rebuild')
ON CONFLICT DO NOTHING;

COMMIT;
