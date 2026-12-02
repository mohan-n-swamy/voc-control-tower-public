-- 181_regenerate_snapshot_4tier_ladder.down.sql
-- Rollback for migration 181.
--
-- WARNING: This DOWN migration CANNOT automatically undo the UPDATE to ladder_level,
-- because the original 90%-bar values (from mig 177) are not preserved after this
-- migration commits.
--
-- EMERGENCY ROLLBACK PROCEDURE:
-- If 181 was applied and needs to be rolled back:
--
-- 1. Check if a backup table exists (created during mig 181):
--    SELECT COUNT(*) FROM TrainingAcademy.learner_course_snapshot_bak_20260726;
--
-- 2. If the backup exists, restore from it:
--    BEGIN;
--    DELETE FROM TrainingAcademy.learner_course_snapshot;
--    INSERT INTO TrainingAcademy.learner_course_snapshot
--      SELECT * FROM TrainingAcademy.learner_course_snapshot_bak_20260726;
--    COMMIT;
--
-- 3. If no backup exists, the 90%-bar ladder_level values from mig 177 are lost.
--    Mig 177 must be re-run (its SQL is in db/migrations/177_snapshot_4tier_rebuild.sql)
--    to regenerate the 90%-bar distribution.
--
-- The CHECK constraint is updated in this migration, so a manual ALTER is also needed:
--    ALTER TABLE TrainingAcademy.learner_course_snapshot
--      DROP CONSTRAINT learner_course_snapshot_ladder_level_check,
--      ADD CONSTRAINT learner_course_snapshot_ladder_level_check
--        CHECK (ladder_level IN (...)); -- restore old 5-tier values if applicable
--
-- This is NOT a reversible migration. Manual intervention is required.

BEGIN;

-- This is a rollback stub. The actual reversal (restoring 90%-bar ladder_level)
-- must be done manually using the procedure above.

INSERT INTO migrations.applied(name)
VALUES ('181_regenerate_snapshot_4tier_ladder.down')
ON CONFLICT DO NOTHING;

COMMIT;
