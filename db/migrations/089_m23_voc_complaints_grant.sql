-- 089_m23_voc_complaints_grant.sql
-- 2026-05-15  M23 embedding worker needs SELECT on voc_complaints.case to scan
--             cases needing embedding. Mig 085 granted incident_intelligence
--             tables to voc_orchestrator + voc_aggregator but missed
--             voc_incident_intel → voc_complaints cross-schema SELECT.
--
-- Live-caught 2026-05-15 09:07 UTC on first systemd timer fire:
--   InsufficientPrivilege: permission denied for schema voc_complaints
--   FROM voc_complaints.case c
--
-- Idempotent (GRANT is no-op if already granted).

BEGIN;

GRANT USAGE ON SCHEMA voc_complaints TO voc_incident_intel;
GRANT SELECT ON voc_complaints.case TO voc_incident_intel;

INSERT INTO migrations.applied(name)
    VALUES ('089_m23_voc_complaints_grant')
    ON CONFLICT DO NOTHING;

COMMIT;
