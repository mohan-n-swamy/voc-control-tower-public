-- 170_voc_complaints_ozonetel_agent.down.sql
-- Reverse migration. Drops the TelephonyProvider agent map and restores the pre-170
-- privilege state (voc_rbac had no voc_complaints schema access).

BEGIN;

DROP TABLE IF EXISTS voc_complaints.TelephonyProvider_agent;

REVOKE USAGE ON SCHEMA voc_complaints FROM voc_rbac;

DELETE FROM migrations.applied WHERE name = '170_voc_complaints_ozonetel_agent';

COMMIT;
