-- Down for 105_backfill_hmo_email_from_mple.sql
--
-- Clears specialist.master.hmo_email rows that match a current user_registry
-- email (best-effort — see UP migration header).
--
-- Use only to roll back the backfill in case the mapping turns out wrong.

BEGIN;

UPDATE specialist.master m
   SET hmo_email = NULL,
       updated_at = NOW()
  FROM training.user_registry ur
 WHERE ur.employee_code = m.hmo_emp_id
   AND m.hmo_email = ur.email;

DELETE FROM migrations.applied
 WHERE name = '105_backfill_hmo_email_from_mple';

COMMIT;
