-- 087_m26_workbench_grants.down.sql
-- 2026-05-15  Rollback for M26 iter-2 workbench grants.
--
-- Reverts SELECT + USAGE grants from voc_specialist_360. The /full-detail
-- case_summary_recent panel will return [] after this rollback (due to
-- the graceful-degrade in _run_panel) — not 500.
--
-- Idempotent.

BEGIN;

REVOKE SELECT ON workbench.case_summary           FROM voc_specialist_360;
REVOKE SELECT ON workbench.case_summary_current   FROM voc_specialist_360;
REVOKE USAGE  ON SCHEMA workbench                 FROM voc_specialist_360;

DELETE FROM migrations.applied WHERE name = '087_m26_workbench_grants';

COMMIT;
