-- 194_course_blocks_grants.down.sql
-- Rollback for migration 192.
--
-- Revokes the API login role's write access to TrainingAcademy.course_blocks and
-- TrainingAcademy.block_members, returning it to SELECT-only (mig 180's reader
-- fan-out). After this, every /v1/TrainingAcademy/course-blocks write returns 500 —
-- InsufficientPrivilege — which is the pre-192 behaviour.
--
-- The voc_academy grants are NOT revoked: they are mig 180's single-writer
-- canon, only re-asserted (idempotently) by 192.

BEGIN;

REVOKE INSERT ON TrainingAcademy.course_blocks FROM voc_orchestrator;
REVOKE UPDATE ON TrainingAcademy.course_blocks FROM voc_orchestrator;
REVOKE INSERT ON TrainingAcademy.block_members FROM voc_orchestrator;
REVOKE DELETE ON TrainingAcademy.block_members FROM voc_orchestrator;

COMMIT;
