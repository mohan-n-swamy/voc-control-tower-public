-- Policy saves atomically project deadline and mandatory audience into snapshot.
-- Column-scoped permission: API cannot alter upstream learning facts.
BEGIN;
GRANT UPDATE (due_date, is_mandatory) ON TrainingAcademy.learner_course_snapshot TO voc_orchestrator;
INSERT INTO migrations.applied (name)
VALUES ('227_academy_policy_snapshot_update_grant') ON CONFLICT DO NOTHING;
COMMIT;
