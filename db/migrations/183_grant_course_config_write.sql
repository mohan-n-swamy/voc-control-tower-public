-- 183_grant_course_config_write.sql
--
-- Grant the API role write access to TrainingAcademy.course_config.
--
-- Found 2026-07-27 by exercising POST /v1/TrainingAcademy/course-config/ against prod
-- data: psycopg.errors.InsufficientPrivilege, permission denied for table
-- course_config. voc_orchestrator held SELECT and nothing else.
--
-- This is NOT only about the new POST path. The C6 admin panel's existing PUT
-- handler (update_course_config, shipped earlier) writes to the same table with
-- the same role, so editing ANY course policy through the admin screen would
-- have failed the same way in production. The screen has never been exercised
-- against prod with a write; the grant gap sat behind it.
--
-- INSERT + UPDATE only. No DELETE: retiring a course is not something the admin
-- panel offers, and a policy row is referenced by TrainingAcademy.block_members and
-- TrainingAcademy.training_matrix — deleting one is a migration-level decision, not an
-- API-level one.
--
-- Column-level rather than whole-table, per the project default: the role gets
-- exactly the columns the two handlers write, so a future column added to this
-- table is not silently writable by the API until someone decides it should be.

BEGIN;

GRANT INSERT (
    course_name,
    completion_window_days,
    validity_months,
    tier,
    dept_mandatory,
    role_mandatory,
    last_edited_by,
    last_edited_at
) ON TrainingAcademy.course_config TO voc_orchestrator;

GRANT UPDATE (
    completion_window_days,
    validity_months,
    tier,
    dept_mandatory,
    role_mandatory,
    last_edited_by,
    last_edited_at
) ON TrainingAcademy.course_config TO voc_orchestrator;

-- course_name is deliberately absent from the UPDATE list: it is the primary
-- key and the join key used by every compliance and matrix query. Renaming it
-- through the API would orphan block_members and training_matrix rows.

DO $$
DECLARE
    n INT;
BEGIN
    SELECT COUNT(DISTINCT privilege_type)
      INTO n
      FROM information_schema.column_privileges
     WHERE table_schema = 'trainingacademy'
       AND table_name = 'course_config'
       AND grantee = 'voc_orchestrator'
       AND privilege_type IN ('INSERT', 'UPDATE');

    IF n <> 2 THEN
        RAISE EXCEPTION
            'migration 183: expected INSERT and UPDATE grants for voc_orchestrator, found % privilege type(s)',
            n;
    END IF;
END $$;

-- Ledger row: every migration records its own application (CI enforces this).
INSERT INTO migrations.applied(name)
VALUES ('183_grant_course_config_write')
ON CONFLICT DO NOTHING;

COMMIT;
