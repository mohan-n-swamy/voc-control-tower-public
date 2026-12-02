-- 199 down: drop the alias and re-derive. The raw column still says
-- 'Training', so the split comes back exactly.
BEGIN;
DELETE FROM training.department_alias WHERE raw_name = 'Training';
UPDATE training.user_registry
   SET department_canonical = training.canonical_department(department)
 WHERE department IS NOT NULL
   AND department_canonical IS DISTINCT FROM training.canonical_department(department);
DELETE FROM migrations.applied WHERE name = '199_merge_training_into_training_and_development';
COMMIT;
