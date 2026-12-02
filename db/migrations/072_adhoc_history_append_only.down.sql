-- 072_adhoc_history_append_only.down.sql
-- Rollback for 072. Re-grants UPDATE/DELETE/TRUNCATE to voc_adhoc on
-- complaint_history. WARNING: re-enabling these breaks the M15-G2
-- append-only invariant — only use if intentionally reverting M15 v1.

BEGIN;

GRANT UPDATE, DELETE, TRUNCATE ON adhoc.complaint_history TO voc_adhoc;

DELETE FROM migrations.applied WHERE name = '072_adhoc_history_append_only';

COMMIT;
