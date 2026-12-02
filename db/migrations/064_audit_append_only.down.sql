-- 064_audit_append_only.down.sql
-- Restore UPDATE/DELETE/TRUNCATE privileges to voc_audit.
-- NOTE: this re-enables history-erasure capability. Run only with explicit reason.

BEGIN;

GRANT UPDATE, DELETE, TRUNCATE ON audit.pii_access TO voc_audit;

DELETE FROM migrations.applied WHERE name = '064_audit_append_only';

COMMIT;
