-- 089 down: REVOKE M23 embedding worker's grants on voc_complaints.
BEGIN;
REVOKE SELECT ON voc_complaints.case FROM voc_incident_intel;
REVOKE USAGE ON SCHEMA voc_complaints FROM voc_incident_intel;
DELETE FROM migrations.applied WHERE name = '089_m23_voc_complaints_grant';
COMMIT;
