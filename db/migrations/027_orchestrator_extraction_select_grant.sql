-- 027_orchestrator_extraction_select_grant.sql
--
-- Grants voc_orchestrator SELECT on nps.extraction.
--
-- Caught on 2026-05-12 VPS deploy of the case-page-rewrite (C5 bootstrap
-- endpoint reads extraction). Existing grants (016, 018, 019) gave SELECT
-- to voc_case_summary and INSERT/UPDATE to voc_llm_extract — but not SELECT
-- to voc_orchestrator. Bootstrap returned 503 "permission denied for table
-- extraction" until manually granted on prod. This migration codifies it
-- so fresh-DB setups don't repeat the gap.
--
-- Idempotent: GRANT is no-op if already granted.

GRANT SELECT ON nps.extraction TO voc_orchestrator;

-- Idempotency ledger
INSERT INTO migrations.applied (name, applied_at)
VALUES ('027_orchestrator_extraction_select_grant', NOW())
ON CONFLICT (name) DO NOTHING;
