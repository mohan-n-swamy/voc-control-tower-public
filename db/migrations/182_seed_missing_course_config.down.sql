-- 182_seed_missing_course_config.down.sql
-- Rollback for migration 182.
--
-- Removes ONLY the two rows this migration seeded, and only if they are still
-- untouched (last_edited_by = 'migration-182'). If an admin has since edited
-- either policy through Course Config, that row is left alone — rolling back a
-- seed must never discard a human decision made after it.
--
-- After rollback these courses have no completion window again, so the
-- compliance report reports 0% overdue for them and names them under
-- courses_missing_window. That is the pre-182 behaviour, restored.

BEGIN;

DELETE FROM TrainingAcademy.course_config
 WHERE course_name IN (
           'Needle Recapping: The One-Hand Scoop Technique, Testing, Long-Term Risks',
           'Objection Handling Techniques'
       )
   AND last_edited_by = 'migration-182';

COMMIT;
