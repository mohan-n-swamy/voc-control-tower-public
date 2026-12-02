-- Rollback 154: remove the derived assignment-department view only.

BEGIN;

DROP VIEW IF EXISTS training.assignment_department_attribution_v;

DELETE FROM migrations.applied
WHERE name = '154_training_assignment_department_attribution_v';

COMMIT;
