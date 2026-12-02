BEGIN;
REVOKE UPDATE (due_date, is_mandatory) ON TrainingAcademy.learner_course_snapshot FROM voc_orchestrator;
DELETE FROM migrations.applied WHERE name = '227_academy_policy_snapshot_update_grant';
COMMIT;
