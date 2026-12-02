-- 177_snapshot_4tier_rebuild.down.sql
-- Restore the 5-tier ladder_level values from the pre-change backup.
--
-- The up-migration recomputes ladder_level from training.mple_module_event. The
-- old 5-tier values cannot be recomputed — Audited and Completed with
-- Distinction have no definition under the 4-tier rules — so the ONLY source is
-- the backup table taken on 2026-07-26 before any 074 component ran:
--
--   TrainingAcademy.learner_course_snapshot_bak_20260726   (6212 rows)
--
-- If that table has been dropped, this rollback cannot run. Re-syncing from
-- Mple would rebuild the snapshot with whatever ladder logic is in the code at
-- that moment, which after 074 is the 4-tier logic — so it would not restore
-- the old values either.
--
-- NOTE: this restores ROWS ONLY. If a CHECK constraint limiting ladder_level to
-- the 4 new tiers has been added, it must be dropped BEFORE running this, or the
-- restored Audited (191) and Completed with Distinction (450) rows violate it.
-- As of 2026-07-26 no such constraint exists on the live table; verify before
-- assuming.

BEGIN;

DO $$
BEGIN
    IF to_regclass('TrainingAcademy.learner_course_snapshot_bak_20260726') IS NULL THEN
        RAISE EXCEPTION
            'backup table TrainingAcademy.learner_course_snapshot_bak_20260726 is gone — the 5-tier values cannot be restored from any other source';
    END IF;
END $$;

UPDATE TrainingAcademy.learner_course_snapshot s
   SET ladder_level = b.ladder_level
  FROM TrainingAcademy.learner_course_snapshot_bak_20260726 b
 WHERE s.employee_code = b.employee_code
   AND s.training_name = b.training_name;

DO $$
DECLARE
    restored bigint;
BEGIN
    SELECT count(*) INTO restored
      FROM TrainingAcademy.learner_course_snapshot
     WHERE ladder_level IN
           ('Certified', 'Completed with Distinction', 'Completed', 'Audited', 'Assigned');
    RAISE NOTICE '% rows carry 5-tier values again', restored;
END $$;

DELETE FROM migrations.applied WHERE name = '177_snapshot_4tier_rebuild';

COMMIT;
