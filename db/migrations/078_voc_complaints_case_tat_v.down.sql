-- 078_voc_complaints_case_tat_v.down.sql
-- Reverse mig 078 — drop the TAT view.
-- WARNING: /v1/voc/case/{id}/tat + /full.tat panel will 500 after rollback.

BEGIN;

DROP VIEW IF EXISTS voc_complaints.case_tat_v;

DELETE FROM migrations.applied WHERE name = '078_voc_complaints_case_tat_v';

COMMIT;
