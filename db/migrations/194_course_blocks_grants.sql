-- 194_course_blocks_grants.sql
--
-- Grant the API's LOGIN role write access to TrainingAcademy.course_blocks and
-- TrainingAcademy.block_members (mig 180), unblocking the C6 Tab-2 block-builder
-- endpoints (/v1/TrainingAcademy/course-blocks).
--
-- Mig 180 granted CRUD to voc_academy — but voc_academy is NOLOGIN (privilege
-- group per mig 148); academy_api actually connects as voc_orchestrator, which
-- 180's reader fan-out left with SELECT and nothing else. This is the exact
-- gap mig 183 closed for TrainingAcademy.course_config (found there by exercising the
-- POST against prod: InsufficientPrivilege). Same role, same failure mode,
-- two more tables.
--
-- Column-level rather than whole-table for the writes, per the project default
-- (mig 183): the role gets exactly the columns the handlers write, so a future
-- column is not silently writable by the API until someone decides it should be.
--
-- DELETE on block_members only: PUT /course-blocks/{id}/members replaces the
-- full membership transactionally (delete + insert). No DELETE on
-- course_blocks — the API deactivates via PATCH active=false (audit trail
-- preserved); removing a block row is a migration-level decision.
--
-- The voc_academy table-level grants are re-asserted (idempotent) so the
-- privilege group stays the documented single-writer canon even if 180's
-- grants were disturbed on an environment.
--
-- Rollback: 194_course_blocks_grants.down.sql

BEGIN;

-- Re-assert mig 180's single-writer canon (idempotent).
GRANT SELECT, INSERT, UPDATE, DELETE ON TrainingAcademy.course_blocks TO voc_academy;
GRANT SELECT, INSERT, UPDATE, DELETE ON TrainingAcademy.block_members TO voc_academy;

-- The operative fix: the API's login role.
GRANT INSERT (
    block_name,
    description,
    audience,
    tier,
    active,
    created_by,
    last_edited_by
) ON TrainingAcademy.course_blocks TO voc_orchestrator;

GRANT UPDATE (
    block_name,
    description,
    audience,
    tier,
    active,
    last_edited_by,
    last_edited_at
) ON TrainingAcademy.course_blocks TO voc_orchestrator;

-- block_id is deliberately absent from both lists: it is the primary key and
-- the join key for block_members. created_at/created_by are INSERT-only
-- (audit trail); created_at itself defaults server-side.

GRANT INSERT (
    block_id,
    course_name,
    position
) ON TrainingAcademy.block_members TO voc_orchestrator;

GRANT DELETE ON TrainingAcademy.block_members TO voc_orchestrator;

DO $$
DECLARE
    n INT;
BEGIN
    SELECT COUNT(DISTINCT privilege_type)
      INTO n
      FROM information_schema.column_privileges
     WHERE table_schema = 'trainingacademy'
       AND table_name = 'course_blocks'
       AND grantee = 'voc_orchestrator'
       AND privilege_type IN ('INSERT', 'UPDATE');

    IF n <> 2 THEN
        RAISE EXCEPTION
            'migration 192: expected INSERT and UPDATE grants on course_blocks for voc_orchestrator, found % privilege type(s)',
            n;
    END IF;

    SELECT COUNT(*)
      INTO n
      FROM information_schema.table_privileges
     WHERE table_schema = 'trainingacademy'
       AND table_name = 'block_members'
       AND grantee = 'voc_orchestrator'
       AND privilege_type = 'DELETE';

    IF n <> 1 THEN
        RAISE EXCEPTION
            'migration 192: expected DELETE grant on block_members for voc_orchestrator, found %',
            n;
    END IF;
END $$;

-- Ledger row: every migration records its own application (CI enforces this).
INSERT INTO migrations.applied(name)
VALUES ('194_course_blocks_grants')
ON CONFLICT DO NOTHING;

COMMIT;
