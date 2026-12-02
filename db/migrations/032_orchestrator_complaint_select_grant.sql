-- 032_orchestrator_complaint_select_grant.sql
--
-- Grants voc_orchestrator SELECT on voc.complaint.
--
-- Caught on 2026-05-12 VPS deploy of case-page-rewrite (C6 prior-capas
-- endpoint reads voc.complaint via JOIN). Same shape as mig 027
-- (nps.extraction grant). Granted live on prod; this codifies for
-- fresh-DB setups.
--
-- Idempotent: GRANT is no-op if already granted.

GRANT SELECT ON voc.complaint TO voc_orchestrator;

INSERT INTO migrations.applied (name, applied_at)
VALUES ('032_orchestrator_complaint_select_grant', NOW())
ON CONFLICT (name) DO NOTHING;
