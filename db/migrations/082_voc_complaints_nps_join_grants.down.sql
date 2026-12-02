-- 082_voc_complaints_nps_join_grants.down.sql
BEGIN;
REVOKE SELECT ON nps.callback_queue FROM voc_aggregator;
REVOKE SELECT ON nps.extraction     FROM voc_aggregator;
DELETE FROM migrations.applied WHERE name = '082_voc_complaints_nps_join_grants';
COMMIT;
