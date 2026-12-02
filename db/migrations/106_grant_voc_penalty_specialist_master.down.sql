-- Down for 106_grant_voc_penalty_specialist_master.sql
BEGIN;
REVOKE SELECT (emp_id, specialist_id, name_canonical) ON specialist.master FROM voc_penalty;
REVOKE USAGE ON SCHEMA specialist FROM voc_penalty;
DELETE FROM migrations.applied WHERE name = '106_grant_voc_penalty_specialist_master';
COMMIT;
