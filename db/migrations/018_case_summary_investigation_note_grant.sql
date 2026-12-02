-- 018_case_summary_investigation_note_grant.sql
--
-- Durable form of the live VPS hotfix applied 2026-05-09 during V-gate v1.
-- The case-summary synthesizer reads workbench.investigation_note to surface
-- reviewer-captured findings in the synthesis. Mig 017 granted SELECT on
-- nps.* + specialist.* + voc.complaint + workbench.case_summary, but missed
-- workbench.investigation_note (which was created in mig 012, before the
-- voc_case_summary role existed).
--
-- Without this grant, synthesize() raises:
--   psycopg.errors.InsufficientPrivilege: permission denied for table investigation_note
-- and the synthesizer falls back to the no-LLM path.
--
-- Idempotent: GRANT is a no-op if already granted (PostgreSQL accepts duplicate
-- grants without error). Safe to re-run.

GRANT SELECT ON workbench.investigation_note TO voc_case_summary;

-- Sanity check (visible in migration log only — no fail behaviour):
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.role_table_grants
        WHERE grantee = 'voc_case_summary'
          AND table_schema = 'workbench'
          AND table_name = 'investigation_note'
          AND privilege_type = 'SELECT'
    ) THEN
        RAISE WARNING '018: voc_case_summary does NOT have SELECT on workbench.investigation_note after this migration — investigate.';
    ELSE
        RAISE NOTICE '018: voc_case_summary now has SELECT on workbench.investigation_note';
    END IF;
END $$;

-- Record in migrations.applied (idempotency ledger)
INSERT INTO migrations.applied (name, applied_at)
VALUES ('018_case_summary_investigation_note_grant', NOW())
ON CONFLICT (name) DO NOTHING;
