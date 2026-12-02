-- Down for 112_voc_aggregator_voc_complaint_grants.sql

BEGIN;
REVOKE INSERT, UPDATE ON voc.complaint FROM voc_aggregator;
REVOKE USAGE, SELECT, UPDATE ON SEQUENCE voc.complaint_complaint_id_seq FROM voc_aggregator;
DELETE FROM migrations.applied WHERE name = '112_voc_aggregator_voc_complaint_grants';
COMMIT;
