-- 183_grant_course_config_write.down.sql
-- Rollback for migration 183.
--
-- Revokes the API role's write access to TrainingAcademy.course_config, returning it to
-- SELECT-only. After this, both the C6 admin panel's PUT (edit a policy) and
-- POST (attach a policy to an unconfigured Mple course) return 500 —
-- InsufficientPrivilege — which is the pre-183 behaviour.

BEGIN;

REVOKE INSERT ON TrainingAcademy.course_config FROM voc_orchestrator;
REVOKE UPDATE ON TrainingAcademy.course_config FROM voc_orchestrator;

COMMIT;
