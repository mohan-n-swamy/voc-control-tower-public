-- 053_penalty_single_writer.sql
-- 2026-05-13  M6 — penalty single-writer canon
--
-- Purpose
-- -------
-- Establish canonical single-writer pattern on penalty.* tables. Currently
-- voc_orchestrator has INSERT/UPDATE/DELETE — violation of canon §3
-- invariant "One writer per table". This migration:
--   1. Creates voc_penalty role (writer)
--   2. GRANTs INSERT/UPDATE/DELETE/TRUNCATE on penalty.* to voc_penalty
--   3. REVOKEs INSERT/UPDATE/DELETE/TRUNCATE from voc_orchestrator (PRESERVES SELECT)
--   4. SELECT fan-out to all voc_* reader roles
--
-- No table DDL changes. Data preserved.
--
-- Spec: docs/plans/penalty-spec.md
-- Stress-test: .stress-test-temp/2026-05-13-penalty/stress-test.md
-- ----------------------------------------------------------------------------

BEGIN;

-- ===========================================================================
-- Role
-- ===========================================================================

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_penalty') THEN
    CREATE ROLE voc_penalty WITH LOGIN PASSWORD '${VOC_PG_PENALTY_PASSWORD}';
  END IF;
END
$$;

-- ===========================================================================
-- GRANTs — voc_penalty is the single writer
-- ===========================================================================

GRANT USAGE ON SCHEMA penalty TO voc_penalty;
GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA penalty TO voc_penalty;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA penalty TO voc_penalty;
ALTER DEFAULT PRIVILEGES IN SCHEMA penalty GRANT ALL ON TABLES TO voc_penalty;
ALTER DEFAULT PRIVILEGES IN SCHEMA penalty GRANT ALL ON SEQUENCES TO voc_penalty;

-- ===========================================================================
-- REVOKE writes from voc_orchestrator (PRESERVE SELECT)
-- ===========================================================================

REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA penalty FROM voc_orchestrator;

-- ===========================================================================
-- Reader fan-out (SELECT only) to all voc_* roles
-- ===========================================================================

GRANT USAGE ON SCHEMA penalty TO
  voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
  voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
  voc_cdr_import, voc_email_dispatch, voc_specialist_360, voc_coc_catalog,
  voc_hub_org, voc_request_journey;

GRANT SELECT ON ALL TABLES IN SCHEMA penalty TO
  voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
  voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
  voc_cdr_import, voc_email_dispatch, voc_specialist_360, voc_coc_catalog,
  voc_hub_org, voc_request_journey;

ALTER DEFAULT PRIVILEGES FOR ROLE voc_penalty IN SCHEMA penalty
  GRANT SELECT ON TABLES TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_specialist_360, voc_coc_catalog,
    voc_hub_org, voc_request_journey;

REVOKE ALL ON SCHEMA penalty FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA penalty FROM PUBLIC;

INSERT INTO migrations.applied(name) VALUES ('053_penalty_single_writer') ON CONFLICT DO NOTHING;

COMMIT;
