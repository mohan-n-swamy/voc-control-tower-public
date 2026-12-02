-- 087_m26_workbench_grants.sql
-- 2026-05-15  M26 search_specialist iter-2 — grant voc_specialist_360 SELECT on
--             workbench.case_summary + workbench.case_summary_current so
--             /v2/specialist/{id}/full-detail can populate the case_summary
--             panel instead of silent-permission-denied → graceful [].
--
-- Audit ref: .stress-test-temp/2026-05-15-1212-phase2-v1-fleet/m26-stress-test-iter1.md
-- §F6 — voc_specialist_360 is NOT in mig 012 USAGE list NOR mig 017 SELECT list
-- for workbench schema → case_summary_recent panel returns [] forever.
--
-- Forward-looking note (FUTURE REFACTOR): a `voc_reader` super-role with
-- ALTER DEFAULT PRIVILEGES on every workbench-adjacent schema would
-- prevent this gap from re-occurring for every new composer service
-- (M27 search_capa, M28 voc_metrics_dashboard, ...). Tracked as a
-- substrate-refactor candidate.
--
-- Idempotent — safe to re-run.

BEGIN;

-- 1. USAGE on schema (required before SELECT on any object inside it).
GRANT USAGE ON SCHEMA workbench TO voc_specialist_360;

-- 2. SELECT on the base table + current view.
GRANT SELECT ON workbench.case_summary           TO voc_specialist_360;
GRANT SELECT ON workbench.case_summary_current   TO voc_specialist_360;

-- 3. Migration ledger.
INSERT INTO migrations.applied(name)
    VALUES ('087_m26_workbench_grants')
    ON CONFLICT DO NOTHING;

COMMIT;
