-- 082_voc_complaints_nps_join_grants.sql
-- 2026-05-15  M16 Phase 1a refresh path — nps_flagged SELECT needs JOIN access
--             beyond nps.response to bridge into nps.extraction.
--
-- Live-caught after fix(M16 aggregator) commit 7a25933 changed the JOIN to
-- bridge via nps.callback_queue. Mig 076 §332 granted SELECT only on
-- nps.response — sibling tables in the same schema were not granted.
--
-- Idempotent.

BEGIN;

GRANT SELECT ON nps.callback_queue TO voc_aggregator;
GRANT SELECT ON nps.extraction     TO voc_aggregator;

INSERT INTO migrations.applied(name)
    VALUES ('082_voc_complaints_nps_join_grants')
    ON CONFLICT DO NOTHING;

COMMIT;
